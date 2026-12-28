"""无界画布网关。应用启动仅使用视频接口，旧本地后端保留给兼容性测试。"""
import base64
import hashlib
import hmac
import io
import ipaddress
import json
import logging
import logging.handlers
import os
import re
import secrets
import shutil
import sys
import threading
import time
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass, field, fields
from datetime import datetime
from pathlib import Path

from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from PIL import Image, ImageOps
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.exceptions import HTTPException

sys.path.insert(0, str(Path(__file__).resolve().parent))
import channels
import personal
import providers
import suppliers
import usage
from shared_models import Shared
import screenplay
from shot_batches import Batches, channel_stamp
from library import Library
import picture_editor
import h3core
from basics import BEIJING, Fail, file_words, save_backup, write_json
from boards import Boards
from friends import CAPS, Friends, User, changes, clean_name, password_hash
from session import Bark, GpuLost, Session

log = logging.getLogger("h3")
WEB = Path(__file__).resolve().parent / "web"

SECONDS = 5                 # 默认时长，每天的条数也按它折算：10 秒算 2 条
LENGTHS = (5, 10)           # 能选的时长
# 档位顺序就是网页上的顺序，第一个是默认。canvas 是 h3core.CANVAS 里的画布，8 步要用 turbo
TIERS = {
    "standard": {"label": "标准", "note": "画面大，动作更细", "canvas": "standard", "turbo": False},
    "saver": {"label": "均衡", "note": "画面一样大，更快，细节可能少些", "canvas": "standard", "turbo": True},
    "fast": {"label": "快速", "note": "画面小，先看效果", "canvas": "fast", "turbo": False, "preview": True},
}
PROMPT_MAX = 5000      # 我们自己定的，模型和 ComfyUI 没有写死上限
IMAGE_MAX_BYTES = 15 * 2**20
IMAGE_MAX_PIXELS = 40_000_000
IMAGE_MIN_SIDE = 128
SOURCE_MAX_SIDE = 2688      # 存底图的最长边，够最大画布裁切
REF_MAX_SIDE = 1536         # 参考图存多大。模型会缩到和画面差不多大，再大也用不上
SESSION_DAYS = 30
HISTORY = 60
PAGE_SIZE = 6
SILENT_PEAK = 0.001

# A100 40GB 实测：5 秒视频、模型已加载时，(宽, 高, 步数) 对应的 (总耗时, 采样之后的收尾)。
# 1344×768 的 20 步是 A100 80GB 用 INT8 测的，其余还没用 INT8 测过，上线后按真实耗时修正
BASELINE = {(640, 640, 20): (78, 7), (864, 480, 20): (81, 7), (768, 768, 20): (134, 9), (1344, 768, 20): (277, 13),
            (768, 768, 8): (61, 9), (1344, 768, 8): (142, 13)}
# 放了 3 张参考图时的耗时。864×480 和 1344×768 是 A100 80GB 实测，方图按比例推算；张数越多越慢，8 张约多四成
REF_BASELINE = {(640, 640, 20): (85, 7), (864, 480, 20): (88, 7), (768, 768, 20): (165, 9), (1344, 768, 20): (340, 13),
                (768, 768, 4): (50, 9), (1344, 768, 4): (95, 13)}
# 更长的按帧数推算。同一张卡 1344×768 的 20 步，10 秒实测 821 秒，指数就是按它定的
GROWTH = 1.63
BASELINE_COLD = 45          # 显卡开着、只差加载模型
BEFORE = ("waiting_gpu", "booting", "loading")      # 出画面之前的阶段


# ---------- 配置 ----------

@dataclass
class Settings:
    config: Path
    data: Path
    output: Path = None
    backup: Path = None
    backend: str = "api"
    comfy_host: str = "127.0.0.1:18000"
    comfy_dir: Path = Path("/content/ComfyUI")
    mock_speed: float = 20
    host: str = "127.0.0.1"
    port: int = 8000
    insecure_cookie: bool = False
    idle_minutes: float = 0
    idle_flag: Path = None
    client_ip_header: str = ""
    manual_gpu: bool = False            # 显卡由管理员点按钮开和关；否则有任务就自动开
    bark_url: str = field(default="", repr=False)
    public_url: str = ""

    def __post_init__(self):
        self.output = self.output or self.data / "outputs"

    @classmethod
    def from_env(cls, env=os.environ):
        def path(key):
            return Path(env[key]) if env.get(key) else None

        if not env.get("H3_CONFIG") or not env.get("H3_DATA"):
            raise SystemExit("请设置 H3_CONFIG（账号配置 JSON）和 H3_DATA（数据目录）")
        return cls(config=path("H3_CONFIG"), data=path("H3_DATA"), output=path("H3_OUTPUT"),
                   backup=path("H3_BACKUP"), backend="api",
                   comfy_host=env.get("H3_COMFY_HOST", "127.0.0.1:18000"),
                   comfy_dir=Path(env.get("H3_COMFY_DIR", "/content/ComfyUI")),
                   mock_speed=float(env.get("H3_MOCK_SPEED", 20)),
                   host=env.get("H3_HOST", "127.0.0.1"), port=int(env.get("H3_PORT", 8000)),
                   insecure_cookie=env.get("H3_INSECURE_COOKIE") == "1",
                   idle_minutes=float(env.get("H3_IDLE_MINUTES", 0)), idle_flag=path("H3_IDLE_FLAG"),
                   client_ip_header=env.get("H3_CLIENT_IP_HEADER", "").strip().lower(),
                   manual_gpu=env.get("H3_MANUAL_GPU") == "1", bark_url=env.get("H3_BARK_URL", ""),
                   public_url=env.get("H3_PUBLIC_URL", ""))


class Config:
    """账号配置。文件改动后 1 秒内自动生效；改坏了就继续用上一份。"""

    def __init__(self, path, friends=None):
        self.path, self._lock, self.friends = Path(path), threading.Lock(), friends
        self._mtime, self._checked = None, 0
        self._load()

    @property
    def users(self):
        return self.friends.users(self.fixed) if self.friends else self.fixed

    def _load(self):
        mtime = self.path.stat().st_mtime_ns
        raw = json.loads(self.path.read_text(encoding="utf-8-sig"))
        limits = raw.get("limits") or {}
        default_daily = limits.get("daily", 10)
        users = {}
        for u in raw.get("users") or []:
            name, password = str(u.get("name") or "").strip(), u.get("password")
            if not name or name in users:
                raise ValueError("配置里的名字为空或重复")
            if (not isinstance(password, str) or not 8 <= len(password) <= 128
                    or not password.strip() or "请改" in password):
                raise ValueError(f"请为「{name}」设置 8 到 128 位的 password，不能使用占位值或全空格")
            digest = hashlib.sha256(password.encode()).digest()
            users[name] = User(name, digest, bool(u.get("disabled")), u.get("daily", default_daily),
                               bool(u.get("admin")), id="fixed-" + hashlib.sha256(name.encode()).hexdigest()[:24])
        if not users:
            raise ValueError("配置里没有任何用户")
        allowed = raw.get("tiers", list(TIERS))
        tiers = [t for t in TIERS if t in allowed]
        if "standard" not in tiers:
            raise ValueError("tiers 里必须有 standard")
        self.fixed, self.tiers, self.default_daily = users, tiers, default_daily
        self.per_user = int(limits.get("per_user_queue", 3))
        self.total = int(limits.get("total_queue", 10))
        self._mtime = mtime

    def refresh(self):
        with self._lock:
            if time.monotonic() - self._checked < 1:
                return
            self._checked = time.monotonic()
            try:
                if self.path.stat().st_mtime_ns != self._mtime:
                    self._load()
                    log.info("配置已重新读取，共 %d 人", len(self.users))
            except Exception as e:
                log.error("配置读取失败，继续用上一份：%s", e)


# ---------- 登录 ----------

class Auth:
    def __init__(self, config, secret):
        self.config, self._secret = config, secret

    def _mac(self, text):
        return hmac.new(self._secret, text.encode(), hashlib.sha256).hexdigest()

    def match_password(self, name, password):
        self.config.refresh()
        users = self.config.users
        user = users.get(name) or users.get(clean_name(name))
        if user and user.password:
            record = user.password
            actual = password_hash(password, record["salt"], record["rounds"])
            ok = hmac.compare_digest(actual, record["hash"])
        else:
            ok = user and hmac.compare_digest(hashlib.sha256(password.encode()).digest(), user.credential_hash)
        return user if ok and not user.disabled else None

    def issue(self, user):
        body = f"{base64.urlsafe_b64encode(user.name.encode()).decode()}.{int(time.time()) + SESSION_DAYS * 86400}"
        return f"{body}.{self._mac('password-session:' + body + ':' + user.credential_hash.hex() + user.epoch)}"

    def verify(self, token):
        """签名里含密码摘要，所以停用、删人、换密码都会让旧登录立即失效。"""
        try:
            name64, exp, mac = token.split(".")
            name = base64.urlsafe_b64decode(name64).decode()
            if int(exp) < time.time():
                return None
        except (ValueError, AttributeError):
            return None
        self.config.refresh()
        user = self.config.users.get(name)
        if not user:
            return None
        good = self._mac(f"password-session:{name64}.{exp}:{user.credential_hash.hex()}{user.epoch}")
        if not hmac.compare_digest(good.encode(), mac.encode()) or user.disabled:
            return None
        return user

    def csrf(self, token):
        return self._mac("csrf:" + token)


class LoginGuard:
    """限制登录失败次数：按来源地址，外加不看来源的总上限。

    来源只认 H3_CLIENT_IP_HEADER 指定的那个请求头，由最外层代理覆盖写入；没指定就用连接地址，
    这时所有人可能共用代理的地址，所以放宽一些。触发时只挡新登录，已经登录的人不受影响。
    """
    WINDOW, PER_CLIENT, PER_SOCKET, GLOBAL = 600, 6, 20, 40

    def __init__(self, header=""):
        self.lock, self._fails, self.header = threading.Lock(), {}, header

    def _keys(self, request):
        named = request.headers.get(self.header, "").split(",")[-1].strip() if self.header else ""
        ip = named or (request.client.host if request.client else "")
        try:
            address = ipaddress.ip_address(ip)
            if address.version == 6:    # 一户人家通常拿到整段 /64，换着用也算同一个
                ip = str(ipaddress.ip_network(f"{address}/64", strict=False))
        except ValueError:
            pass
        return [(ip[:64], self.PER_CLIENT if named else self.PER_SOCKET), ("", self.GLOBAL)]

    def wait(self, request):
        now, worst = time.monotonic(), 0
        for key in [k for k, q in self._fails.items() if now - q[-1] > self.WINDOW]:
            del self._fails[key]
        for key in self._keys(request):
            q = self._fails.get(key)
            while q and now - q[0] > self.WINDOW:
                q.popleft()
            if q and len(q) >= key[1]:
                worst = max(worst, self.WINDOW - (now - q[0]))
        return int(worst) + 1 if worst else 0

    def begin(self, request):
        # 先占一次尝试，防止同一时刻的并发请求全都通过检查。
        with self.lock:
            wait = self.wait(request)
            if wait:
                raise Fail(429, f"尝试次数太多，请 {-(-wait // 60)} 分钟后再试。", wait)
            stamp = time.monotonic()
            for key in self._keys(request):
                self._fails.setdefault(key, deque()).append(stamp)
            return stamp

    def success(self, request, stamp):
        with self.lock:
            for key in self._keys(request):
                attempts = self._fails.get(key)
                if attempts and stamp in attempts:
                    attempts.remove(stamp)
                    if not attempts:
                        del self._fails[key]


# ---------- 预计时间 ----------

def baseline(w, h, steps, seconds=SECONDS, refs=0):
    """还没有真实耗时的时候用的 (总耗时, 收尾)。采样随帧数涨得比时长快，收尾和时长成正比。"""
    total, tail = (REF_BASELINE if refs else BASELINE)[max(w, h), min(w, h), steps]
    k = h3core.frames_for(seconds) / h3core.frames_for(SECONDS)
    return (total - tail) * k ** GROWTH + tail * k, tail * k


class Eta:
    """按「画布 + 步数 + 时长」保留最近几次真实耗时；不足 3 次时用实测基准补齐。

    开机和加载模型单独记，存的是「实际多等 ÷ 后端预计」，后端给的预计每次不同也能修正。
    """
    VERSION = 2

    def __init__(self, path, backend):
        self.path, self.source = path, backend
        self.backend, self.scale = backend.name, backend.scale
        self.runs, self.colds = {}, []
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if [raw.get(k) for k in ("version", "backend", "scale")] == [self.VERSION, self.backend, self.scale]:
                self.runs, self.colds = raw["runs"], raw["colds"]
        except (OSError, ValueError, KeyError, AttributeError):
            pass

    @staticmethod
    def _key(w, h, steps, seconds, refs=0):
        return f"{max(w, h)}x{min(w, h)}@{steps}" + (f"x{seconds}s" if seconds != SECONDS else "") + ("+ref" if refs else "")

    def _pair(self, w, h, steps, seconds, refs):
        base = baseline(w, h, steps, seconds, refs)
        runs = self.runs.get(self._key(w, h, steps, seconds, refs), [])[-5:]
        rows = [[b * self.scale for b in base]] * max(0, 3 - len(runs)) + runs
        return [sum(r[i] for r in rows) / len(rows) for i in (0, 1)]

    def total(self, w, h, steps, seconds=SECONDS, refs=0):
        return self._pair(w, h, steps, seconds, refs)[0]

    def tail(self, w, h, steps, seconds=SECONDS, refs=0):
        return self._pair(w, h, steps, seconds, refs)[1]

    @property
    def expected_cold(self):
        """后端说这次要多等几秒；没说就按只加载模型算。"""
        return getattr(self.source, "cold_s", None) or BASELINE_COLD * self.scale

    @property
    def cold(self):
        rows = [1] * max(0, 3 - len(self.colds)) + self.colds[-5:]
        return self.expected_cold * sum(rows) / len(rows)

    def learn(self, w, h, steps, total, tail, expected_cold=None, seconds=SECONDS, refs=0):
        """expected_cold 是开始时后端预计的开机时间；热启动传 None。"""
        if expected_cold:
            extra = max(0, total - self.total(w, h, steps, seconds, refs))
            self.colds = (self.colds + [round(min(5, extra / expected_cold), 3)])[-20:]
        else:
            key = self._key(w, h, steps, seconds, refs)
            self.runs[key] = (self.runs.get(key, []) + [[round(total, 3), round(tail, 3)]])[-20:]
        write_json(self.path, {"version": self.VERSION, "backend": self.backend, "scale": self.scale,
                               "runs": self.runs, "colds": self.colds})


