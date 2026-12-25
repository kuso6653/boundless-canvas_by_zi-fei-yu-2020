"""按需开关 Colab 显卡的生成后端，给 gateway.py 用。

服务器只通过 Google 官方工具 google-colab-cli 的接口申请、运行、关闭显卡。
真正的计算在 Colab 上独立运行（colab_remote.py），连接断了会重连接着问进度。

管理员命令（以运行网站的用户执行）：
    python colab_backend.py login     授权 Google 账号，只需一次
    python colab_backend.py check     看账号余额和正在运行的显卡
    python colab_backend.py stop      关掉由本网站打开的显卡
"""
import contextlib
import hashlib
import io
import json
import logging
import os
import sys
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import h3core

log = logging.getLogger("h3.colab")
HERE = Path(__file__).resolve().parent
BEIJING = timezone(timedelta(hours=8))
REMOTE = "/content/h3"
DEFAULT_RATE = 13.1         # 每小时单元数，查不到时按 A100 80GB 算，宁可多算
SCOPES = ["openid", "https://www.googleapis.com/auth/userinfo.email",
          "https://www.googleapis.com/auth/colaboratory"]

# 每次连上内核先运行一遍。看门狗：服务器失联太久，机器自己关掉，避免一直扣单元。
# 断线重连可能换内核，旧内核和它的看门狗还在，所以心跳记在文件里，所有内核看同一份
PRELUDE = '''
import json, os, subprocess, sys, threading, time
for _d in ("jobs", "status"):
    os.makedirs("__REMOTE__/" + _d, exist_ok=True)
def _h3_beat():
    with open("__REMOTE__/beat", "a"):
        os.utime("__REMOTE__/beat")
_h3_beat()
if "_h3" not in globals():
    _h3 = {"procs": {}}
    def _h3_watch():
        while True:
            time.sleep(30)
            if time.time() - os.path.getmtime("__REMOTE__/beat") > __WATCHDOG__:
                from google.colab import runtime
                runtime.unassign()
                return
    threading.Thread(target=_h3_watch, daemon=True).start()
print("H3:{}")
'''

# 同一个 key 只启动一次，断线后重发也不会重复生成
LAUNCH = '''
if __KEY__ not in _h3["procs"] and not os.path.exists("__REMOTE__/status/" + __KEY__ + ".json"):
    _h3["procs"][__KEY__] = subprocess.Popen(
        [sys.executable, "__REMOTE__/colab_remote.py", *__ARGS__], env={**os.environ, **__ENV__},
        stdout=open("__REMOTE__/remote.log", "a"), stderr=subprocess.STDOUT, start_new_session=True)
_h3_beat()
print("H3:{}")
'''

POLL = '''
_h3_beat()
_f = "__REMOTE__/status/" + __KEY__ + ".json"
_s = json.load(open(_f, encoding="utf-8")) if os.path.exists(_f) else {}
_p = _h3["procs"].get(__KEY__)
_s["alive"] = _p.poll() is None if _p else os.path.exists("/proc/%s" % _s.get("pid"))
print("H3:" + json.dumps(_s))
'''


# 停掉正在做的那条，可以反复发。先结束我们自己的进程，再清空 ComfyUI 的队列、打断它手里的。
# 打断要等当前这一步算完才生效，所以会一直问到它真的空了
STOP = '''
import urllib.error, urllib.request
def _h3_comfy(path, body=None):
    _r = urllib.request.Request("http://" + os.environ.get("H3_REMOTE_HOST", "127.0.0.1:18000") + path,
                                None if body is None else json.dumps(body).encode(), {"Content-Type": "application/json"})
    with urllib.request.urlopen(_r, timeout=5) as _a:
        return _a.read()
_h3_beat()
_f, _p = "__REMOTE__/status/" + __KEY__ + ".json", _h3["procs"].get(__KEY__)
if _p:
    if _p.poll() is None:
        _p.kill()
    _p.wait()
elif os.path.exists(_f):
    try:
        os.kill(json.load(open(_f, encoding="utf-8"))["pid"], 9)
    except OSError:
        pass
    os.remove(_f)
import glob
for _t in glob.glob(os.path.join(os.environ.get("H3_REMOTE_COMFY", "/content/ComfyUI"), "input", "h3_" + __KEY__ + ".*")):
    os.remove(_t)
try:
    _h3_comfy("/queue", {"clear": True})
    _busy = bool(json.loads(_h3_comfy("/queue"))["queue_running"])
    if _busy:
        _h3_comfy("/interrupt", {})
except OSError as _e:
    _busy = not isinstance(getattr(_e, "reason", _e), ConnectionRefusedError)
print("H3:" + json.dumps({"busy": _busy}))
'''