# ---------- 生成后端 ----------

class Stopped(RuntimeError):
    """这条被取消了。spec["stop"]() 变真以后，后端尽快停下来并抛出任意异常。"""


class ComfyBackend:
    name, scale = "comfy", 1

    def __init__(self, host, root):
        self.comfy, self.root, self.warm = h3core.Comfy(host), Path(root), False
        self._met = False

    def alive(self):
        try:
            self.comfy.get("/system_stats", timeout=5)
        except Exception:
            return False
        if not self._met:       # 网关单独重启时，ComfyUI 可能还在跑上一条，先停掉
            self._met = True
            self._interrupt()
        return True

    def generate(self, spec, out, on_step, on_phase):
        name = f"h3web_{spec['id']}.png"
        source = self.root / "input" / name
        refs = [source.with_name(f"h3web_{spec['id']}.r{i}.jpg") for i in range(1, len(spec["refs"]) + 1)]
        try:
            for a, b in zip(spec["refs"], refs):
                shutil.copyfile(a, b)
            with Image.open(spec["image"]) as img:
                h3core.fit_image(img, (spec["width"], spec["height"])).save(source)
            wf = h3core.build_workflow(name, spec["prompt"], spec["width"], spec["height"], spec["seconds"],
                                       spec["seed"], spec["turbo"], f"h3web/{spec['id']}", [r.name for r in refs])
            def step(*a):
                if spec["stop"]():
                    raise Stopped
                on_step(*a)

            try:
                result = self.comfy.run(wf, step, timeout=spec["timeout"])
            except Exception:
                self._interrupt()   # 否则超时的那条会继续占着显卡
                raise
            files = [f for f in result["files"] if f["filename"].lower().endswith(".mp4")]
            if not files:
                raise RuntimeError("ComfyUI 没有产出 MP4")
            base = (self.root / "output").resolve()
            made = (base / files[0].get("subfolder", "") / files[0]["filename"]).resolve()
            if not made.is_relative_to(base):
                raise RuntimeError(f"输出路径不在 output 目录里：{made}")
            shutil.move(made, out)
        finally:
            for path in (source, *refs):
                path.unlink(missing_ok=True)

    def _interrupt(self):
        try:
            self.comfy.post("/interrupt", {}, timeout=5)
        except Exception:
            pass    # 正常返回也是空内容，解析不出 JSON