class BackendError(RuntimeError):
    """user_message 可以直接给用户看，其余细节只进日志。"""

    def __init__(self, detail, user_message):
        super().__init__(detail)
        self.user_message = user_message


class MachineLost(RuntimeError):
    """显卡机器没了，需要重新开一台。"""


class Cancelled(RuntimeError):
    """管理员取消了抢显卡，或者有人取消了正在做的那条。"""


class KernelError(RuntimeError):
    """连接正常，但发过去的代码报错了。"""


class NoGpu(RuntimeError):
    """暂时没有空闲显卡，可以稍后再试。"""


class AuthFailed(RuntimeError):
    """授权失效，需要管理员重新登录。"""


def write_private(path, text):
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


# ---------- 官方接口的薄封装 ----------

class ColabApi:
    """只在这里接触 colab_cli，测试时整个换掉。"""

    def __init__(self, token_path):
        self.token_path, self._mtime, self._client = Path(token_path), None, None
        os.environ.setdefault("COLAB_CLI_ASSIGN_RETRIES", "0")      # 重试由后端自己管，取消才来得及
        # 官方代码的调试日志会带请求头，关掉
        for name in ("colab_cli", "urllib3", "jupyter_kernel_client"):
            logging.getLogger(name).setLevel(logging.WARNING)

    def _get(self):
        from colab_cli.client import Client, Prod
        from google.auth.transport.requests import AuthorizedSession
        from google.oauth2.credentials import Credentials

        try:
            mtime = self.token_path.stat().st_mtime_ns
        except OSError:
            raise AuthFailed("还没有授权 Google 账号") from None
        if self._client is None or mtime != self._mtime:
            creds = Credentials.from_authorized_user_info(json.loads(self.token_path.read_text(encoding="utf-8")))
            quiet = logging.getLogger("h3.colab.http")
            quiet.setLevel(logging.WARNING)
            self._client, self._mtime = Client(Prod(), AuthorizedSession(creds), logger=quiet), mtime
        return self._client

    def _call(self, fn):
        from colab_cli.client import ColabRequestError
        from google.auth.exceptions import RefreshError

        try:
            return fn(self._get())
        except RefreshError as e:
            raise AuthFailed(f"授权刷新失败：{e}") from None
        except ColabRequestError as e:
            code = getattr(e.response, "status_code", None)
            if code in (401, 403):
                raise AuthFailed(f"Colab 拒绝了授权：HTTP {code}") from None
            raise

    def units(self):
        info = self._call(lambda c: c.get_consumption_user_info())
        return {"balance": info.paid_compute_units_balance, "rate": info.consumption_rate_hourly,
                "count": info.assignments_count}

    def machines(self):
        return {a.endpoint: {"endpoint": a.endpoint, "gpu": a.accelerator.value, "url": a.runtime_proxy_info.url,
                             "token": a.runtime_proxy_info.token}
                for a in self._call(lambda c: c.list_assignments())}

    def opened_by(self, machine, notebook):
        """这台机器是不是在网页里用指定的工作簿开的。问不到就报错，由调用方当作不是。"""
        import requests

        try:
            r = requests.get(machine["url"].rstrip("/") + "/api/sessions", timeout=8,
                             headers={"X-Colab-Runtime-Proxy-Token": machine["token"]})
            r.raise_for_status()
            return any(s.get("path") == f"fileId={notebook}" for s in r.json())
        except (requests.RequestException, ValueError, AttributeError) as e:
            raise ConnectionError(type(e).__name__) from None      # 原始报错的网址不进日志

    def assign(self, nbh, gpu, high_mem):
        from colab_cli.client import (Accelerator, ColabRequestError, Shape, TooManyAssignmentsError, Variant,
                                      resolve_assign_shape)

        kind = Accelerator(gpu)
        try:
            made = self._call(lambda c: c.assign(uuid.UUID(nbh), Variant.GPU, kind,
                                                 resolve_assign_shape(kind, high_mem=high_mem) or Shape.STANDARD))
        except TooManyAssignmentsError:
            raise NoGpu("会话太多，或者这种显卡暂时没有") from None
        except ColabRequestError as e:
            raise NoGpu(f"申请显卡失败：HTTP {getattr(e.response, 'status_code', '?')}") from None
        return made.endpoint

    def find(self, nbh):
        """申请途中断线时，用当时的编号查有没有真的开出来。"""
        from colab_cli.client import Assignment

        found = self._call(lambda c: c._get_assignment(uuid.UUID(nbh)))
        return found.endpoint if isinstance(found, Assignment) else None

    def unassign(self, endpoint):
        self._call(lambda c: c.unassign(endpoint))

    def connect(self, machine, kernel_id=None):
        return ColabLink(machine, kernel_id)


class ColabLink:
    """到一台机器的一次连接：内核执行和文件传输。"""

    def __init__(self, machine, kernel_id):
        from colab_cli.contents import ContentsClient
        from colab_cli.runtime import ColabRuntime
        from colab_cli.state import SessionState

        self._runtime = ColabRuntime(machine["url"], machine["token"], kernel_id=kernel_id)
        self._files = ContentsClient(SessionState(name="h3", token=machine["token"], url=machine["url"],
                                                  endpoint=machine["endpoint"]))

    @property
    def kernel_id(self):
        return self._runtime.kernel_id

    def run(self, code, timeout=60):
        text = []
        for out in self._runtime.execute_code(code, timeout=timeout):
            if out.get("output_type") == "error":
                raise KernelError(f"内核执行出错 {out.get('ename')}：{out.get('evalue')}"[:500])
            if out.get("output_type") == "stream":
                text.append(out.get("text", ""))
        return "".join(text)

    def upload(self, local, remote):
        self._files.upload(str(local), remote)

    def download(self, remote, local):
        self._files.download(remote, str(local))

    def close(self):
        self._runtime.stop()


# ---------- 用量 ----------

class Budget:
    """按开机时长估算当天用掉的单元。北京时间零点重新算。free_day 那天（如 2026-12-25）只记账、不设上限。"""

    def __init__(self, path, limit, free_day=""):
        self.path, self.limit, self.free_day, self._lock = path, limit, free_day, threading.Lock()
        try:
            self._data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            self._data = {}

    def add(self, units):
        with self._lock:
            today = f"{datetime.now(BEIJING):%Y-%m-%d}"
            if self._data.get("date") != today:
                self._data = {"date": today, "units": 0}
            self._data["units"] = round(self._data["units"] + units, 4)
            write_private(self.path, json.dumps(self._data))

    @property
    def used(self):
        with self._lock:
            return self._data.get("units", 0) if self._data.get("date") == f"{datetime.now(BEIJING):%Y-%m-%d}" else 0

    @property
    def spent(self):
        return self.free_day != f"{datetime.now(BEIJING):%Y-%m-%d}" and self.used >= self.limit


# ---------- 后端 ----------