class MockBackend:
    """不需要显卡：按实测节奏推进，用上传的图做一段缓慢推近的 MP4（需要 PyAV）。

    和按需开机的显卡一样，第一条要经过等显卡、开机、加载模型，空闲后可以关掉。
    要求里写「模拟失败」会报错，写「模拟无声」会产出没有声音的视频。
    数据目录里放 mock_no_gpu 文件就一直抢不到，mock_lost 等于显卡被收回，mock_spent 等于当天额度用完。
    """
    name = "mock"
    START = {"waiting_gpu": 15, "booting": 240, "loading": BASELINE_COLD}

    def __init__(self, speed=20, offline_flag=None):
        self.scale, self.warm, self.offline_flag, self._on = 1 / speed, False, offline_flag, False

    def _flag(self, name):
        return bool(self.offline_flag) and self.offline_flag.with_name(name).exists()

    @property
    def cold_s(self):
        return (self.START["loading"] if self._on else sum(self.START.values())) * self.scale

    @property
    def ready(self):
        return self._on and not self._flag("mock_lost") and not self._flag("mock_spent")

    @property
    def offline_reason(self):
        return "今天的显卡额度用完了，明天再来。" if self._flag("mock_spent") else None

    def prepare(self, on_phase, stop):
        for phase in ("waiting_gpu", "booting"):
            on_phase(phase)
            end = time.monotonic() + self.START[phase] * self.scale
            while time.monotonic() < end or phase == "waiting_gpu" and self._flag("mock_no_gpu"):
                if stop():
                    return False
                time.sleep(min(0.1, self.START[phase] * self.scale))
        self._on = True
        return True

    def alive(self):
        return not (self.offline_flag and self.offline_flag.exists()) and not self.offline_reason

    def release(self):
        time.sleep(3 * self.scale)
        self._on = False

    def generate(self, spec, out, on_step, on_phase):
        w, h, steps = spec["width"], spec["height"], spec["steps"]
        total, tail = (v * self.scale for v in baseline(w, h, steps, spec["seconds"], len(spec["refs"])))
        start = time.monotonic()

        def nap(seconds):
            end = time.monotonic() + seconds
            while (rest := end - time.monotonic()) > 0:
                if spec["stop"]():
                    raise Stopped
                time.sleep(min(rest, 0.1))

        if not self.warm:
            for phase, seconds in self.START.items():
                if phase == "loading" or not self._on:
                    on_phase(phase)
                    nap(seconds * self.scale)
            self._on = True
        for i in range(1, steps + 1):
            nap((total - tail) / steps)
            if i == 6 and "模拟失败" in spec["prompt"]:
                raise RuntimeError("SamplerCustomAdvanced 出错：模拟的内部错误")
            on_step(i, steps, time.monotonic() - start)
        t = time.monotonic()
        nap(tail / 2)
        on_phase("fetching")
        mock_video(spec["image"], w // 2, h // 2, out, "模拟无声" in spec["prompt"], spec["seconds"])
        time.sleep(max(0, tail - (time.monotonic() - t)))


def mock_video(image, w, h, out, silent, seconds):
    import av
    import numpy as np

    n, rate = h3core.frames_for(seconds), 48000
    with Image.open(image) as img:
        base = h3core.fit_image(img, (w * 5 // 4, h * 5 // 4))
    with av.open(str(out), "w", format="mp4") as box:
        video = box.add_stream("libx264", rate=h3core.FPS)
        video.width, video.height, video.pix_fmt = w, h, "yuv420p"
        audio = box.add_stream("aac", rate=rate)
        for i in range(n):
            k = i / n / 10
            crop = (base.width * k, base.height * k, base.width * (1 - k), base.height * (1 - k))
            box.mux(video.encode(av.VideoFrame.from_image(base.resize((w, h), Image.BILINEAR, box=crop))))
        box.mux(video.encode())
        t = np.arange(int(rate * n / h3core.FPS)) / rate
        wave = np.zeros_like(t) if silent else 0.15 * np.sin(2 * np.pi * 220 * t) * (1 + np.sin(2 * np.pi * 0.5 * t)) / 2
        for at in range(0, len(wave), 1024):
            part = wave[at:at + 1024].astype(np.float32)[None, :]
            frame = av.AudioFrame.from_ndarray(part, format="fltp", layout="mono")
            frame.sample_rate, frame.pts = rate, at
            box.mux(audio.encode(frame))
        box.mux(audio.encode())


def media_seconds(path):
    """读取成片的容器时长，保留音轨比画面稍长的部分。"""
    try:
        import av
        with av.open(str(path)) as box:
            if box.duration and box.duration > 0:
                return box.duration / av.time_base
            return max((float(s.duration * s.time_base) for s in box.streams
                        if s.type in ("video", "audio") and s.time_base and s.duration and s.duration > 0),
                       default=None)
    except (ImportError, OSError, ValueError, EOFError):
        return None


def audio_peak(path):
    """成片的音频峰值（0–1）。没有音轨算 0；没装 PyAV 返回 None。"""
    try:
        import av
        import numpy as np
    except ImportError:
        return None
    with av.open(str(path)) as box:
        if not box.streams.audio:
            return 0.0
        resampler, peak = av.AudioResampler(format="fltp"), 0.0
        for frame in box.decode(audio=0):
            for f in resampler.resample(frame):
                peak = max(peak, float(np.abs(f.to_ndarray()).max(initial=0)))
        return peak


def friendly(error):
    """给用户看的失败原因，细节只进日志。"""
    if getattr(error, "user_message", None):    # 后端自己写好的说明
        return error.user_message
    text = str(error).lower()
    if "out of memory" in text or "oom" in text or "allocation" in text:
        return "显卡内存不够，这条没有生成出来，请稍后重试。"
    if isinstance(error, TimeoutError) and "没有完成" in str(error):
        return "这条花的时间太长，已经停止，请重试。"
    if isinstance(error, (OSError, json.JSONDecodeError)) or type(error).__name__.startswith("WebSocket"):
        return "生成服务中途断开了，请稍后重试。"
    return "生成时出错了，请重试；如果一直失败，换一张图或改一下要求。"


# ---------- 任务与队列 ----------

@dataclass
class Job:
    id: str
    owner: str
    prompt: str
    tier: str
    width: int
    height: int
    seed: int
    created: float
    status: str = "queued"      # queued running done failed cancelled
    turbo: bool = False         # 由档位决定，不能直接提交
    started: float = None
    finished: float = None
    took_s: float = None
    error: str = None
    silent: bool = False
    backup: str = None          # ok 或 failed
    seconds: int = SECONDS      # 用户设定值，重试和计费仍用此值
    actual_seconds: float = None  # MP4 的实测播放时长
    refs: int = 0               # 放了几张参考图
    deleted: float = None       # 删掉的时间。文件和要求都清掉，只留一条空记录算每天的条数
    channel: str = ""           # 空表示显卡，personal 和 model-* 为个人接口，其余为共享接口
    quota_exempt: bool = False
    rejected: bool = False
    channel_stamp: str = ""
    personal_revision: str = ""
    remote: str = ""            # 接口给的任务号。重启后靠它接着问，不重新提交
    out_label: str = ""         # 接口实际会出的比例和分辨率，例如 16:9 · 768p
    library: dict = field(default_factory=dict)
    resolution: str = ""        # 用户选的分辨率，例如 768p。空着表示按画面自动选

    @property
    def steps(self):
        return h3core.steps_for(self.turbo, self.refs)

    @property
    def size(self):
        """估时用的「画布 + 步数」。"""
        return self.width, self.height, self.steps

    @property
    def share(self):
        """占几条每天的额度。"""
        return max(1, (self.seconds + SECONDS - 1) // SECONDS)

    @property
    def filename(self):
        words = file_words(self.prompt) or "视频"
        return f"{datetime.fromtimestamp(self.created, BEIJING):%m%d-%H%M} {words}.mp4"


@dataclass
class Live:
    """正在生成的那条的实时进度，不落盘。"""
    start: float
    cold_s: float               # 预计开机和加载要多久，热启动为 0
    expected: float             # 同上，后端的原话，用来学习
    steps: int
    step: int = 0
    step_at: float = 0
    gaps: list = None
    phase: str = None           # 后端报的阶段
    phase_at: float = 0
    booted: bool = False        # 这条经历过开机
    restarted: bool = False     # 做到一半换过显卡
    queued_gpu: float = 0       # 等显卡空位花掉的时间，不可预计，不算进学习
    stop: bool = False          # 有人点了取消，正在停
    sealed: bool = False        # 成片已经收下，来不及取消了


class ApiOnly:
    """网站不加载本地模型。只提供历史任务所需的计时基准。"""
    name, scale, warm = "api", 1, False


class Studio:
    def __init__(self, settings, config, backend, on_idle=None):
        self.s, self.config, self.backend, self.on_idle = settings, config, backend, on_idle
        self.dirs = {k: settings.data / k for k in ("jobs", "images", "frames")}
        for d in (*self.dirs.values(), settings.output):
            d.mkdir(parents=True, exist_ok=True)
        self.cond = threading.Condition(threading.RLock())
        self.jobs, self.queue, self.running, self.live = {}, [], None, None
        self.seen = {}          # 每个人最近一次来是什么时候，只在内存里
        self.eta = Eta(settings.data / "eta.json", backend)
        self.channels = channels.Channels(settings.data / "channels.json")
        self.personal = personal.Settings(settings.data)
        self.shared_models = Shared(settings.data, self.personal.cipher)
        self.usage = usage.Usage(settings.data)
        self.personal_http = personal.PublicHttp()
        self.api_only = isinstance(backend, ApiOnly)
        self.prefs = channels.Prefs(settings.data / "site.json")
        if self.api_only:
            self.prefs.use_gpu = False
        self.http = channels.Http()
        self.api_lives = {}          # 走接口的任务各自一份进度，不跟显卡那条共用
        self._resume = []            # 重启前已经交给接口的，启动后接着问
        self._balanced = 0.0
        self.online, self._probed = False, float("-inf")
        self.active_at, self._stop = time.monotonic(), False
        self._used, self._releasing = False, None       # 显卡开过没关；正在关显卡的线程
        self.decoding = threading.Semaphore(2)
        self.session = None     # 不是按钮模式时为空，有任务就自动开机
        if settings.manual_gpu and hasattr(backend, "prepare"):
            self.session = Session(self, Bark(settings.bark_url, settings.public_url))
        elif settings.manual_gpu and not self.api_only:
            log.warning("这个生成后端不能手动开关显卡，H3_MANUAL_GPU 不起作用")
        self._restore()

    @property
    def stopping(self):
        return self._stop

    def _restore(self):
        for path in self.dirs["jobs"].glob("*.json"):
            try:
                raw = json.loads(path.read_text(encoding="utf-8"))
                job = Job(**{f.name: raw[f.name] for f in fields(Job) if f.name in raw})
            except (OSError, ValueError, TypeError) as e:
                log.error("任务记录读不出来，跳过 %s：%s", path.name, e)
                continue
            if job.status == "done" and not job.deleted and job.actual_seconds is None:
                job.actual_seconds = media_seconds(self.video_path(job))
            self.jobs[job.id] = job
        for job in sorted(self.jobs.values(), key=lambda j: j.created):
            if self.api_only and not job.channel and job.status in ("running", "queued"):
                job.status, job.finished = "cancelled", time.time()
                job.error = "原出片方式已下线，未转交付费接口。"
                self._save(job)
            elif job.status == "running" and job.channel and job.remote:
                gone = max(0, time.time() - (job.started or job.created))
                self.api_lives[job.id] = Live(time.monotonic() - gone, 0, 0, 100, gaps=[], phase="remote")
                self._resume.append(job)
            elif job.status == "running" or (job.status == "queued" and job.channel):
                job.status, job.finished = "failed", time.time()
                job.error = "服务重启，这条被打断了，请重试。"
                self._save(job)
            elif job.status == "queued":    # 还没开始的不算中断，接着排
                self.queue.append(job.id)

    def _save(self, job):
        write_json(self.dirs["jobs"] / f"{job.id}.json", asdict(job))
        self.usage.video(job)

    def image_path(self, job):
        return self.dirs["images"] / f"{job.id}.jpg"

    def ref_paths(self, job):
        return [self.dirs["images"] / f"{job.id}.r{i}.jpg" for i in range(1, job.refs + 1)]

    def frame_path(self, job):
        return self.dirs["frames"] / f"{job.id}.jpg"

    def video_path(self, job):
        return self.s.output / f"{job.id}.mp4"

    # --- 提交 ---

    def used_today(self, owner):
        """今天做了的，返回 (几条, 折算成几条额度)。"""
        today = datetime.now(BEIJING).date()
        rows = [0 if j.quota_exempt else j.share for j in self.jobs.values() if j.owner == owner and j.status not in ("failed", "cancelled")
                and datetime.fromtimestamp(j.created, BEIJING).date() == today]
        return len(rows), sum(rows)

    def owners(self):
        with self.cond:
            return {j.owner for j in self.jobs.values()}

    def user_list(self):
        """一次遍历统计所有人的今日额度，和生成时的计费规则保持一致。"""
        with self.cond:
            users = self.config.users
            today = datetime.now(BEIJING).date()
            used = dict.fromkeys(users, 0)
            for job in self.jobs.values():
                if (job.owner in users and job.status not in ("failed", "cancelled")
                        and datetime.fromtimestamp(job.created, BEIJING).date() == today):
                    used[job.owner] += 0 if job.quota_exempt else job.share
            return [{"id": u.id, "name": u.name, "joined": u.joined, "admin": u.admin, "disabled": u.disabled,
                     "daily": u.daily, "gpu": u.gpu and not self.api_only, "shared": u.shared, "today": used[u.name],
                     "shared_text": u.admin or u.shared_text, "shared_image": u.admin or u.shared_image,
                     "count_personal": u.count_personal, **{k: getattr(u, k) for k in CAPS},
                     "seen": self.seen.get(u.name)} for u in users.values()]

    def _limits(self, user, share, channel=None, attempt=None):
        """调用方要拿着 cond。只管额度和队长，不看显卡开没开。"""
        if user.daily is not None and (user.count_personal or not providers.is_personal(channel)):
            rest = user.daily - self.used_today(user.name)[1] - self.usage.held_shares(user.name, attempt)
            if rest <= 0:
                raise Fail(429, f"今天的 {user.daily} 条已经用完，明天再来。")
            if share > rest:
                raise Fail(429, f"{share * SECONDS} 秒的算 {share} 条，今天只剩 {rest} 条了，换成短一点的。")
        if channel == "":
            mine = sum(self.jobs[i].owner == user.name for i in self.queue)
            if mine >= self.config.per_user:
                raise Fail(429, f"你已经有 {mine} 条在排队，等做完再提交。")
            if not user.admin and len(self.queue) >= self.config.total:
                raise Fail(429, "现在排队的人太多，请过一会儿再提交。")

    def check_limits(self, user, share=1, force=False):
        # 图片尚未读取，先检查额度。队列限制只适用于确认走显卡的任务。
        with self.cond:
            if force or user.count_personal:
                self._limits(user, share)

    def latest_user(self, user):
        latest = self.config.users.get(user.name)
        if (not latest or latest.disabled or latest.id != user.id or latest.credential_hash != user.credential_hash
                or latest.epoch != user.epoch):
            raise Fail(401, "账号状态已变更，请重新登录。")
        return latest

    def check_room(self, user, share=1, channel="", attempt=None):
        with self.cond:
            user = self.latest_user(user)
            if not channel and not user.gpu:
                raise Fail(403, "管理员尚未为你开放显卡。")
            if channel:
                if not self._channel(user, channel):
                    raise Fail(400, "这个接口不存在，或已经停用。")
            elif not self.prefs.use_gpu:
                raise Fail(409, "管理员已关闭显卡，请重新选择出片方式。")
            elif not self.online:
                reason = getattr(self.backend, "offline_reason", None) or "生成服务还没准备好，请稍后再提交。"
                if not user.admin:
                    reason = "现在还不能生成，请稍后再试。"
                raise Fail(503, reason)
            self._limits(user, share, channel, attempt)

    def submit(self, user, prompt, tier, data=None, source=None, seconds=SECONDS, refs=(), channel="", resolution="", revision="",
               attempt=None, stamp=None, meter_key=None):
        """data 是刚上传的图片内容；source 是已经存好的底图路径，两者给一个。refs 是参考图内容。
        网页明确提交出片方式。旧客户端未选时按账户默认设置。"""
        channel = (channel or "").strip()
        prompt = re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", prompt.replace("\r\n", "\n")).strip()
        if not prompt:
            raise Fail(400, "请先写一句要求。")
        if len(prompt) > PROMPT_MAX:
            raise Fail(400, f"要求太长了，最多 {PROMPT_MAX} 字。")
        if tier not in self.config.tiers:
            raise Fail(400, "没有这个档位。")
        if not isinstance(seconds, int) or not 1 <= seconds <= 60:
            raise Fail(400, "不能做这个时长。")
        if len(refs) > h3core.REFS_MAX:
            raise Fail(400, f"参考图最多 {h3core.REFS_MAX} 张。")
        channel = self._resolve_channel(user, channel)
        row = self._channel(user, channel) if channel else None
        if channel and not row:
            raise Fail(400, "这个接口不存在，或已经停用。")
        if channel and revision and revision != row.get("revision"):
            raise Fail(409, "接口已变更，请刷新再提交。")
        if row and len(refs) > row.get("max_refs", h3core.REFS_MAX):
            raise Fail(400, "该视频协议只支持一张首帧，请移除额外参考图。")
        if not channels.seconds_ok(row, seconds):
            if row:
                lo, hi = channels.span(row)
                raise Fail(400, f"这个接口只能做 {lo:g} 到 {hi:g} 秒。" if lo != hi else f"这个接口只能做 {lo:g} 秒。")
            raise Fail(400, "不能做这个时长。")
        resolution = str(resolution or "").strip()
        if row and resolution and resolution not in (row.get("resolutions") or []):
            raise Fail(400, "这个接口没有这个分辨率。")
        if row and tier not in channels.offers(row):
            tier = "standard"       # 接口没有这一档，照实记成标准
        self.check_room(user, max(1, (seconds + SECONDS - 1) // SECONDS), channel, attempt)
        with self.decoding:
            if source:
                try:
                    with Image.open(source) as original:
                        scale = min(1, SOURCE_MAX_SIDE / max(original.size))
                        img = h3core.fit_image(original, tuple(max(1, round(s * scale)) for s in original.size))
                except OSError:
                    raise Fail(410, "原来的图片已经不在了，请重新上传。") from None
            else:
                img = read_image(data)
            extra = []
            for i, ref in enumerate(refs, 1):
                try:
                    small = read_image(ref)
                except Fail as e:
                    raise Fail(e.status, f"参考图 {i}：{e.message}") from None
                small.thumbnail((REF_MAX_SIDE, REF_MAX_SIDE))
                extra.append(small)
            width, height = h3core.pick_canvas(*img.size, TIERS[tier]["canvas"])
            label = channels.look(row, width, height, resolution) if row else ""
            job = Job(attempt or secrets.token_hex(12), user.name, prompt, tier, width, height,
                      secrets.randbelow(2**48), time.time(), turbo=TIERS[tier]["turbo"], seconds=seconds, refs=len(extra),
                      channel=channel, out_label=label, resolution=resolution,
                      personal_revision=row["revision"] if providers.is_personal(channel) else "",
                      channel_stamp=(channel_stamp(row) if channel and not providers.is_personal(channel) else ""))
            try:
                for small, path in zip(extra, self.ref_paths(job)):
                    small.save(path, "JPEG", quality=92, subsampling=0)
                img.save(self.image_path(job), "JPEG", quality=95, subsampling=0)
                h3core.fit_image(img, (width // 2, height // 2)).save(self.frame_path(job), "JPEG", quality=86)
                with self.cond:
                    self.check_room(user, job.share, channel, attempt)   # 解码期间别人可能已经占了位置
                    if providers.is_personal(channel) and not self.personal.for_job(job):
                        raise Fail(409, "接口已变更，请刷新再提交。")
                    current = self.latest_user(user)
                    if job.channel_stamp and (channel_stamp(self._channel(current, channel)) != job.channel_stamp or
                                              stamp and stamp != job.channel_stamp):
                        raise Fail(409, "共享接口已变更，请重新确认。")
                    payer = "gpu" if not channel else "personal" if providers.is_personal(channel) else "shared"
                    job.quota_exempt = payer == "personal" and not current.count_personal
                    model = {**(row or {"price":"0"}), "id": channel or "gpu"}
                    self.usage.begin(current, usage.entry(job.id, "video", model, seconds, payer, "video", key=meter_key))
                    try:
                        self._save(job)
                    except Exception:
                        self.usage.finish(job.id, "failed", "未能保存任务，未派发。")
                        raise
                    self.jobs[job.id] = job
                    if job.channel:
                        self._arm_api(job)
                    else:
                        self.queue.append(job.id)
                    self.active_at = time.monotonic()
                    self.cond.notify_all()
            except BaseException:
                for path in (self.image_path(job), self.frame_path(job), *self.ref_paths(job)):
                    path.unlink(missing_ok=True)
                raise
        if job.channel:
            threading.Thread(target=self._run_api, args=(job,), daemon=True, name="h3-api").start()
            log.info("任务 %s 直接开始：%s，接口 %s", job.id, user.name, self._channel_label(job))
        else:
            log.info("任务 %s 已排队：%s，%s，%dx%d，%d 秒%s", job.id, user.name, tier, width, height, seconds,
                     f"，参考图 {job.refs} 张" if job.refs else "")
        return job

    def retire_gpu(self):
        """改为不用显卡：排队的显卡任务退回，正在抢或已经开着的卡停掉。正在做的那条做完再关。"""
        with self.cond:
            for i in list(self.queue):
                job = self.jobs[i]
                if job.channel:
                    continue
                self.queue.remove(i)
                job.status, job.finished = "failed", time.time()
                job.error = "已改为接口出片，这条退回了，不占今天的条数。"
                self._save(job)
        if not self.session:
            return
        try:
            if self.session.mode == "grabbing":
                self.session.cancel()
            elif self.session.mode == "open":
                self.session.close()
        except Fail as e:
            log.warning("关显卡没完成：%s", e.message)

    def can_personal(self, user):
        return user.admin or self.prefs.allow_personal

    def require_personal(self, user):
        if not self.can_personal(user):
            raise Fail(403, "管理员已关闭个人接口，请使用已授权的共享接口。")

    def content_model(self, user, ident):
        user = self.latest_user(user)
        if not isinstance(ident, str):
            raise Fail(400, "请选择模型。")
        if ident.startswith("shared-"):
            return self.shared_models.resolve(user, ident)
        self.require_personal(user)
        return providers.resolve(self.personal.read(user), ident)

    def model_view(self, user, editor=False):
        settings = self.personal.read(user)
        if editor and self.can_personal(user):
            settings = suppliers.workspace(settings)
        return self.shared_models.view(user, settings, self.can_personal(user), editor)

    def invoke(self, user, row, operation, execute, attempt=None, key=None):
        def authorize():
            with self.cond:
                current = self.latest_user(user)
                if self.content_model(current, row["id"]) != row:
                    raise Fail(409, "模型已变更，请重新确认。")
                return current
        return self.usage.run(user, row, operation, execute, attempt, key, authorize)

    def _resolve_channel(self, user, channel):
        if channel == "gpu":
            if self.api_only:
                raise Fail(409, "原出片方式已下线，请重新选择视频接口。")
            return ""
        if channel:
            return channel
        settings = self.personal.read(user)
        chosen = settings.get("default")
        if self.api_only and chosen in ("", "gpu"):
            raise Fail(409, "原出片方式已下线，请在「我的配置」选择视频接口。")
        if chosen is not None:
            return chosen
        if settings.get("video_choice_required"):
            raise Fail(409, "原来的模型已经删除，请重新选择出片方式。")
        if user.gpu and self.prefs.use_gpu:
            return ""
        enabled = self.channels.public() if user.shared else []
        if len(enabled) == 1:
            return enabled[0]["id"]
        if not enabled:
            if not self.can_personal(user):
                raise Fail(403, "暂无可用的出片方式，请联系管理员授权共享视频接口。")
            raise Fail(400, "还没有可用的视频接口，请到「我的配置」添加自己的接口。")
        raise Fail(400, "请选择用哪个接口。")

    def _channel(self, user, channel):
        if channel.startswith("model-"):
            self.require_personal(user)
            row = providers.resolve(self.personal.read(user), channel)
            return row if row and row["category"] == "video" else None
        if channel == "personal":
            self.require_personal(user)
            return self.personal.read(user).get("channel")
        if not user.shared:
            raise Fail(403, "管理员尚未为你开放共享接口。")
        row = self.channels.get(channel)
        return row if row and row.get("enabled") else None

    def _job_channel(self, job):
        return self.personal.for_job(job) if providers.is_personal(job.channel) else self.channels.get(job.channel)

    def _channel_label(self, job):
        return "我的接口" if providers.is_personal(job.channel) else self.channels.label(job.channel)

    def _channel_typical(self, job):
        return (self._job_channel(job) or {}).get("typical_s") or 180

    def _arm_api(self, job):
        """调用方拿着 cond。接口任务不进显卡队列，标成正在做。"""
        job.status, job.started = "running", time.time()
        self.api_lives[job.id] = Live(time.monotonic(), 0, 0, 100, gaps=[])
        self._save(job)

    def _run_api(self, job):
        live = self.api_lives.get(job.id)
        self._work(job, live)

    def cancel(self, job):
        """排队的马上取消；正在做的让它停下来，停好才算取消。"""
        with self.cond:
            live = self.api_lives.get(job.id)
            if live is None and job.id == self.running:
                live = self.live
            if job.remote:
                raise Fail(409, "已经提交，不能中断。离开页面也会做完。")
            if live and not live.sealed:
                if not live.stop:
                    live.stop = True
                    log.info("任务 %s 正在取消", job.id)
                return
            if job.id not in self.queue:
                raise Fail(409, "这条已经做完或停下了，不用取消。")
            self.queue.remove(job.id)
            job.status, job.finished = "cancelled", time.time()
            self._save(job)

    def delete(self, job, by):
        """删掉做完的作品，找不回来。记录留着，不然删一条就能多做一条。"""
        with self.cond:
            if job.status in ("queued", "running"):
                raise Fail(409, "这条还没做完，先取消再删。")
            files = [self.image_path(job), self.frame_path(job), self.video_path(job), *self.ref_paths(job)]
            if self.s.backup and job.backup:
                files.append(self.s.backup / self._backup_name(job))
            job.deleted, job.prompt, job.error = time.time(), "", None
            job.library = {}
            self._save(job)
        for path in files:
            path.unlink(missing_ok=True)
        log.info("作品 %s 已删除，做的人 %s，删的人 %s", job.id, job.owner, by.name)

    # --- 时间和状态 ---

    def _remaining(self, now, job=None, live=None):
        job = job or self.jobs[self.running]
        live = live or self.live
        if job.channel:
            # 进度停住超过一分半，或已经超出平时耗时，就不再编一个剩余时间
            if now - (live.step_at or live.start) > 90:
                return None
            left = self._channel_typical(job) - (now - live.start)
            return left if left > 15 else None
        total, tail = self.eta.total(*job.size, job.seconds, job.refs), self.eta.tail(*job.size, job.seconds, job.refs)
        if not live.step:
            waited = live.queued_gpu + (now - live.phase_at if live.phase == "waiting_gpu" else 0)
            rest, load = total + live.cold_s - (now - live.start - waited), BASELINE_COLD * self.eta.scale
            if live.phase == "loading":             # 开机比预计快或慢，到这一步就只剩加载模型了
                return max(min(rest, total + load - (now - live.phase_at)), total * 0.95)
            return max(rest, total + load if live.phase in BEFORE else total * 0.95)
        gaps = sorted(live.gaps)
        per_step = gaps[len(gaps) // 2] if gaps else (total - tail) / live.steps
        left = live.steps - live.step
        # 一步没走完之前，剩余时间不会低于「后面几步 + 收尾」
        floor = (left - 1) * per_step + tail if left else min(tail, 2)
        return max(left * per_step + tail - (now - live.step_at), floor, 1)

    def order(self, user=None):
        """接下来按什么顺序做。一人一条轮着来，做完一条排到队尾。
        给了 user，就用 None 标出此人现在再交一条会排在哪。"""
        now, waiting, last = time.time(), {}, {}
        for i in self.queue:
            waiting.setdefault(self.jobs[i].owner, []).append((self.jobs[i].created, i))
        if user:
            waiting.setdefault(user.name, []).append((now, None))
        for j in self.jobs.values():
            if j.owner in waiting and j.started and j.finished:
                last[j.owner] = max(last.get(j.owner, 0), j.finished)
        if self.running:
            last[self.jobs[self.running].owner] = now + 0.5     # 正在做的人，做完才重新排
        due, line = {o: max(rows[0][0], last.get(o, 0)) for o, rows in waiting.items()}, []
        while due:
            owner = min(due, key=due.get)
            line.append(waiting[owner].pop(0)[1])
            if waiting[owner]:
                due[owner] = now + 1 + len(line)
            else:
                del due[owner]
        return line

    def _gpu_open(self):
        """现在交一条走显卡的，会不会马上轮到做。"""
        return self.online and not (self.session and not self.session.usable())

    def _blocks(self, job):
        """这条会不会占住后面的人。显卡没开时，等显卡的不挡住已经配好的接口。"""
        return (self._job_channel(job) or {}).get("enabled") if job.channel else self._gpu_open()

    def _cost(self, job, cold, extra):
        if job.channel:
            return self._channel_typical(job)
        return self.eta.total(*job.size, job.seconds, job.refs) + (extra if cold else 0)

    def timeline(self, user):
        """返回 {排队任务: (前面几条, 还要等几秒, 自己几秒)}，和此人再交一条时的 (前面几条, 等几秒, 要不要加载模型)。"""
        ahead, wait, new = 0, 0, None
        if self.running:
            ahead, wait = 1, self._remaining(time.monotonic())
        running = self.jobs.get(self.running) if self.running else None
        cold = not self.backend.warm and not (running and not running.channel)
        extra = self.eta.cold
        rows = {}
        for i in self.order(user):
            if i is None:
                new = ahead, wait, cold
                continue
            job = self.jobs[i]
            own = self._cost(job, cold, extra)
            rows[i] = (ahead, wait, own)
            ahead += 1
            if self._blocks(job):
                wait += own
                if not job.channel:
                    cold = False
        return rows, new

    def view(self, job, user, rows):
        if job.deleted:
            return {"id": job.id, "gone": True}
        out = {"id": job.id, "status": job.status, "prompt": job.prompt, "tier": job.tier,
               "tier_label": TIERS.get(job.tier, {}).get("label", ""), "width": job.width, "height": job.height, "created": job.created,
               "seconds": job.seconds, "refs": job.refs, "out_label": job.out_label, "finished": job.finished, "took_s": job.took_s, "error": job.error, "silent": job.silent,
               "mine": job.owner == user.name, "owner": job.owner}
        if out["mine"]:
            out["favorite"] = job.library.get("favorite", False)
            out["meta_rev"] = job.library.get("rev", 0)
        if job.channel:
            out["channel"] = job.channel
            out["channel_name"] = self._channel_label(job)
            if providers.is_personal(job.channel):
                if out["mine"]:
                    out["revision"] = job.personal_revision
                else:
                    out["channel_name"] = "个人接口"
                    if job.error:
                        out["error"] = "个人接口生成失败。"
            out["resolution"] = job.resolution
        if job.status == "queued" and job.id in rows:
            ahead, wait, own = rows[job.id]
            hold = None if job.channel or not self.prefs.use_gpu else (self.session and self.session.hold())
            out.update(ahead=ahead, hold=hold)
            if not job.channel and not self.prefs.use_gpu:
                out["error"] = "已改为接口出片，这条退回了，不占今天的条数。"
            elif job.channel and not (self._job_channel(job) or {}).get("enabled"):
                out["error"] = "这个接口已经停用，取消后可以换一个。"
            elif not hold:        # 不知道什么时候开机，就不给时间
                out.update(wait_s=round(wait), remaining_s=round(wait + own))
        elif job.id == self.running or job.id in self.api_lives:
            live = self.api_lives.get(job.id) or self.live
            if not live:
                return out
            if job.channel:
                left = self._remaining(time.monotonic(), job, live)
                out.update(phase=live.phase or "preparing", step=live.step, steps=100, boot=False, stopping=live.stop,
                           sent=bool(job.remote), remaining_s=None if left is None else round(left))
                return out
            if live.step >= live.steps:
                phase = "fetching" if live.phase == "fetching" else "finishing"
            elif live.step:
                phase = "sampling"
            else:
                phase = live.phase or ("loading" if live.cold_s else "preparing")
            out.update(phase=phase, step=live.step, steps=live.steps, boot=live.booted and self.prefs.use_gpu and not job.channel,
                       stopping=live.stop, remaining_s=round(self._remaining(time.monotonic(), job, live)))
        elif job.status == "done":
            out["video"] = self.video_path(job).is_file()
            out["filename"] = job.filename
            out["actual_seconds"] = job.actual_seconds
        return out

    def views(self, ids, user):
        with self.cond:
            rows = self.timeline(user)[0]
            return [self.view(self.jobs[i], user, rows) for i in ids if i in self.jobs]

    def state(self, user, everyone, *, page=0, focus="", watch=(), summary=False):
        with self.cond:
            rows, (count, wait, cold) = self.timeline(user)
            shown = [] if summary else [j for j in self.jobs.values() if (everyone or j.owner == user.name) and j.status != "cancelled" and not j.deleted]
            shown.sort(key=lambda j: j.created, reverse=True)
            gallery = {}
            if page:
                # 进行中的任务始终可见，不占用作品页的六个位置。
                ids = [j.id for j in shown if j.status in ("done", "failed")]
                pages = max(1, (len(ids) + PAGE_SIZE - 1) // PAGE_SIZE)
                page = ids.index(focus) // PAGE_SIZE + 1 if focus in ids else min(pages, max(1, page))
                start = (page - 1) * PAGE_SIZE
                visible = ids[start:start + PAGE_SIZE]
                gallery["gallery"] = {"page": page, "pages": pages, "start": start, "total": len(ids),
                                      "ids": visible, "prev": ids[start - 1] if start else None,
                                      "next": ids[start + PAGE_SIZE] if page < pages else None}
                needed = set(visible).union(watch)
                shown = [j for j in shown if j.id in needed or j.status in ("queued", "running")]
            else:
                shown = shown[:HISTORY]
            tiers = [self._tier(t) for t in self.config.tiers]
            reason = None if self.online else getattr(self.backend, "offline_reason", None)
            if not user.admin and reason:
                reason = "现在还不能生成，请稍后再试。"
            hold = self.session and self.session.hold() if self.prefs.use_gpu else None
            cold = cold and not hold and self.prefs.use_gpu
            others = {self.jobs[i].owner for i in (*self.queue, *filter(None, [self.running]))} - {user.name}
            crowded = self.prefs.use_gpu and len(others) >= 2 and not user.admin and "fast" in self.config.tiers
            prefs = self.personal.read(user)
            allow_gpu = user.gpu and self.prefs.use_gpu
            available = self.channels.public() if user.shared else []
            allow_personal = self.can_personal(user)
            needs_choice = bool((self.api_only and prefs.get("default") in ("", "gpu")) or
                                prefs.get("video_choice_required") or
                                (not allow_personal and providers.is_personal(prefs.get("default"))))
            if allow_personal:
                available.extend(providers.video_options(prefs))
            if allow_personal and prefs.get("channel"):
                legacy = personal.public(prefs["channel"])
                legacy["name"] = suppliers.display_name(prefs, prefs["channel"],
                                                       prefs["channel"].get("name") or legacy["model"])
                available.append(legacy)
            if not allow_gpu:
                ready = bool(available)
                reason = None if ready else ("还没有可用的视频接口。" if allow_personal else
                                             "暂无可用的出片方式，请联系管理员授权共享视频接口。")
                queue = {"count": 0, "wait_s": 0, "hold": None, "people": 0, "suggest": None, "cold_s": 0, "boot": False}
                online = ready
            else:
                queue = {"count": count, "wait_s": round(wait), "hold": hold,
                         "people": len(others), "suggest": "fast" if crowded else None,
                         "cold_s": round(self.eta.cold) if cold else 0,
                         "boot": cold and self.eta.expected_cold > BASELINE_COLD * self.eta.scale * 1.5}
                online = self.online
            gpu = None
            if user.admin and self.session and (self.prefs.use_gpu or self.session.mode != "off"):
                gpu = self.session.view(True)
            return {"online": online, "offline_reason": reason, "use_gpu": allow_gpu, "gpu": gpu,
                    "access": {"gpu": user.gpu and not self.api_only, "shared": user.shared, "gpu_enabled": self.prefs.use_gpu,
                               "personal": allow_personal, "personal_enabled": self.prefs.allow_personal},
                    **gallery, "jobs": [self.view(j, user, rows) for j in shown],
                    "channels": available, "default_channel": None if needs_choice else prefs.get("default"),
                    "needs_choice": needs_choice,
                    "models": self.model_view(user),
                    "shared_channels": self.channels.availability(), "queue": queue,
                    "tiers": tiers, "today": {"used": self.used_today(user.name)[user.daily is not None], "limit": user.daily}}

    def _tier(self, name):
        """seconds 是默认时长要做多久，times 是各个时长分别要做多久，ref_times 是放了参考图要多久。"""
        tier = TIERS[name]
        canvas, steps, with_refs = h3core.CANVAS[tier["canvas"]], *(h3core.steps_for(tier["turbo"], n) for n in (0, 1))
        return {"id": name, "label": tier["label"], "note": tier["note"], "preview": tier.get("preview", False),
                "shapes": [{"width": w, "height": h, "seconds": round(self.eta.total(w, h, steps)),
                            "times": {s: round(self.eta.total(w, h, steps, s)) for s in LENGTHS},
                            "ref_times": {s: round(self.eta.total(w, h, with_refs, s, 1)) for s in LENGTHS}}
                           for w, h in (canvas["wide"], canvas["wide"][::-1], canvas["square"])]}

    # --- 后台线程 ---

    def start(self):
        if not self.api_only:
            self._thread = threading.Thread(target=self._loop, daemon=True, name="h3-worker")
            self._thread.start()
        if self.session:
            self.session.run()
            log.info("显卡由管理员点按钮开和关")
        for job in self._resume:
            log.info("任务 %s 接着等接口的结果", job.id)
            threading.Thread(target=self._run_api, args=(job,), daemon=True, name="h3-api").start()
        self._resume = []

    def stop(self):
        with self.cond:
            self._stop = True
            self.cond.notify_all()
        if hasattr(self.backend, "close"):
            try:
                self.backend.close()
            except Exception:
                log.exception("关闭生成后端时出错")

    def _pull_balances(self):
        """问一次余额。测连接本来就不花钱，做完一条或隔一会儿问，页面上的数字才会变。"""
        for brief in self.channels.admin():
            if not brief.get("enabled") or brief.get("kind") != "gateway":
                continue
            row = self.channels.get(brief["id"])
            if not row:
                continue
            try:
                self.channels.note_check(row, channels.probe(row, self.http))
            except Exception:
                log.warning("余额没更新：%s", brief.get("name"))

    def _maybe_balances(self):
        if time.monotonic() - self._balanced < 45:
            return
        self._balanced = time.monotonic()
        threading.Thread(target=self._pull_balances, daemon=True, name="h3-balance").start()

    def _probe(self):
        now = time.monotonic()
        if now - self._probed < (5 if self.online else 1):
            return
        alive = self.backend.alive()
        self._probed = time.monotonic()
        if alive != self.online:
            log.info("生成服务%s", "已就绪" if alive else "离线")
        if not alive:
            self.backend.warm = False
        self.online = alive

    def _pick(self):
        """下一条要显卡、而且现在就能做的。接口任务不进这里。没用显卡时，一条都不挑。"""
        if not self.prefs.use_gpu or not self._gpu_open():
            return None
        for i in self.order():
            if not self.jobs[i].channel:
                return self.jobs[i]
        return None

    def _loop(self):
        while not self._stop:
            try:
                self._probe()
                self._maybe_balances()
                with self.cond:
                    busy = self._releasing and self._releasing.is_alive()
                    job = None if busy else self._pick()
                    if not job:
                        if busy or self.session or not self._check_idle():
                            self.cond.wait(0.5)
                        continue
                    self.queue.remove(job.id)
                    job.status, job.started = "running", time.time()
                    cold = not job.channel and not self.backend.warm
                    self.live = Live(time.monotonic(), self.eta.cold if cold else 0,
                                     self.eta.expected_cold if cold else 0, job.steps, gaps=[])
                    if not job.channel:
                        self._used = True
                    self.running = job.id
                self._work(job)
            except Exception:
                log.exception("后台线程出错，继续运行")
                time.sleep(1)

    def _work(self, job, live=None):
        live = live or self.live
        out = self.video_path(job)
        part = out.with_suffix(".part")
        estimate = self.eta.total(*job.size, job.seconds, job.refs) + self.eta.cold

        def on_step(value, total, elapsed):
            with self.cond:
                now = time.monotonic()
                if live.step:
                    live.gaps.append((now - live.step_at) / max(1, value - live.step))
                live.step, live.steps, live.step_at = value, total, now

        def on_phase(key):
            if self.session and key in BEFORE[:2]:      # 按钮模式下不自己重新去抢
                raise GpuLost("生成途中显卡没了")
            with self.cond:
                now = time.monotonic()
                if live.phase == "waiting_gpu":
                    live.queued_gpu += now - live.phase_at
                if key in BEFORE[:2]:
                    if live.step:       # 显卡中途没了，换一台从头来，这条的耗时不拿来学习
                        live.start, live.step, live.gaps = now, 0, []
                        live.queued_gpu, live.restarted = 0, True
                    if not live.expected:       # 以为显卡开着，其实要重开
                        live.expected, live.cold_s = self.eta.expected_cold, self.eta.cold
                    live.booted = True
                elif key == "loading" and not live.expected:    # 模型已经在显存里，只是照例报一声
                    key = "preparing"
                live.phase, live.phase_at = key, now

        def on_task(number):
            job.remote = number
            self._save(job)

        try:
            self._save(job)
            log.info("任务 %s 开始%s", job.id, "（含开机或加载模型）" if live.cold_s else "")
            spec = {"id": job.id, "image": self.image_path(job), "refs": self.ref_paths(job), "prompt": job.prompt, "width": job.width,
                    "height": job.height, "seed": job.seed, "turbo": job.turbo, "steps": job.steps, "seconds": job.seconds,
                    "timeout": max(900, estimate * 5), "stop": lambda: live.stop}
            if job.channel:
                row = self._job_channel(job)
                if job.channel_stamp and (not row or channel_stamp(row) != job.channel_stamp):
                    raise channels.Rejected("共享接口已变更，请核对原接口记录。")
                if not row or not (row.get("enabled") or job.remote):      # 已经交出去的照样取回来
                    raise channels.ApiFail("这个接口已经停用。")
                log.info("任务 %s 走接口 %s", job.id, self._channel_label(job))
                if job.resolution:
                    spec["resolution"] = job.resolution
                spec.update(timeout=channels.TIMEOUT, task=job.remote, on_task=on_task, paused=lambda: self.stopping)
                http = self.personal_http if providers.is_personal(job.channel) else self.http
                channels.run(row, spec, part, on_step, on_phase, http)
            else:
                self.backend.generate(spec, part, on_step, on_phase)
            end = time.monotonic()
            with self.cond:
                if live.stop:       # 停晚了一步，已经做完也不要
                    raise Stopped
                live.sealed = True
            if not part.is_file() or not part.stat().st_size:
                raise RuntimeError("后端没有产出文件")
            os.replace(part, out)
            duration = media_seconds(out)
            took, tail = end - live.start, end - live.step_at if live.step else 0
            try:
                peak = audio_peak(out)
            except Exception as e:
                log.warning("任务 %s 的声音没检测成：%s", job.id, e)
                peak = None
            with self.cond:
                if not job.channel:
                    self.backend.warm = True
                job.status, job.finished, job.took_s = "done", time.time(), round(took, 1)
                job.actual_seconds = duration
                job.silent = peak is not None and peak < SILENT_PEAK
                if job.channel and not providers.is_personal(job.channel):
                    self.channels.learn(job.channel, took - live.queued_gpu)
                elif not job.channel and not live.restarted:
                    self.eta.learn(*job.size, took - live.queued_gpu, tail, live.expected, job.seconds, job.refs)
            log.info("任务 %s 完成，用时 %.1f 秒%s", job.id, took, "，几乎没有声音" if job.silent else "")
            if job.channel and not providers.is_personal(job.channel):
                self._maybe_balances()
        except channels.Paused:
            log.info("任务 %s 先放着，重启后接着等", job.id)
        except Exception as e:
            if live.stop:
                log.info("任务 %s 已取消：%s", job.id, type(e).__name__)
            elif providers.is_personal(job.channel):
                log.warning("个人接口任务 %s 失败，%s", job.id, type(e).__name__)
            elif isinstance(e, channels.ApiFail):       # 对方说的原因就够了，不用整段堆栈
                log.warning("任务 %s 失败：%s", job.id, e.user_message)
            else:
                log.exception("任务 %s 失败", job.id)
            part.unlink(missing_ok=True)
            if live.stop:
                with self.cond:
                    job.status, job.finished = "cancelled", time.time()
            elif job.status != "done":
                with self.cond:
                    job.rejected = isinstance(e, channels.Rejected) and not (job.remote and job.channel_stamp and
                                   channel_stamp(self._job_channel(job) or {}) != job.channel_stamp)
                    job.status, job.finished, job.error = "failed", time.time(), friendly(e)
            self._probed = float("-inf")    # 马上确认后端还在不在
        finally:
            with self.cond:
                if self.running == job.id:
                    self.running = self.live = None
                self.api_lives.pop(job.id, None)
                self.active_at = time.monotonic()
                self._save(job)
        if job.status == "done" and self.s.backup:
            threading.Thread(target=self._backup, args=(job, out), daemon=True).start()

    @staticmethod
    def _backup_name(job):
        return f"{job.filename.removesuffix('.mp4')} {file_words(job.owner)} {job.id[:6]}.mp4"

    def _backup(self, job, out):
        try:
            save_backup(self.s.backup, self._backup_name(job), out)
            job.backup = "ok"
        except Exception as e:
            job.backup = "failed"
            log.error("任务 %s 备份失败：%s", job.id, e)
        with self.cond:
            self._save(job)

    def _check_idle(self):
        """空闲够久就关显卡、调用回调。只看提交和生成，网页开着不算在用。"""
        if not self.s.idle_minutes or time.monotonic() - self.active_at < self.s.idle_minutes * 60:
            return False
        if hasattr(self.backend, "release") and self._used:     # 离线时排着队也要关，免得白烧额度
            self.active_at = time.monotonic()
            self._releasing = threading.Thread(target=self._release, daemon=True, name="h3-release")
            self._releasing.start()
            return True
        if self.queue:
            return False
        self.active_at = time.monotonic()
        log.info("已空闲 %g 分钟，执行关机回调", self.s.idle_minutes)
        try:
            if self.s.idle_flag:
                self.s.idle_flag.write_text(str(time.time()))
            if self.on_idle:
                self.on_idle()
        except Exception:
            log.exception("关机回调出错")
        return True

    def _release(self):
        log.info("已空闲 %g 分钟，关显卡", self.s.idle_minutes)
        try:
            if self.backend.release() is False:
                return
            self.backend.warm = self._used = False
            log.info("显卡已关")
        except Exception:       # 保留 _used，过一个空闲周期再试
            log.exception("关显卡出错")


def read_image(data, *, original=False):
    """先校验并转正。图片作品保留透明通道，视频输入铺白底、缩放。"""
    if not data:
        raise Fail(400, "请先选一张图片。")
    if len(data) > IMAGE_MAX_BYTES:
        raise Fail(413, f"图片太大了，请控制在 {IMAGE_MAX_BYTES >> 20} MB 以内。")
    bad = Fail(400, "这张图读不出来，请换成 JPG、PNG 或 WebP。")
    try:
        img = Image.open(io.BytesIO(data), formats=("JPEG", "PNG", "WEBP"))
    except Image.DecompressionBombError:
        raise Fail(400, "图片尺寸太大了，请缩小后再上传。") from None
    except Exception:
        raise bad from None
    if img.width * img.height > IMAGE_MAX_PIXELS:
        raise Fail(400, "图片尺寸太大了，请缩小后再上传。")
    if min(img.size) < IMAGE_MIN_SIDE:
        raise Fail(400, f"图片太小了，短边至少 {IMAGE_MIN_SIDE} 像素。")
    try:
        img.load()
        img = ImageOps.exif_transpose(img)
        if original:
            alpha = "A" in img.getbands() or "transparency" in img.info
            clean = img.convert("RGBA" if alpha else "RGB")
            clean.info.clear()
            return clean
        k = min(1, SOURCE_MAX_SIDE / max(img.size))
        return h3core.fit_image(img, (max(1, round(img.width * k)), max(1, round(img.height * k))))
    except Exception:
        raise bad from None


# ---------- 网页接口 ----------

SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' blob: data:; "
                               "media-src 'self'; font-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "X-Robots-Tag": "noindex, nofollow",
}


class Headers:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def wrapped(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for k, v in SECURITY_HEADERS.items():
                    headers[k] = v
                headers.setdefault("Cache-Control", "no-cache" if scope["path"].startswith("/static/") else "no-store")
            await send(message)

        await self.app(scope, receive, wrapped if scope["type"] == "http" else send)


def capped(request, limit, message):
    """限制请求体大小。不只信 Content-Length，边收边数。"""
    length = request.headers.get("content-length", "")
    if length.isdigit() and int(length) > limit:
        raise Fail(413, message)
    seen = 0

    async def receive():
        nonlocal seen
        part = await request.receive()
        seen += len(part.get("body", b""))
        if seen > limit:
            raise Fail(413, message)
        return part

    return Request(request.scope, receive)


def load_secret(path):
    if not path.exists():
        path.write_bytes(secrets.token_bytes(32))
        os.chmod(path, 0o600)
    return path.read_bytes()


def make_backend(settings):
    if settings.backend == "api":
        return ApiOnly()
    if settings.backend == "mock":
        return MockBackend(settings.mock_speed, settings.data / "mock_offline")
    if settings.backend == "comfy":
        return ComfyBackend(settings.comfy_host, settings.comfy_dir)
    if settings.backend == "colab":
        from colab_backend import ColabBackend
        return ColabBackend(settings.data)
    raise SystemExit("H3_BACKEND 只能是 colab、comfy 或 mock")


# HTML 每次重新取，脚本、样式和图标可能被浏览器或 CDN 缓存数小时。
# 只处理项目自带的静态路径，保留 SVG 引用末尾的 #符号名。
_ASSET = re.compile(r'(?P<attr>(?:src|href)=")(?P<url>/static/[\w/-]+\.(?:css|js|svg))(?=["#])')


def web_page(name, initial=None):
    versions = {}

    def versioned(match):
        url = match["url"]
        if url not in versions:
            content = (WEB / url.lstrip("/")).read_bytes()
            versions[url] = hashlib.sha256(content).hexdigest()[:16]
        return f'{match["attr"]}{url}?v={versions[url]}'

    html = (WEB / name).read_text(encoding="utf-8")
    if "<!-- creative-tools -->" in html:
        html = html.replace("<!-- creative-tools -->", (WEB / "creative-tools.html").read_text(encoding="utf-8"))
    html = _ASSET.sub(versioned, html)
    if initial is not None:
        # 只在已鉴权的 no-store 页面附带首屏数据，用户输入不能结束 JSON 标签。
        data = json.dumps(initial, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        html = html.replace("</body>", f'<script type="application/json" id="initial">{data}</script></body>', 1)
    return HTMLResponse(html)


def create_app(settings, backend=None, on_idle=None):
    settings.data.mkdir(parents=True, exist_ok=True)
    friends = Friends(settings.data / "friends.json")
    config = Config(settings.config, friends)
    auth, guard = Auth(config, load_secret(settings.data / "secret.key")), LoginGuard(settings.client_ip_header)
    registration_guard = LoginGuard(settings.client_ip_header)
    # 仅显式注入的旧后端保留原测试路径，环境变量不能启用本地任务。
    studio = Studio(settings, config, backend if backend is not None else ApiOnly(), on_idle)
    boards = Boards(settings.data, settings.backup, studio)
    library = Library(boards)
    cookie = "h3_session" if settings.insecure_cookie else "__Host-h3_session"

    @asynccontextmanager
    async def lifespan(app):
        studio.start()
        yield
        studio.stop()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.studio = studio
    app.add_middleware(Headers)

    @app.exception_handler(Fail)
    async def on_fail(request, e):
        headers = {"Retry-After": str(e.retry_after)} if e.retry_after else None
        return JSONResponse({"error": e.message}, e.status, headers)

    @app.exception_handler(HTTPException)
    async def on_http(request, e):
        text = {404: "没有找到。", 405: "不支持这个操作。"}.get(e.status_code, "请求不正确。")
        return JSONResponse({"error": text}, e.status_code)

    @app.exception_handler(Exception)
    async def on_crash(request, e):     # 细节由 uvicorn 写进日志
        return JSONResponse({"error": "服务出了点问题，请稍后重试。"}, 500, dict(SECURITY_HEADERS))

    def current(request: Request):
        user = auth.verify(request.cookies.get(cookie))
        if not user:
            raise Fail(401, "请先登录。")
        studio.seen[user.name] = time.time()
        return user

    def same_site(request: Request):
        """跨站表单带不了自定义请求头，跨站脚本会被预检拦下。"""
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise Fail(403, "请求来源不对，请刷新页面再试。")
        if not request.headers.get("x-csrf-token"):
            raise Fail(403, "页面已过期，请刷新后再试。")

    def writer(request: Request, _=Depends(same_site), user=Depends(current)):
        good = auth.csrf(request.cookies[cookie])
        if not hmac.compare_digest(good.encode(), request.headers["x-csrf-token"].encode()):
            raise Fail(403, "页面已过期，请刷新后再试。")
        return user

    def find(job_id, user):
        job = studio.jobs.get(job_id)
        if not job or job.deleted or not (user.admin or job.owner == user.name):
            raise Fail(404, "没有找到这条任务。")    # 别人的和不存在的不区分
        return job

    @app.get("/health")
    def health():
        return {"ok": True}

    def identity(request, user):
        studio.seen[user.name] = time.time()
        return {"name": user.name, "admin": user.admin, "csrf": auth.csrf(request.cookies[cookie])}

    def live_state(request, user, everyone=False, **options):
        out = studio.state(user, everyone, **options)
        out["me"] = identity(request, user)
        out["limits"] = {"count_personal": user.count_personal, "prompt": PROMPT_MAX, "image_mb": IMAGE_MAX_BYTES >> 20, "seconds": SECONDS,
                         "lengths": LENGTHS, "refs": h3core.REFS_MAX}
        return out

    def page(request, name):
        user = auth.verify(request.cookies.get(cookie))
        if not user:
            return RedirectResponse("/login", 303)
        if name == "index.html":
            number = request.query_params.get("page", "")
            return web_page(name, live_state(request, user, page=int(number) if re.fullmatch(r"[1-9][0-9]{0,7}", number) else 1))
        if name == "my-config.html":
            return web_page(name, config_state(request, user))
        live = live_state(request, user)
        with boards.lock:
            listing = boards.listing(user)
            live["first_board"] = boards.full(listing[0]["id"], user) if listing else None
        return web_page(name, live)

    @app.get("/")
    def home(request: Request):
        return page(request, "index.html")

    @app.get("/board")
    def board_page(request: Request):
        return page(request, "board.html")

    @app.get("/my-config")
    def my_config_page(request: Request):
        return page(request, "my-config.html")

    @app.get("/usage")
    @app.get("/admin/models")
    def model_page(request: Request):
        user = auth.verify(request.cookies.get(cookie))
        if not user:
            return RedirectResponse("/login", 303)
        if request.url.path == "/admin/models" and not user.admin:
            return RedirectResponse("/", 303)
        return web_page("usage.html", {"me": identity(request, user)})

    @app.get("/admin/users")
    @app.get("/admin")
    def admin_page(request: Request):
        user = auth.verify(request.cookies.get(cookie))
        if not user:
            return RedirectResponse("/login", 303)
        if not user.admin:
            return RedirectResponse("/", 303)
        if request.url.path.endswith("/users"):
            return web_page("users.html", {"me": identity(request, user), "directory": list_users(user)})
        live = live_state(request, user, everyone=True)
        live["directory"] = list_users(user)
        live["admin_channels"] = channel_list(user)["channels"]
        return web_page("admin.html", live)

    @app.get("/login")
    def login_page(request: Request):
        if auth.verify(request.cookies.get(cookie)):
            return RedirectResponse("/", 303)
        return web_page("login.html")

    @app.post("/api/login")
    async def login(request: Request, _=Depends(same_site)):
        body = await read_body(request)
        name, password = body.get("name"), body.get("password")
        if (set(body) != {"name", "password"} or not isinstance(name, str) or not name.strip()
                or not isinstance(password, str) or not password or len(password) > 128):
            raise Fail(400, "请填写用户名和密码。")
        stamp = guard.begin(request)
        try:
            user = await run_in_threadpool(auth.match_password, name.strip(), password)
        except UnicodeError:
            user = None
        if not user:
            log.warning("登录失败")
            raise Fail(401, "用户名或密码不正确，或账号已停用。")
        guard.success(request, stamp)
        return enter({"ok": True}, studio.latest_user(user))

    def enter(body, user):
        response = JSONResponse(body)
        response.set_cookie(cookie, auth.issue(user), max_age=SESSION_DAYS * 86400, path="/", httponly=True,
                            samesite="lax", secure=not settings.insecure_cookie)
        return response

    # --- 注册与用户管理 ---

    def host(user=Depends(writer)):
        if not user.admin:
            raise Fail(403, "仅管理员可操作。")
        return user

    def staff(user=Depends(current)):
        if not user.admin:
            raise Fail(403, "只有管理员能进后台。")
        return user

    @app.get("/api/registration")
    def registration():
        return {"enabled": friends.registration}

    def create_user(body, public):
        if studio.api_only and "gpu" in body:
            raise Fail(400, "不再支持显卡授权。")
        config.refresh()
        taken = {*studio.owners(), *boards.owners(), *studio.personal.rows}
        return friends.add(body, config, taken, public)

    @app.post("/api/register")
    async def register(request: Request, _=Depends(same_site)):
        if auth.verify(request.cookies.get(cookie)):
            raise Fail(409, "已登录，请先退出当前账号。")
        if not friends.registration:
            raise Fail(403, "注册已关闭，请联系管理员添加账号。")
        registration_guard.begin(request)
        user = await run_in_threadpool(create_user, await read_body(request), True)
        return enter({"name": user.name}, user)

    @app.post("/api/admin/registration")
    async def set_registration(request: Request, user=Depends(host)):
        friends.set_registration((await read_body(request)).get("enabled"))
        return registration()

    @app.get("/api/admin/users")
    def list_users(user=Depends(staff)):
        return {"users": studio.user_list(), "registration": friends.registration,
                "default_daily": config.default_daily}

    @app.post("/api/admin/users")
    async def add_user(request: Request, user=Depends(host)):
        added = await run_in_threadpool(create_user, await read_body(request), False)
        return {"id": added.id, "name": added.name}

    def change_user(uid, fields):
        with studio.cond:
            target = next((u for u in config.users.values() if u.id == uid), None)
            if not target:
                raise Fail(404, "找不到这个账号，请刷新。")
            if target.admin:
                raise Fail(403, "管理员账号由服务器配置管理。")
            clearing = fields is None or "password" in fields
            if clearing and any(j.owner == target.name and j.status in ("queued", "running") and
                                (fields is None or providers.is_personal(j.channel)) for j in studio.jobs.values()):
                raise Fail(409, "还有任务在排队或生成，请先停用账号，等任务结束后再试。")
            friends.change(target, fields)
            if clearing and target.name in studio.personal.rows:
                try:
                    studio.personal.update(target, channel=None, default=None, bindings={}, credentials={}, suppliers={},
                                           defaults={}, video_choice_required=False)
                except OSError as exc:
                    log.error("账号 %s 旧个人配置清理失败：%s", target.id, exc)
                    raise Fail(500, "账号变更已生效，旧接口已失效，但未能清除加密记录。请检查数据卷。") from None
        return {"ok": True}

    @app.post("/api/admin/users/{uid}")
    async def edit_user(uid: str, request: Request, user=Depends(host)):
        body = await read_body(request)
        if studio.api_only and "gpu" in body:
            raise Fail(400, "不再支持显卡授权。")
        return await run_in_threadpool(lambda: change_user(uid, changes(body)))

    @app.post("/api/admin/users/{uid}/delete")
    def delete_user(uid: str, user=Depends(host)):
        return change_user(uid, None)

    @app.post("/api/logout")
    def logout(user=Depends(writer)):
        response = JSONResponse({"ok": True})
        response.delete_cookie(cookie, path="/", httponly=True, samesite="lax", secure=not settings.insecure_cookie)
        return response

    @app.get("/api/state")
    def state(request: Request, everyone: str = "", board: str = "", page: int = 0, focus: str = "",
              watch: str = "", summary: str = "", user=Depends(current)):
        out = live_state(request, user, user.admin and everyone == "1", page=page, focus=focus,
                         watch=watch.split(",")[:HISTORY], summary=summary == "1")
        if board:
            out["board"] = boards.live(board, user)
        return out

    async def read_form(request, allowed, refs=0):
        """收表单：限大小、限字段。返回 (文字字段, 图片内容)；允许参考图时再多返回一个列表。"""
        too_big = f"图片太大了，请控制在 {IMAGE_MAX_BYTES >> 20} MB 以内。"
        body = capped(request, IMAGE_MAX_BYTES * (2 if refs else 1) + 65536, too_big)
        try:
            form = await body.form(max_files=1 + refs, max_fields=8, max_part_size=32768)     # 5000 字都是表情也放得下
        except HTTPException:
            raise Fail(400, "提交的内容不完整，请重试。") from None
        try:
            if set(form) - allowed - {"image"} - ({"ref"} if refs else set()):
                raise Fail(400, "提交了不支持的选项。")
            text = {k: form[k] for k in form if k not in ("image", "ref")}
            if not all(isinstance(v, str) for v in text.values()):
                raise Fail(400, "提交的内容不正确。")
            image = form.get("image")
            image = None if image is None or isinstance(image, str) else await image.read()
            more = form.getlist("ref")
            if any(isinstance(r, str) for r in more):
                raise Fail(400, "提交的内容不正确。")
            return (text, image, [await r.read() for r in more]) if refs else (text, image)
        finally:
            await form.close()

    async def read_body(request, limit=4096):
        try:
            body = await capped(request, limit, "内容太多了。").json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            raise Fail(400, "提交的内容不正确。")
        return body

    def ensure_idle(user):
        if any(j.owner == user.name and j.channel == "personal" and j.status == "running"
               for j in studio.jobs.values()):
            raise Fail(409, "个人接口还有任务在制作，完成后再修改或删除。")

    def model_settings(user):
        user = studio.latest_user(user)
        studio.require_personal(user)
        return studio.personal.read(user)

    @app.get("/api/my-config/state")
    def config_state(request: Request, user=Depends(current)):
        with studio.cond:
            user = studio.latest_user(user)
            live = live_state(request, user, summary=True)
            live["models"] = studio.model_view(user, editor=True)
            return live

    @app.post("/api/my-config/suppliers/{action}")
    async def change_supplier(action: str, request: Request, user=Depends(writer)):
        if action not in ("save", "delete"):
            raise Fail(400, "不支持的供应商操作。")
        body = await read_body(request, 8192)
        with studio.cond:
            settings = suppliers.workspace(model_settings(user))
            ident, changes = suppliers.update(settings, body, action == "delete")
            if any(j.owner == user.name and j.status in ("running", "queued")
                   and j.channel in settings["bindings"]
                   and changes["bindings"].get(j.channel) != settings["bindings"][j.channel]
                   for j in studio.jobs.values()):
                raise Fail(409, "此供应商有视频正在生成，请稍后修改连接。")
            suppliers.persist(studio.personal, user, settings, changes)
        return {"id": ident}

    @app.get("/api/my-config/connections")
    def connections(user=Depends(current)):
        with studio.cond:
            user = studio.latest_user(user)
            result = studio.model_view(user, editor=True)
            if result is None:
                studio.require_personal(user)
            return result

    @app.post("/api/my-config/catalog")
    async def catalog(request: Request, user=Depends(writer)):
        body = await read_body(request, 8192)
        with studio.cond:
            row = providers.prepare(suppliers.workspace(model_settings(user)), body, discovery=True)
        found = await run_in_threadpool(providers.catalog, row, studio.personal_http)
        return {"models": list(found)[:2000]}

    @app.post("/api/my-config/connections/{action}")
    async def change_connection(action: str, request: Request, user=Depends(writer)):
        body = await read_body(request, 8192)
        if action not in ("save", "delete", "default") or not isinstance(body.get("id", ""), str):
            raise Fail(400, "请检查配置操作。")
        with studio.cond:
            if action == "default" and body.get("id", "").startswith("shared-"):
                row = studio.content_model(user, body["id"])
                if row["revision"] != body.get("revision"):
                    raise Fail(409, "共享模型已变更，请刷新。")
                defaults = dict(studio.personal.read(user).get("defaults", {}))
                defaults[row["category"]] = row["id"]
                studio.personal.update(user, defaults=defaults)
                return {"ok": True}
            original = model_settings(user)
            managed = "supplier_id" in body or body.get("id") == "personal"
            settings = suppliers.workspace(original) if managed else original
            if action == "save":
                row = providers.prepare(settings, body)
            else:
                row = providers.resolve(settings, body.get("id"))
                if not row or row["revision"] != body.get("revision"):
                    raise Fail(409, "配置已变更，请刷新页面。")
        if action == "save" and row["category"] == "video":
            await run_in_threadpool(providers.video_capabilities, row, studio.personal_http)
        with studio.cond:
            if model_settings(user) != original:
                raise Fail(409, "配置已变更，请刷新页面。")
            if action != "default" and any(j.owner == user.name and j.channel == row["id"]
                    and j.status in ("queued", "running") for j in studio.jobs.values()):
                raise Fail(409, "该模型有进行中的视频，请先切换默认模型，等任务结束后再编辑或删除。")
            changes = providers.change(settings, row, action)
            if managed:
                suppliers.persist(studio.personal, user, settings, changes)
            else:
                studio.personal.update(user, **changes)
        return {"ok": True}

    def generate_content(user, body, plan=None, meter_key=None):
        category, prompt = body.get("category"), body.get("prompt")
        if category not in ("text", "image") or not isinstance(prompt, str) or not 0 < len(prompt.strip()) <= PROMPT_MAX:
            raise Fail(400, "请选择文字或图片，并填写有效的提示词。")
        with studio.cond:
            row = studio.content_model(user, body.get("id"))
            if not row or row["category"] != category or row["revision"] != body.get("revision"):
                raise Fail(409, "模型已变更，请重新选择。")
        sources = body.get("sources", [])
        if (not isinstance(sources, list) or not all(isinstance(i, str) for i in sources)
                or (sources and category != "image") or len(set(sources)) != len(sources)
                or len(sources) > providers.IMAGE_LIMITS.get(row["protocol"], 0)):
            raise Fail(400, "请检查参考图数量和接口的编辑能力。")
        attempt = (plan or {}).get("attempt")
        if category == "text":
            return studio.invoke(user, row, "polish", lambda m: {"text": providers.generate(
                m, studio.personal_http, prompt.strip())}, attempt, meter_key)
        paths = [boards.asset_path(boards.asset(i, user)["id"]) for i in sources]
        if any(not p.is_file() for p in paths):
            raise Fail(410, "参考图已失效，请重新选择。")
        if sum(p.stat().st_size for p in paths) > IMAGE_MAX_BYTES * 2:
            raise Fail(413, "参考图合计不能超过 30 MB。")

        def render(model):
            data = providers.generate(model, studio.personal_http, prompt.strip(), paths)
            with studio.decoding:
                image = read_image(data, original=True)
                info = {"operation": "edit" if paths else "generate", "prompt": prompt.strip(),
                        "sources": sources, "model": row["model"], "favorite": False}
                if plan:
                    info["board_input"] = {**plan, "model": row["id"], "model_revision": row["revision"]}
                try:
                    saved = boards.store_asset(user, image, creation=info, png=True)
                except OSError:
                    raise Fail(500, "服务商已返回图片，但未能保存。请核对存储空间及服务商记录，避免重复扣费。") from None
            return {"asset": saved}

        with boards.reserve_asset(user):
            return studio.invoke(user, row, "edit" if paths else "generate", render, attempt, meter_key)

    @app.post("/api/create/content")
    async def content(request: Request, user=Depends(writer)):
        body = await read_body(request, 32768)
        return await run_in_threadpool(generate_content, user, body, None, usage.request_key(request))

    def run_assistant(user, fields, image, meter_key):
        task = fields.get("task")
        prompt = fields.get("prompt", "").strip()
        style = fields.get("style", "").strip()
        asset, job = fields.get("asset"), fields.get("job")
        if task not in providers.TASKS or len(prompt) > PROMPT_MAX or len(style) > 120:
            raise Fail(400, "请检查助手操作、文字和风格长度。")
        count = int(image is not None) + bool(asset) + bool(job)
        if count != int(task in providers.VISUAL):
            raise Fail(400, "仅看图操作可以使用一张图片。")

        def selected():
            with studio.cond:
                row = studio.content_model(user, fields.get("id"))
                if not row or row["category"] != "text" or row["revision"] != fields.get("revision"):
                    raise Fail(409, "文字模型已变更，请重新选择。")
                if count and "vision" not in row.get("tools", "").split(","):
                    raise Fail(400, "此模型未开启图片理解。")
                return row

        row = selected()
        jpeg = None
        if count:
            with studio.decoding:
                if asset:
                    path = boards.asset_path(boards.asset(asset, user)["id"])
                elif job:
                    source = find(job, user)
                    if source.owner != user.name:
                        raise Fail(404, "没有找到该首帧。")
                    path = studio.image_path(source)
                else:
                    path = None
                if path:
                    try:
                        with Image.open(path) as original:
                            original.thumbnail((1536, 1536))
                            frame = h3core.fit_image(original, original.size)
                    except OSError:
                        raise Fail(410, "原图不可用，请重新选择。") from None
                else:
                    frame = read_image(image)
                    frame.thumbnail((1536, 1536))
                buf = io.BytesIO()
                frame.save(buf, "JPEG", quality=88)
                jpeg = buf.getvalue()
            row = selected()
        return studio.invoke(user, row, task, lambda m: {"text": providers.assist(
            m, studio.personal_http, task, prompt, style, jpeg)}, key=meter_key)

    @app.post("/api/create/assist")
    async def assistant(request: Request, user=Depends(writer)):
        fields, image = await read_form(request, {"task", "prompt", "style", "asset", "job", "id", "revision"})
        return await run_in_threadpool(run_assistant, user, fields, image, usage.request_key(request))

    @app.get("/api/my-config")
    def personal_config(user=Depends(current)):
        with studio.cond:
            studio.require_personal(user)
            return personal.editor(studio.personal.read(user).get("channel"))

    @app.post("/api/my-config/default")
    async def personal_default(request: Request, user=Depends(writer)):
        channel = (await read_body(request)).get("channel")
        with studio.cond:
            user = studio.latest_user(user)
            if not isinstance(channel, str) or not (studio._channel(user, channel) if channel else user.gpu and studio.prefs.use_gpu):
                raise Fail(400, "请选择已开放的出片方式。")
            studio.personal.update(user, default=channel)
        return {"default_channel": channel}

    @app.post("/api/my-config/models")
    async def personal_models(request: Request, user=Depends(writer)):
        body = await read_body(request)
        studio.require_personal(user)
        url = personal.clean_url(body.get("base_url"))
        return {"models": await run_in_threadpool(personal.choices, url, studio.personal_http)}

    async def verify_personal(request, user, save):
        body = await read_body(request, 8192)
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            if save:
                ensure_idle(user)
            old = studio.personal.read(user).get("channel")
            row = personal.candidate(body, old)
        result = await run_in_threadpool(personal.verify, row, studio.personal_http)
        if not save:
            return result
        if not result["ok"]:
            raise Fail(400, result["detail"])
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            ensure_idle(user)
            if studio.personal.read(user).get("channel") != old:
                raise Fail(409, "配置已在其他页面更新，请刷新。")
            row["checked"] = result
            studio.personal.update(user, channel=row, default="personal")
        return personal.editor(row)

    @app.post("/api/my-config/test")
    async def personal_test(request: Request, user=Depends(writer)):
        return await verify_personal(request, user, False)

    @app.post("/api/my-config")
    async def personal_save(request: Request, user=Depends(writer)):
        return await verify_personal(request, user, True)

    @app.post("/api/my-config/delete")
    def personal_delete(user=Depends(writer)):
        with studio.cond:
            user = studio.latest_user(user)
            studio.require_personal(user)
            ensure_idle(user)
            default = studio.personal.read(user).get("default")
            studio.personal.update(user, channel=None, default=None if default == "personal" else default)
        return {"ok": True}

    @app.post("/api/jobs")
    async def submit(request: Request, user=Depends(writer)):
        await run_in_threadpool(studio.check_limits, user)    # 没位置就不必收图；显卡没开仍可能走接口
        text, data, refs = await read_form(request, {"prompt", "tier", "seconds", "from_job", "from_asset", "channel", "resolution", "revision"}, h3core.REFS_MAX)
        source = None
        if text.get("from_job"):
            source = studio.image_path(find(text["from_job"], user))
        elif text.get("from_asset"):
            source = boards.asset_path(boards.asset(text["from_asset"], user)["id"])
        seconds = text.get("seconds", str(SECONDS))
        job = await run_in_threadpool(studio.submit, user, text.get("prompt", ""), text.get("tier", "standard"),
                                      data, source, int(seconds) if re.fullmatch(r"[0-9]{1,3}", seconds) else 0, refs,
                                      text.get("channel", ""), text.get("resolution", ""), text.get("revision", ""),
                                      meter_key=usage.request_key(request))
        return JSONResponse({"id": job.id}, 202)

    if not studio.api_only:
        def boss(user=Depends(writer)):
            if not user.admin:
                raise Fail(403, "只有管理员能开关显卡。")
            if not studio.session:
                raise Fail(409, "现在是有任务就自动开机，不用手动开。")
            return user

        @app.post("/api/gpu/start")
        async def gpu_start(request: Request, user=Depends(boss)):
            hours = (await read_body(request)).get("hours")
            studio.session.start(hours)
            return {"ok": True}

        @app.post("/api/gpu/cancel")
        def gpu_cancel(user=Depends(boss)):
            studio.session.cancel()
            return {"ok": True}

        @app.post("/api/gpu/close")
        def gpu_close(user=Depends(boss)):
            studio.session.close()
            return {"ok": True}

    @app.get("/api/admin/channels")
    def channel_list(user=Depends(staff)):
        return {"channels": studio.channels.admin()}

    @app.post("/api/admin/channels")
    async def channel_add(request: Request, user=Depends(host)):
        row = studio.channels.add(await read_body(request, 8192))
        log.info("添加视频接口 %s", row["name"])
        return row

    @app.post("/api/admin/models")
    async def channel_models(request: Request, user=Depends(host)):
        """填地址时先看看是哪种接口、有哪些模型。"""
        url = channels.clean_url((await read_body(request)).get("base_url"))
        kind = channels.kind_of({"base_url": url})
        found = await run_in_threadpool(channels.choices, url, studio.http)
        return {"kind": "gateway" if found else kind, "models": found}

    @app.post("/api/admin/channels/{channel_id}")
    async def channel_edit(channel_id: str, request: Request, user=Depends(host)):
        return studio.channels.update(channel_id, await read_body(request, 8192))

    @app.post("/api/admin/channels/{channel_id}/delete")
    def channel_delete(channel_id: str, user=Depends(host)):
        studio.channels.delete(channel_id)
        log.info("删除视频接口 %s", channel_id)
        return {"ok": True}

    @app.post("/api/admin/channels/{channel_id}/test")
    async def channel_test(channel_id: str, user=Depends(host)):
        row = studio.channels.get(channel_id)
        if not row:
            raise Fail(404, "没有这个接口。")
        result = await run_in_threadpool(channels.probe, row, studio.http)
        studio.channels.note_check(row, result)
        return result

    @app.post("/api/admin/settings")
    async def site_settings(request: Request, user=Depends(host)):
        body = await read_body(request)
        with studio.cond:
            if studio.api_only and "use_gpu" in body:
                raise Fail(400, "本服务仅支持接口调用。")
            was_gpu = studio.prefs.use_gpu
            updated = studio.prefs.update(body)
        if was_gpu and not updated["use_gpu"]:
            studio.retire_gpu()
        return updated

    @app.post("/api/jobs/{job_id}/cancel")
    def cancel(job_id: str, user=Depends(writer)):
        studio.cancel(find(job_id, user))
        return {"ok": True}

    @app.post("/api/jobs/{job_id}/delete")
    def delete(job_id: str, user=Depends(writer)):
        job = find(job_id, user)
        if boards.exporting(job.id):
            raise Fail(409, "这条正在拼进故事里，等导出完再删。")
        studio.delete(job, user)
        boards.forget(job.id)
        return {"ok": True}

    def send_file(path, **kw):
        if not path.is_file():
            raise Fail(410, "文件已经不在了。")
        return FileResponse(path, headers={"Cache-Control": "private, max-age=3600"}, **kw)

    @app.get("/api/jobs/{job_id}/image")
    def image(job_id: str, user=Depends(current)):
        return send_file(studio.image_path(find(job_id, user)), media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/ref/{n}")
    def ref(job_id: str, n: int, user=Depends(current)):
        paths = studio.ref_paths(find(job_id, user))
        if not 1 <= n <= len(paths):
            raise Fail(404, "没有这张参考图。")
        return send_file(paths[n - 1], media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/frame")
    def frame(job_id: str, user=Depends(current)):
        return send_file(studio.frame_path(find(job_id, user)), media_type="image/jpeg")

    @app.get("/api/jobs/{job_id}/video")
    def video(job_id: str, download: str = "", user=Depends(current)):
        job = find(job_id, user)
        if job.status != "done":
            raise Fail(409, "这条还没有生成完。")
        return send_file(studio.video_path(job), media_type="video/mp4", filename=job.filename,
                         content_disposition_type="attachment" if download == "1" else "inline")

    # --- 画布 ---

    def edit_picture(user, aid, body, mask, meter_key):
        source = boards.asset(aid, user)
        path = boards.asset_path(aid)
        edit = picture_editor.validate(source, body, mask)
        remote = edit.operation in picture_editor.REMOTE

        def resolved_model():
            with studio.cond:
                row = studio.content_model(user, body.get("id"))
                if not row or row["category"] != "image" or row["revision"] != body.get("revision"):
                    raise Fail(409, "图片模型已变更，请重新选择。")
                if edit.operation not in row.get("tools", "").split(","):
                    raise Fail(400, "所选模型尚未配置这项能力。")
                return row

        def save_version(row):
            if remote:
                with studio.decoding:
                    payload = picture_editor.prepare(path, edit, mask)
                # 解码期间权限或密钥可能已变，在发送原图前再次校验。
                data = providers.edit_image(row, studio.personal_http, *payload)
                with studio.decoding:
                    image = picture_editor.finish(path, edit, mask, read_image(data, original=True))
                model = row["model"]
            else:
                with studio.decoding:
                    image = picture_editor.local(path, edit, mask)
                model = "本地处理"
            info = {"operation": edit.operation, "prompt": edit.prompt, "model": model,
                    "sources": [aid], "favorite": False}
            try:
                with studio.decoding:
                    return {"asset": boards.store_asset(user, image, creation=info, png=True)}
            except OSError:
                raise Fail(500, "新版本保存失败，原图已保留。请检查存储空间，使用接口时请先核对扣费。") from None

        with boards.reserve_asset(user):
            if remote:
                return studio.invoke(user, resolved_model(), edit.operation, save_version, key=meter_key)
            return save_version(None)

    @app.post("/api/pictures/{aid}/edit")
    async def picture_edit(aid: str, request: Request, user=Depends(writer)):
        body, mask = await read_form(request, {"operation", "id", "revision", "prompt", "factor", "bounds"})
        return await run_in_threadpool(edit_picture, user, aid, body, mask, usage.request_key(request))

    @app.get("/api/library")
    def materials(kind: str = "", page: int = 1, q: str = "", folder: str = "", project: str = "",
                  favorite: bool = False, user=Depends(current)):
        return library.list_items(user, kind, page, q, folder, project, favorite)

    @app.post("/api/library/save")
    async def save_material(request: Request, user=Depends(writer)):
        return await run_in_threadpool(library.save, user, await read_body(request, 32768))

    @app.post("/api/library/board")
    async def place_material(request: Request, user=Depends(writer)):
        return await run_in_threadpool(library.place, user, await read_body(request))

    @app.get("/api/pictures")
    def pictures(page: int = 1, favorites: bool = False, user=Depends(current)):
        return boards.pictures(user, page, favorites)

    @app.get("/api/pictures/{aid}")
    def picture(aid: str, user=Depends(current)):
        return boards.asset_view(boards.asset(aid, user))

    @app.post("/api/pictures/{aid}/favorite")
    async def favorite_picture(aid: str, request: Request, user=Depends(writer)):
        body = await read_body(request)
        return await run_in_threadpool(boards.favorite, user, aid, body.get("favorite"))

    @app.post("/api/pictures/{aid}/board")
    async def picture_board(aid: str, request: Request, user=Depends(writer)):
        body = await read_body(request)
        board_id = await run_in_threadpool(boards.place_picture, user, aid, body.get("board", ""), body.get("name"))
        return {"id": board_id}

    @app.post("/api/assets")
    async def add_asset(request: Request, original: bool = False, user=Depends(writer)):
        boards.check_assets(user)
        _, data = await read_form(request, set())

        def work():
            with studio.decoding:
                if original:
                    with boards.reserve_asset(user):
                        return boards.store_asset(user, read_image(data, original=True), png=True,
                                                  creation={"operation": "upload", "sources": [], "favorite": False})
                return boards.add_asset(user, read_image(data))

        return await run_in_threadpool(work)

    @app.post("/api/assets/from-job")
    async def asset_from_job(request: Request, user=Depends(writer)):
        body = await read_body(request)
        job = find(str(body.get("job")), user)

        def work():
            with studio.decoding:
                return boards.asset_from_job(user, job, body.get("at"))

        return await run_in_threadpool(work)

    @app.get("/api/assets/{asset_id}")
    def asset(asset_id: str, full: str = "", user=Depends(current)):
        row = boards.asset(asset_id, user)
        path = boards.asset_path(row["id"], full != "1")
        return send_file(path, media_type="image/png" if path.suffix == ".png" else "image/jpeg")

    @app.get("/api/boards")
    def list_boards(user=Depends(current)):
        return {"boards": boards.listing(user)}

    @app.post("/api/boards")
    async def create_board(request: Request, user=Depends(writer)):
        return {"id": boards.create(user, (await read_body(request)).get("name"))}

    @app.get("/api/boards/{board_id}")
    def read_board(board_id: str, user=Depends(current)):
        return boards.full(board_id, user)

    @app.post("/api/boards/{board_id}/plan")
    async def board_plan(board_id: str, request: Request, user=Depends(writer)):
        return boards.plan(board_id, user, await read_body(request, 32768))

    @app.post("/api/boards/{board_id}/render")
    async def board_render(board_id: str, request: Request, user=Depends(writer)):
        body = await read_body(request, 32768)
        if body.get("operation") != "image":
            raise Fail(400, "请选择生图操作。")
        plan = boards.plan(board_id, user, body)
        if plan["model"] and plan["model"] != body.get("id"):
            raise Fail(409, "模型选择已变化，请重新确认。")
        params = {"category": "image", "prompt": plan["prompt"], "sources": plan["sources"],
                  "id": body.get("id"), "revision": body.get("revision")}
        return await run_in_threadpool(generate_content, user, params, plan, usage.request_key(request))

    def run_shot_video(board_id, user, body, meter_key):
        if not body.get("shot") or body.get("operation") != "video":
            raise Fail(400, "请选择要生成视频的分镜。")
        plan = boards.plan(board_id, user, body)
        channel = body.get("id")
        if not isinstance(channel, str) or not channel or channel.strip() != channel or (plan["model"] and plan["model"] != channel):
            raise Fail(409, "所选视频接口已变化，请重新确认。")
        if providers.is_personal(channel) and not body.get("revision"):
            raise Fail(409, "请重新选择个人视频接口。")
        if len(plan["sources"]) > h3core.REFS_MAX:
            raise Fail(400, f"视频最多支持 {h3core.REFS_MAX} 张参考图。")
        return submit_video(user, body, plan, meter_key=meter_key)

    def submit_video(user, body, plan, attempt=None, stamp=None, meter_key=None):
        channel = body["id"]
        first = boards.asset_path(boards.asset(plan["first"], user)["id"])
        refs = []
        with studio.decoding:
            for aid in plan["sources"]:
                try:
                    with Image.open(boards.asset_path(boards.asset(aid, user)["id"])) as source:
                        source.thumbnail((REF_MAX_SIDE, REF_MAX_SIDE))
                        buf = io.BytesIO()
                        h3core.fit_image(source, source.size).save(buf, "JPEG", quality=92)
                        refs.append(buf.getvalue())
                except OSError:
                    raise Fail(410, "参考图已不可用，请重新选择。") from None
        if not attempt and boards.plan(plan["board"], user, body) != plan:
            raise Fail(409, "分镜已变更，请重新预览。")
        job = studio.submit(user, plan["prompt"], "standard", source=first, seconds=plan["seconds"],
                            refs=refs, channel=channel, revision=body.get("revision", ""), attempt=attempt, stamp=stamp, meter_key=meter_key)
        return {"id": job.id}

    batches = Batches(boards, generate_content, submit_video)
    app.state.batches = batches
    studio.usage.recover(studio.jobs, batches.rows)

    @app.get("/api/admin/shared-models")
    def shared_models(user=Depends(staff)):
        with studio.cond:
            return studio.shared_models.admin()

    @app.post("/api/admin/shared-models/{action}")
    async def shared_change(action: str, request: Request, user=Depends(host)):
        body = await read_body(request, 8192)
        with studio.cond:
            if action != "catalog":
                return studio.shared_models.change(body, action)
            row = studio.shared_models.prepare(body, True)
        return {"models": list(await run_in_threadpool(providers.catalog, row, studio.personal_http))}

    @app.get("/api/usage")
    def usage_report(request: Request, everyone: bool = False, page: int = 1, user=Depends(current)):
        if everyone and not user.admin:
            raise Fail(403, "仅管理员可查看全站记录。")
        report = studio.usage.report(user, everyone, request.query_params, page)
        report["limits"] = {k: getattr(user, k) for k in (*CAPS, "count_personal", "daily")}
        return report

    @app.post("/api/usage/{ident}/reconcile")
    async def reconcile(ident: str, request: Request, user=Depends(writer)):
        body = await read_body(request)
        batch = await run_in_threadpool(studio.usage.reconcile, user, ident, body)
        if batch and body["result"] == "failed":
            batches.mark_rejected(batch, ident)
        return {"ok": True}

    @app.post("/api/boards/{board_id}/script")
    async def draft_script(board_id: str, request: Request, user=Depends(writer)):
        body = await read_body(request, 1048576)
        boards.board(board_id, user)
        if body.get("stage") == "apply":
            return await run_in_threadpool(screenplay.apply, boards, user, board_id, body)
        with studio.cond:
            ident = body.get("id")
            row = studio.content_model(user, ident)
            if not row or row["category"] != "text" or row["revision"] != body.get("revision"):
                raise Fail(409, "请重新选择文字模型。")
        return await run_in_threadpool(studio.invoke, user, row, "script-" + str(body.get("stage")),
                                       lambda m: screenplay.suggest(body, m, studio.personal_http),
                                       key=usage.request_key(request))

    @app.get("/api/boards/{board_id}/batches")
    def batch_history(board_id: str, user=Depends(current)):
        return {"batches": batches.history(board_id, user)}

    @app.post("/api/boards/{board_id}/batches/{action}")
    async def batch_action(board_id: str, action: str, request: Request, user=Depends(writer)):
        body = await read_body(request, 8192)
        key, rev = body.get("id"), body.get("rev")
        if action == "preview":
            return await run_in_threadpool(batches.preview, board_id, user, body)
        if not isinstance(key, str):
            raise Fail(400, "请指定计划。")
        if action == "confirm":
            return await run_in_threadpool(batches.confirm, board_id, user, key)
        if action == "collect":
            return await run_in_threadpool(batches.collect, board_id, user, key, rev)
        return await run_in_threadpool(batches.control, board_id, user, key, action, rev)

    @app.post("/api/boards/{board_id}/shot-video")
    async def shot_video(board_id: str, request: Request, user=Depends(writer)):
        return await run_in_threadpool(run_shot_video, board_id, user, await read_body(request), usage.request_key(request))

    @app.post("/api/boards/{board_id}")
    async def save_board(board_id: str, request: Request, user=Depends(writer)):
        body = await read_body(request, 6 * 1024 * 1024 if request.query_params.get("format") == "2" else 131072)
        return {"rev": await run_in_threadpool(boards.save, board_id, user, body)}

    @app.post("/api/boards/{board_id}/delete")
    def delete_board(board_id: str, user=Depends(writer)):
        with boards.lock:
            linked = batches.owned(board_id, user)
            boards.delete(board_id, user)
            for batch in linked:
                batches.sync(batch)
        return {"ok": True}

    @app.post("/api/boards/{board_id}/film")
    def export_film(board_id: str, timeline: str = "story", rev: int = None, reviewed: bool = False, user=Depends(writer)):
        return {"id": boards.export(board_id, user, timeline, rev, reviewed)}

    @app.get("/api/films/{film_id}/video")
    def film_video(film_id: str, download: str = "", user=Depends(current)):
        film = boards.film(film_id, user)
        if film["status"] != "done":
            raise Fail(409, "这条还没有导出完。")
        return send_file(boards.film_path(film_id), media_type="video/mp4", filename=film["name"],
                         content_disposition_type="attachment" if download == "1" else "inline")

    app.mount("/static", StaticFiles(directory=WEB / "static"))
    return app


def setup_log(data):
    data.mkdir(parents=True, exist_ok=True)
    form = logging.Formatter("%(asctime)s %(levelname)s %(message)s")
    handlers = [logging.StreamHandler(),
                logging.handlers.RotatingFileHandler(data / "gateway.log", maxBytes=5_000_000, backupCount=2,
                                                     encoding="utf-8")]
    for h in handlers:
        h.setFormatter(form)
    logging.basicConfig(level=logging.INFO, handlers=handlers)


def serve(settings, on_idle=None):
    """以接口模式运行网站。"""
    import uvicorn

    setup_log(settings.data)
    uvicorn.run(create_app(settings, on_idle=on_idle), host=settings.host, port=settings.port, log_config=None,
                access_log=False, proxy_headers=False, server_header=False, timeout_graceful_shutdown=3)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    serve(Settings.from_env())