class ColabBackend:
    name, scale = "colab", 1
    HALT = 120          # 取消一条时，最多等显卡几秒停下来
    BEAT = 60           # 每隔几秒记一次账、报一次平安

    def __init__(self, data, api=None, env=os.environ, clock=time.monotonic, sleep=None):
        data = Path(data)
        data.mkdir(parents=True, exist_ok=True)
        self.api = api or ColabApi(env.get("H3_COLAB_TOKEN") or data / "colab-token.json")
        self.gpus = [g.strip() for g in env.get("H3_COLAB_GPU", "A100").split(",") if g.strip()]    # 按顺序轮流抢，A100-STD 是标准内存的 A100
        self.notebook = env.get("H3_COLAB_NOTEBOOK", "").strip()    # 只接管这本工作簿在网页里开的显卡，留空就不接管
        self.high_mem = env.get("H3_COLAB_HIGH_MEM", "1") == "1"    # 只对 A100 有效，G4、H100 要求高内存会直接报 400
        # ComfyUI 自带 INT8 注意力：实测 1344×768 从 333 秒降到 277 秒。设成空字符串就回到默认算法
        self.flags = env.get("H3_COLAB_COMFY_FLAGS", "--use-ck-attention")
        self.max_hours = float(env.get("H3_COLAB_MAX_HOURS", 6))
        self.gpu_wait = float(env.get("H3_COLAB_GPU_WAIT_MINUTES", 30)) * 60
        self.boot_limit = float(env.get("H3_COLAB_BOOT_MINUTES", 20)) * 60
        self.watchdog = int(env.get("H3_COLAB_WATCHDOG_SECONDS", 900))
        self.budget = Budget(data / "colab-usage.json", float(env.get("H3_COLAB_DAILY_UNITS", 50)),
                             env.get("H3_COLAB_FREE_DAY", "").strip())
        self.state_path = data / "colab-machine.json"
        self.warm, self._auth_error, self._checked = False, None, float("-inf")
        self._clock, self._closing = clock, threading.Event()
        self._sleep = sleep or self._closing.wait
        self._busy, self._io = threading.Lock(), threading.RLock()
        self._machine = self._link = None       # _machine 只在开机准备完成后才有值
        self._recovered = False     # 为假表示可能还有没关掉的显卡，要先处理
        self._working = self._booting = False
        self._beat_thread = None

    # --- 给网关看的状态 ---

    @property
    def ready(self):
        """显卡开着，而且已经准备好。"""
        return bool(self._machine) and not self._booting

    @property
    def cold_s(self):
        return 45 if self._machine else 300

    @property
    def offline_reason(self):
        if self._auth_error:
            return "显卡授权失效了，请联系管理员。"
        if self.budget.spent and not self._working:
            return "今天的显卡额度用完了，明天再来。"
        return None

    def alive(self):
        """每隔几秒被问一次，所以平时只看本地状态，每 5 分钟才真正查一次授权。"""
        if self._closing.is_set():
            return False
        now = self._clock()
        if now - self._checked >= (60 if self._auth_error else 300):
            self._checked = now
            try:
                if not self._recovered and self._busy.acquire(blocking=False):
                    try:
                        self._recover()
                    finally:
                        self._busy.release()
                self.api.machines()
                self._auth_error = None
            except AuthFailed as e:
                if not self._auth_error:
                    log.error("Colab 授权不可用：%s", e)
                self._auth_error = str(e)
            except Exception as e:      # 网络抖动不算离线
                log.warning("暂时查不到 Colab 状态：%s", type(e).__name__)
        if self.budget.spent and self._machine and not self._working:
            log.info("今天已用约 %.1f 单元，到上限，关闭显卡", self.budget.used)
            threading.Thread(target=self.release, daemon=True).start()
        return self.offline_reason is None

    # --- 开机和关机 ---

    def _load_state(self):
        try:
            return json.loads(self.state_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _recover(self):
        """上次异常退出时可能留下显卡。只处理自己记录过的那台，不动账号里别的会话。"""
        state = self._load_state()
        if state:
            log.info("发现上次没关的显卡记录，先关掉")
            self._shut(state)
        self._recovered = True

    def _shut(self, state):
        """关机并确认真的关了；确认不了就保留记录，下次接着关。"""
        self._recovered = False
        for attempt in range(5):
            try:
                endpoint = state.get("endpoint") or self.api.find(state["nbh"])
                if not endpoint or endpoint not in self.api.machines():
                    self.state_path.unlink(missing_ok=True)
                    self._recovered = True
                    return
                state["endpoint"] = endpoint
                self.api.unassign(endpoint)
                if endpoint not in self.api.machines():
                    self.state_path.unlink(missing_ok=True)
                    self._recovered = True
                    log.info("显卡已关闭")
                    return
            except AuthFailed:
                raise
            except Exception as e:
                log.warning("关显卡没成功，第 %d 次：%s", attempt + 1, type(e).__name__)
            time.sleep(min(2 ** attempt, 8) if self._sleep == self._closing.wait else 0)
        raise RuntimeError("显卡没有确认关闭，请到 Colab 的「管理会话」里检查")

    def _drop(self):
        """断开并关掉当前机器。"""
        with self._io:
            link, self._link = self._link, None
            self._machine, self.warm = None, False
        if link:
            try:
                link.close()
            except Exception:
                pass
        state = self._load_state()
        if state:
            self._shut(state)

    def release(self):
        """空闲时调用。正在生成就不关，返回 False。"""
        if not self._busy.acquire(blocking=False):
            return False
        try:
            self._drop()
            return True
        finally:
            self._busy.release()

    def close(self):
        """服务退出时调用，不等正在跑的那条。"""
        self._closing.set()
        self._drop()

    def _check_closing(self):
        if self._closing.is_set():
            raise BackendError("服务正在退出", "服务重启，这条被打断了，请重试。")

    def _assign(self, on_phase, stop=None):
        """stop 不为空时一直抢到它变真为止，否则最多等 gpu_wait 秒。"""
        on_phase("waiting_gpu")
        if not self._recovered:
            self._recover()
        start, turn = self._clock(), 0
        while True:
            self._check_closing()
            want = self.gpus[turn % len(self.gpus)]
            turn += 1
            if stop and stop():
                raise Cancelled
            found = self._adopt()
            if found:
                return found
            state = {"nbh": str(uuid.uuid4()), "asked": time.time()}
            write_private(self.state_path, json.dumps(state))   # 先记下再申请，中途断了也找得回来
            try:
                before = self.api.units()["rate"]
                state["endpoint"] = self.api.assign(state["nbh"], want.removesuffix("-STD"), self.high_mem and want == "A100")
                write_private(self.state_path, json.dumps(state))
                machine = self.api.machines().get(state["endpoint"])
                if machine and machine["gpu"] in ("A100", "H100", "G4"):
                    rate = self.api.units()["rate"] - before
                    state["rate"] = rate if rate > 1 else DEFAULT_RATE
                    write_private(self.state_path, json.dumps(state))
                    log.info("拿到显卡 %s（申请的是 %s），每小时约 %.2f 单元，等了 %.0f 秒", machine["gpu"], want, state["rate"],
                             self._clock() - start)
                    return state
                log.warning("分到的显卡不合适（%s），退掉重试", machine and machine["gpu"])
            except AuthFailed:
                raise
            except NoGpu as e:
                log.info("还没有空闲的 %s：%s", want, e)
            except Exception as e:
                log.warning("申请显卡时出错：%s", type(e).__name__)
            self._settle(state, stop)
            if not stop and self._clock() - start > self.gpu_wait:
                raise BackendError("等显卡超时", "现在没有空闲的显卡，请晚点再试。")
            for _ in range(6 if turn % len(self.gpus) == 0 else 0):     # 每种都试过一遍再歇
                if not (stop and stop()):
                    self._sleep(5)

    def _adopt(self):
        """用户在 Colab 网页里用 H3 工作簿开了显卡，就直接拿来用，之后由这边记账和关机。
        同一个账号上还有别的工作簿在渲染，认不准的一律不碰。"""
        if not self.notebook:
            return None
        try:
            machines = self.api.machines()
            for end, machine in machines.items():
                if machine["gpu"] not in ("A100", "H100", "G4"):
                    continue
                try:
                    if not self.api.opened_by(machine, self.notebook):
                        continue
                except ConnectionError as e:
                    log.info("有一台 %s 暂时认不出是谁开的，先不动它：%s", machine["gpu"], e)
                    continue
                rate = self.api.units()["rate"] if len(machines) == 1 else 0     # 有别的机器时总费率算不到单台头上
                state = {"endpoint": end, "rate": rate if rate > 1 else DEFAULT_RATE, "asked": time.time()}
                write_private(self.state_path, json.dumps(state))
                log.info("接管网页里开的 %s，每小时约 %.2f 单元", machine["gpu"], state["rate"])
                return state
        except AuthFailed:
            raise
        except Exception as e:
            log.warning("查网页开的显卡时出错：%s", type(e).__name__)
        return None

    def _settle(self, state, stop):
        """确认这次申请没留下显卡。抢卡时断网就等网络恢复再确认，不放弃整轮；确认之前不会再申请。"""
        while True:
            try:
                return self._shut(state)
            except AuthFailed:
                raise
            except RuntimeError:
                if not stop or stop() or state.get("endpoint"):     # 真有一台关不掉，要马上让人知道
                    raise
                log.warning("连不上 Colab，过一会儿再继续抢")
                for _ in range(6):
                    if not stop():
                        self._sleep(5)

    def _boot(self, on_phase, stop=None):
        self._booting = True
        try:
            self._boot_steps(on_phase, stop)
        finally:
            self._booting = False

    def _boot_steps(self, on_phase, stop):
        def check(status=None):
            if stop and stop():
                raise Cancelled

        state = self._assign(on_phase, stop)
        on_phase("booting")
        self._start_beat(state)
        with self._io:
            self._machine = {**state, "started": self._clock(), "kernel": None}
        for name in ("h3core.py", "colab_remote.py"):
            self._transfer("upload", HERE / name, f"{REMOTE}/{name}")
        self._launch("boot", ["boot"])
        self._watch("boot", self.boot_limit, check)
        log.info("开机准备完成，用时 %.0f 秒", self._clock() - self._machine["started"])

    def _start_beat(self, state):
        """记账，并在空闲等待时保持联系，好让远端看门狗知道服务器还在。"""
        endpoint, rate = state["endpoint"], state["rate"]

        def loop():
            last = time.monotonic()
            while not self._closing.wait(self.BEAT):
                now = time.monotonic()
                self.budget.add((now - last) / 3600 * rate)
                last = now
                machine = self._machine
                if not machine or machine["endpoint"] != endpoint:
                    return
                if not self._busy.locked():
                    try:
                        self._ask(PRELUDE_BEAT)
                    except MachineLost:
                        log.warning("空闲时显卡被 Colab 收回了")
                        with self._io:
                            if self._machine is machine:
                                self._machine, self.warm = None, False
                        return
                    except Exception as e:
                        log.warning("显卡心跳没成功：%s", type(e).__name__)
            self.budget.add((time.monotonic() - last) / 3600 * rate)

        self._beat_thread = threading.Thread(target=loop, daemon=True, name="h3-colab-beat")
        self._beat_thread.start()

    # --- 和机器说话 ---

    def _connect(self):
        """需要在 _io 锁内调用。每次都取新的访问凭证，旧的一小时就过期。"""
        if self._link:
            return self._link
        machine = self.api.machines().get(self._machine["endpoint"])
        if not machine:
            raise MachineLost("Colab 已经收回这台机器")
        link = self.api.connect(machine, self._machine["kernel"])
        code = PRELUDE.replace("__REMOTE__", REMOTE).replace("__WATCHDOG__", str(self.watchdog))
        link.run(code, timeout=90)
        self._machine["kernel"], self._link = link.kernel_id, link
        return link

    def _retry(self, action, patience=240):
        """断线就重连再做一遍，所以 action 必须能安全重复。"""
        start, tries, broken = self._clock(), 0, 0
        while True:
            self._check_closing()
            try:
                with self._io:
                    if not self._machine:
                        raise MachineLost("机器已经关闭")
                    return action(self._connect())
            except (MachineLost, AuthFailed, BackendError):
                raise
            except Exception as e:
                with self._io:
                    link, self._link = self._link, None
                    if tries >= 2 and self._machine:
                        self._machine["kernel"] = None      # 旧内核连不上就换新的，任务进程不受影响
                if link:
                    try:
                        link.close()
                    except Exception:
                        pass
                tries += 1
                broken += isinstance(e, KernelError)
                if broken >= 4:         # 换过内核还是报错，是程序问题，重连没有用
                    raise
                if self._clock() - start > patience:
                    # 原始报错的网址里带访问凭证，不能进日志
                    raise MachineLost(f"连续 {patience:.0f} 秒连不上机器：{type(e).__name__}") from None
                log.warning("和显卡的连接断了（%s），重连", type(e).__name__)
                self._sleep(min(2 ** tries, 20))

    def _ask(self, code, **values):
        for key, value in values.items():
            code = code.replace(f"__{key}__", repr(value))
        code = code.replace("__REMOTE__", REMOTE)

        def action(link):
            for line in reversed(link.run(code).splitlines()):
                if line.startswith("H3:"):
                    return json.loads(line[3:])
            raise RuntimeError("内核没有返回结果")

        return self._retry(action)

    def _transfer(self, how, a, b):
        self._retry(lambda link: getattr(link, how)(a, b))

    def _launch(self, key, args):
        self._ask(LAUNCH, KEY=key, ARGS=args, ENV={"H3_COMFY_FLAGS": self.flags})

    def _watch(self, key, limit, on_status):
        start, missing = self._clock(), 0
        while True:
            status = self._ask(POLL, KEY=key)
            on_status(status)
            if status.get("state") == "done":
                return status
            if status.get("state") == "failed":
                raise RuntimeError(f"Colab 上出错：{status.get('error')}")
            missing = 0 if status["alive"] else missing + 1
            if missing >= 3:
                raise MachineLost("Colab 上的进程意外退出")
            if self._clock() - start > limit:
                raise TimeoutError(f"超过 {limit:.0f} 秒没有完成")
            self._sleep(2)

    # --- 生成一条 ---

    @contextlib.contextmanager
    def _mark_working(self):
        self._working = True
        try:
            yield
        finally:
            self._working = False

    def prepare(self, on_phase=lambda key: None, stop=lambda: False):
        """先把显卡开好等着，不生成。一直抢到成功为止；stop() 变真就放弃并返回 False。"""
        if self.budget.spent:
            raise BackendError("到每日上限", "今天的显卡额度用完了，明天再来。")
        with self._busy, self._mark_working():
            if self._machine:
                return True
            try:
                self._boot(on_phase, stop)
                return True
            except BaseException as e:
                self._drop()
                if isinstance(e, Cancelled):
                    return False
                if isinstance(e, AuthFailed):
                    self._auth_error = str(e)
                    raise BackendError(str(e), "显卡授权失效了，请联系管理员。") from e
                if isinstance(e, BackendError) or not isinstance(e, Exception):
                    raise
                raise BackendError(str(e), "显卡抢到了，但没准备好，已经关掉。请再试一次。") from e

    def generate(self, spec, out, on_step, on_phase=lambda key: None):
        with self._busy, self._mark_working():
            for attempt in (1, 2):
                try:
                    return self._generate(spec, out, on_step, on_phase, attempt)
                except MachineLost as e:
                    log.warning("显卡中途没了：%s", e)
                    self._drop()
                    if attempt == 2:
                        raise BackendError(str(e), "显卡连续两次中断，请稍后重试。") from e
                except AuthFailed as e:
                    self._auth_error = str(e)
                    raise BackendError(str(e), "显卡授权失效了，请联系管理员。") from e
                except Cancelled:           # 只是不要这一条，显卡留着接着用
                    raise
                except BaseException:
                    if not self.warm:       # 刚开机就失败，留着机器只会白扣单元
                        try:
                            self._drop()
                        except Exception as e:
                            log.error("失败后关显卡也没成功：%s", e)
                    raise

    def _halt(self, key):
        """停掉这一条，确认显卡空出来。连着两次都是空的才算，免得刚提交的那下漏掉。"""
        start, calm = self._clock(), 0
        while calm < 2:
            calm = 0 if self._ask(STOP, KEY=key)["busy"] else calm + 1
            if self._clock() - start > self.HALT:
                log.warning("取消了 %s，但显卡 %.0f 秒还没停下来", key, self.HALT)
                break
            self._sleep(1)
        else:
            log.info("取消了 %s，%.0f 秒后显卡空出来", key, self._clock() - start)
        try:
            self._ask(CLEAN, KEY=key)
        except Exception as e:
            log.warning("清理远端文件没成功：%s", type(e).__name__)

    def _generate(self, spec, out, on_step, on_phase, attempt):
        stop = spec.get("stop") or (lambda: False)
        if self._machine and self._clock() - self._machine["started"] > self.max_hours * 3600:
            log.info("这台显卡开了超过 %g 小时，换一台", self.max_hours)
            self._drop()
        if not self._machine:
            self._boot(on_phase)
        on_phase("loading")
        key = f"{spec['id']}-{attempt}"
        base = f"{REMOTE}/jobs/{key}"
        local = Path(out).with_suffix(".upload")
        try:
            from PIL import Image

            with Image.open(spec["image"]) as img:
                buf = io.BytesIO()
                h3core.fit_image(img, (spec["width"], spec["height"])).save(buf, "PNG")
            local.write_bytes(buf.getvalue())
            self._transfer("upload", local, base + ".png")
            for i, ref in enumerate(spec["refs"], 1):
                self._transfer("upload", ref, f"{base}.r{i}.jpg")
            order = {k: spec[k] for k in ("prompt", "width", "height", "seed", "turbo", "timeout", "seconds")}
            order["refs"] = len(spec["refs"])
            local.write_text(json.dumps(order, ensure_ascii=False), encoding="utf-8")
            self._transfer("upload", local, base + ".json")
        finally:
            local.unlink(missing_ok=True)

        seen = 0

        def on_status(status):
            nonlocal seen
            if stop():
                raise Cancelled("这条不做了")
            step = status.get("step") or 0
            if step > seen:
                seen = step
                on_step(step, status["steps"], status["elapsed"])

        try:
            on_status({})
            self._launch(key, ["job", key])
            done = self._watch(key, spec["timeout"], on_status)
        except Cancelled:
            self._halt(key)
            raise
        on_phase("fetching")
        for _ in range(3):
            self._transfer("download", base + ".mp4", out)
            data = Path(out).read_bytes()
            if len(data) == done["size"] and hashlib.sha256(data).hexdigest() == done["sha256"]:
                break
        else:
            raise RuntimeError("取回的视频和原片对不上")
        try:
            self._ask(CLEAN, KEY=key)
        except Exception as e:      # 清理失败不影响成片
            log.warning("清理远端文件没成功：%s", type(e).__name__)
        return done


PRELUDE_BEAT = '_h3_beat()\nprint("H3:{}")\n'
CLEAN = '''
import glob
for _x in glob.glob("__REMOTE__/jobs/" + __KEY__ + ".*") + ["__REMOTE__/status/" + __KEY__ + ".json"]:
    if os.path.exists(_x):
        os.remove(_x)
_h3_beat()
print("H3:{}")
'''


# ---------- 管理员命令 ----------

def login(token_path):
    """只申请 Colab 和邮箱两项权限。授权码由用户自己粘贴，令牌只写进受保护的文件。"""
    from importlib import resources

    from colab_cli.auth import REMOTE_REDIRECT_URI
    from google_auth_oauthlib.flow import InstalledAppFlow

    config = json.loads(resources.files("colab_cli").joinpath("oauth_config.json").read_text())
    flow = InstalledAppFlow.from_client_config(config, SCOPES)
    flow.redirect_uri = REMOTE_REDIRECT_URI
    url, _ = flow.authorization_url(prompt="consent", token_usage="remote")
    print("\n1. 在浏览器打开下面的链接，选有 Colab 计算单元的 Google 账号并同意：\n\n" + url + "\n")
    code = input("2. 把页面上显示的授权码粘贴到这里，按回车：").strip()
    flow.oauth2session.scope = None
    granted = flow.fetch_token(code=code).get("scope")
    flow.oauth2session.scope = granted
    if "https://www.googleapis.com/auth/colaboratory" not in str(granted):
        raise SystemExit("没有给 Colab 权限，授权没有保存。请重新运行一次并勾选 Colab。")
    write_private(Path(token_path), flow.credentials.to_json())
    print("\n授权已保存。")


def main(argv):
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    data = Path(os.environ.get("H3_DATA") or ".")
    backend = ColabBackend(data)
    if argv == ["login"]:
        login(backend.api.token_path)
    elif argv == ["stop"]:
        state = backend._load_state()
        backend._shut(state) if state else print("没有由本网站打开的显卡。")
        return
    elif argv != ["check"]:
        raise SystemExit(__doc__)
    info = backend.api.units()
    print(f"剩余 {info['balance']:.2f} 单元，当前每小时 {info['rate']:.2f}，运行中的显卡会话 {len(backend.api.machines())} 个。")


if __name__ == "__main__":
    main(sys.argv[1:])
