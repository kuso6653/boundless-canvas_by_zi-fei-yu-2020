"""colab_backend 的本机测试：不连 Google，不需要显卡。

假的 Colab 接口会在本机真正执行后端发出去的代码，colab_remote.py 也真的作为独立进程运行；
只有安装/下载和 ComfyUI 本身是假的。
    python -m pytest tests/test_colab_backend.py -q
"""
import asyncio
import contextlib
import io
import json
import re
import shutil
import sys
import threading
import time
from pathlib import Path

import pytest
from aiohttp import web
from PIL import Image

SRC = Path(__file__).resolve().parent.parent / "src"
sys.path.insert(0, str(SRC))
import colab_backend as cb

VIDEO = b"fake-mp4" * 5000

# 加在远端脚本末尾之前：跳过真实安装；Windows 上别人正读着文件时替换会失败，重试即可
REMOTE_STUB = '''
def boot(status):
    status.set(phase="download")
    if (ROOT / "boot-fails").exists():
        raise RuntimeError("模拟安装失败")
_replace = os.replace
def _patient(a, b):
    for _ in range(100):
        try:
            return _replace(a, b)
        except PermissionError:
            time.sleep(0.02)
    return _replace(a, b)
os.replace = _patient

if __name__ == "__main__":
'''


@pytest.fixture(scope="module")
def comfy():
    """假 ComfyUI。提示词 fail 会报错，slow 会每步慢一点。"""
    box = {"dir": None, "prompts": [], "port": None, "playing": {}, "halts": 0}
    loop, ready = asyncio.new_event_loop(), threading.Event()

    async def start():
        socks, hist = [], {}

        async def ws(req):
            s = web.WebSocketResponse()
            await s.prepare(req)
            socks.append(s)
            async for _ in s:
                pass
            return s

        async def prompt(req):
            wf = (await req.json())["prompt"]
            pid = f"p{len(box['prompts'])}"
            box["prompts"].append(wf)
            task = box["playing"][pid] = asyncio.ensure_future(play(pid, wf, socks[-1]))
            task.add_done_callback(lambda t: (box["playing"].pop(pid, None), t.cancelled() or t.exception()))
            return web.json_response({"prompt_id": pid})

        async def play(pid, wf, s):
            async def send(kind, **data):
                await s.send_str(json.dumps({"type": kind, "data": {**data, "prompt_id": pid}}))

            text, n = wf["refs" if "refs" in wf else "cond"]["inputs"]["prompt"], wf["sigmas"]["inputs"]["steps"]
            await asyncio.sleep(0.1)
            await send("executing", node="sample")
            if text == "fail":
                return await send("execution_error", node_type="KSampler", exception_message="OOM")
            for i in range(1, n + 1):
                await send("progress", value=i, max=n, node="sample")
                await asyncio.sleep(0.25 if text == "slow" else 0.03)
            name = wf["save"]["inputs"]["filename_prefix"].split("/")[1] + "_00001_.mp4"
            out = box["dir"] / "output" / "h3"
            out.mkdir(parents=True, exist_ok=True)
            (out / name).write_bytes(VIDEO)
            hist[pid] = {"status": {"status_str": "success"},
                         "outputs": {"save": {"images": [{"filename": name, "subfolder": "h3"}]}}}
            await send("execution_success")

        async def history(req):
            pid = req.match_info["pid"]
            return web.json_response({pid: hist[pid]} if pid in hist else {})

        async def ok(req):
            return web.json_response({})

        async def queue(req):
            return web.json_response({"queue_running": list(box["playing"]), "queue_pending": []})

        async def interrupt(req):
            box["halts"] += 1
            for task in list(box["playing"].values()):
                task.cancel()
            return web.Response()       # 真的 ComfyUI 也是空内容

        app = web.Application()
        app.add_routes([web.get("/ws", ws), web.post("/prompt", prompt), web.get("/history/{pid}", history),
                        web.get("/system_stats", ok), web.post("/interrupt", interrupt),
                        web.get("/queue", queue), web.post("/queue", ok)])
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        box["port"] = site._server.sockets[0].getsockname()[1]
        ready.set()

    loop.create_task(start())
    threading.Thread(target=loop.run_forever, daemon=True).start()
    assert ready.wait(10)
    return box


class FakeLink:
    def __init__(self, api, kernel_id):
        self.api, self.kernel_id = api, kernel_id or "k1"
        self.space = api.kernels.setdefault(self.kernel_id, {})

    def _maybe_break(self):
        if self.api.break_next > 0:
            self.api.break_next -= 1
            raise ConnectionError("连接断了")

    def run(self, code, timeout=60):
        self._maybe_break()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            try:
                exec(code, self.space)
            except Exception as e:
                raise cb.KernelError(f"{type(e).__name__}：{e}") from e
        if self.api.break_after > 0 and "Popen" in code:     # 已经执行，但回复丢了
            self.api.break_after -= 1
            raise ConnectionError("回复丢了")
        return out.getvalue()

    def upload(self, local, remote):
        self._maybe_break()
        if remote.endswith("colab_remote.py"):
            text = Path(local).read_text(encoding="utf-8")
            Path(remote).write_text(text.replace('\nif __name__ == "__main__":\n', REMOTE_STUB), encoding="utf-8")
        else:
            shutil.copyfile(local, remote)

    def download(self, remote, local):
        self._maybe_break()
        data = Path(remote).read_bytes()
        if self.api.corrupt > 0:
            self.api.corrupt -= 1
            data = data[:-10]
        Path(local).write_bytes(data)

    def close(self):
        pass


class FakeApi:
    def __init__(self):
        self.live, self.made, self.kernels = {}, {}, {}
        self.break_next = self.break_after = self.corrupt = self.no_gpu = self.stubborn = 0
        self.lost_reply = self.denied = False
        self.gpus, self.assigns, self.killed = [], 0, []
        self.books = {}         # 机器 -> 开它的工作簿；值为 None 表示问不到

    def web_open(self, end, gpu, book):
        """相当于用户在 Colab 网页里点了「连接」。"""
        self.live[end] = {"endpoint": end, "gpu": gpu, "url": "u", "token": "t"}
        self.books[end] = book

    def opened_by(self, machine, notebook):
        book = self.books.get(machine["endpoint"], "")
        if book is None:
            raise ConnectionError("问不到")
        return book == notebook

    def _gate(self):
        if self.denied:
            raise cb.AuthFailed("拒绝")

    def units(self):
        self._gate()
        return {"balance": 1000, "rate": 13.1 * len(self.live), "count": len(self.live)}

    def machines(self):
        self._gate()
        return dict(self.live)

    def assign(self, nbh, gpu, high_mem):
        self._gate()
        self.assigns += 1
        self.asked = getattr(self, "asked", []) + [(gpu, high_mem)]
        if self.no_gpu > 0:
            self.no_gpu -= 1
            raise cb.NoGpu("没有")
        end = f"m{self.assigns}"
        kind = self.gpus.pop(0) if self.gpus else gpu
        self.live[end] = {"endpoint": end, "gpu": kind, "url": "u", "token": "t"}
        self.made[nbh] = end
        if self.lost_reply:
            self.lost_reply = False
            raise ConnectionError("回复丢了")
        return end

    def find(self, nbh):
        return self.made.get(nbh)

    def unassign(self, endpoint):
        self._gate()
        if self.stubborn > 0:
            self.stubborn -= 1
            raise ConnectionError("没关成")
        self.live.pop(endpoint, None)
        self.killed.append(endpoint)
        self.kernels.clear()

    def connect(self, machine, kernel_id=None):
        return FakeLink(self, kernel_id)


class Rig:
    def __init__(self, tmp, comfy, monkeypatch, **env):
        self.tmp, self.comfy = tmp, comfy
        self.remote = tmp / "remote"
        self.comfy_dir = tmp / "ComfyUI"
        (self.comfy_dir / "input").mkdir(parents=True)
        self.remote.mkdir()
        comfy["dir"] = self.comfy_dir
        comfy["prompts"].clear()
        monkeypatch.setattr(cb, "REMOTE", self.remote.as_posix())
        monkeypatch.setenv("H3_REMOTE_ROOT", str(self.remote))
        monkeypatch.setenv("H3_REMOTE_COMFY", str(self.comfy_dir))
        monkeypatch.setenv("H3_REMOTE_HOST", f"127.0.0.1:{comfy['port']}")
        Image.new("RGB", (1200, 800), "teal").save(tmp / "in.png")
        self.api, self.env, self.phases, self.steps = FakeApi(), env, [], []
        self.now = 0.0
        self.backend = self.make()

    def clock(self):
        return time.monotonic() + self.now

    def pause(self, seconds):
        if seconds >= 5:            # 等显卡的长等待直接拨快时钟
            self.now += seconds
        else:
            time.sleep(min(seconds, 0.05))

    def make(self):
        return cb.ColabBackend(self.tmp / "data", api=self.api, env=self.env, clock=self.clock, sleep=self.pause)

    def spec(self, job="job1", prompt="猫转头", turbo=False, refs=()):
        return {"id": job, "image": str(self.tmp / "in.png"), "prompt": prompt, "width": 864, "height": 480,
                "seed": 7, "turbo": turbo, "timeout": 60, "seconds": 10, "refs": list(refs)}

    def go(self, on_step=None, **kw):
        out = self.tmp / "out.mp4"
        self.backend.generate(self.spec(**kw), out, on_step or (lambda v, n, t: self.steps.append((v, n))),
                              self.phases.append)
        return out.read_bytes()

    @property
    def state(self):
        return self.backend._load_state()


@pytest.fixture
def rig(tmp_path, comfy, monkeypatch):
    made = []

    def build(**env):
        made.append(Rig(tmp_path, comfy, monkeypatch, **env))
        return made[-1]

    yield build
    for r in made:
        r.api.denied, r.api.stubborn = False, 0
        r.backend.close()


def test_reference_images_go_along_and_are_cleaned(rig):
    r = rig()
    refs = [r.tmp / "r-a.jpg", r.tmp / "r-b.jpg"]
    for path, colour in zip(refs, ("red", "blue")):
        Image.new("RGB", (300, 400), colour).save(path)
    assert r.go(refs=refs) == VIDEO
    text = json.dumps(r.comfy["prompts"][0])
    assert re.search(r"h3_job1-\d+\.r1\.jpg", text) and re.search(r"h3_job1-\d+\.r2\.jpg", text) and "ref2v" in text
    assert r.go(job="job2") == VIDEO and "ref2v" not in json.dumps(r.comfy["prompts"][1])
    assert not list((r.remote / "jobs").iterdir()) and not list((r.comfy_dir / "input").iterdir())

def test_first_job_boots_then_second_reuses(rig):
    r = rig()
    assert r.backend.cold_s == 300 and r.backend.alive()
    assert r.go() == VIDEO
    assert r.phases == ["waiting_gpu", "booting", "loading", "fetching"]
    assert r.steps[-1] == (20, 20) and r.backend.cold_s == 45
    r.phases.clear()
    assert r.go(job="job2", turbo=True) == VIDEO
    assert r.phases == ["loading", "fetching"] and r.api.assigns == 1
    assert [wf["sigmas"]["inputs"]["steps"] for wf in r.comfy["prompts"]] == [20, 8]
    assert not list((r.remote / "jobs").iterdir())          # 用户的图片和成片不留在 Colab
    assert not list((r.comfy_dir / "input").iterdir())
    assert not (r.tmp / "out.upload").exists()


def test_release_stops_gpu_and_next_job_boots_again(rig):
    r = rig()
    r.go()
    assert r.backend.release() is True
    assert not r.api.live and r.state is None and r.backend.alive()
    shutil.rmtree(r.remote / "status")                      # 新机器是空的
    assert r.go(job="job2") == VIDEO and r.api.assigns == 2


def test_release_refused_while_generating(rig):
    r = rig()
    got = []
    r.go(prompt="slow", turbo=True, on_step=lambda v, n, t: got.append(r.backend.release()))
    assert got and not any(got) and r.api.live


def test_connection_drops_do_not_restart_the_job(rig):
    r = rig()

    def on_step(v, n, t):
        if v in (2, 5):
            r.api.break_next = 2

    assert r.go(prompt="slow", turbo=True, on_step=on_step) == VIDEO
    assert len(r.comfy["prompts"]) == 1 and r.api.assigns == 1


def test_lost_reply_after_launch_does_not_run_twice(rig):
    r = rig()
    r.go()
    r.api.break_after = 1
    assert r.go(job="job2") == VIDEO
    assert len(r.comfy["prompts"]) == 2


def test_kernel_replaced_midway(rig):
    r = rig()

    def on_step(v, n, t):
        if v == 3:
            r.api.kernels.clear()       # 内核重启，变量全没了
            r.api.break_next = 1

    if sys.platform == "win32":
        pytest.skip("要靠 /proc 判断进程还在不在，只能在 Linux 上测")
    assert r.go(prompt="slow", turbo=True, on_step=on_step) == VIDEO
    assert len(r.comfy["prompts"]) == 1


def test_machine_reclaimed_midway_gets_a_new_one(rig):
    r = rig()
    hit = []

    def on_step(v, n, t):
        if v == 2 and not hit:
            hit.append(1)
            r.api.live.clear()
            r.api.break_next = 1

    assert r.go(prompt="slow", turbo=True, on_step=on_step) == VIDEO
    assert r.api.assigns == 2 and len(r.api.live) == 1


def test_waits_for_gpu_then_succeeds(rig):
    r = rig()
    r.api.no_gpu = 3
    assert r.go() == VIDEO and r.api.assigns == 4


def test_gpu_wait_times_out_without_leftovers(rig):
    r = rig()
    r.api.no_gpu = 10 ** 6
    with pytest.raises(cb.BackendError) as e:
        r.go()
    assert "没有空闲的显卡" in e.value.user_message and not r.api.live and r.state is None


def test_prepare_then_jobs_skip_boot(rig):
    r = rig(H3_COLAB_GPU_WAIT_MINUTES="1")
    r.api.no_gpu = 20                   # 远超 1 分钟，抢卡时不受这个上限影响
    assert not r.backend.ready
    assert r.backend.prepare(r.phases.append) is True
    assert r.phases == ["waiting_gpu", "booting"] and r.backend.ready and r.api.assigns == 21
    assert r.backend.prepare() is True and r.api.assigns == 21
    r.phases.clear()
    assert r.go() == VIDEO and r.phases == ["loading", "fetching"]
    assert r.backend.release() is True and not r.backend.ready


def test_prepare_cancelled_while_waiting(rig):
    r = rig()
    r.api.no_gpu = 10 ** 6
    assert r.backend.prepare(stop=lambda: r.api.assigns >= 3) is False
    assert r.api.assigns == 3 and r.state is None and not r.backend.ready


def test_prepare_cancelled_while_booting_closes_gpu(rig):
    r = rig()
    assert r.backend.prepare(r.phases.append, lambda: "booting" in r.phases) is False
    assert not r.api.live and r.state is None and not r.backend.ready


@pytest.mark.parametrize("new_kernel", [False, True])
def test_cancel_one_keeps_the_gpu(rig, comfy, new_kernel):
    r = rig()
    assert r.backend.prepare() is True
    halts, seen = comfy["halts"], []

    def on_step(v, n, t):
        seen.append(v)
        if new_kernel and v == 2:       # 换过内核，新内核手里没有那个进程
            for space in r.api.kernels.values():
                space["_h3"]["procs"].clear()

    spec = {**r.spec(prompt="slow"), "stop": lambda: len(seen) >= 2}
    with pytest.raises(cb.Cancelled):
        r.backend.generate(spec, r.tmp / "out.mp4", on_step, r.phases.append)
    assert comfy["halts"] > halts and not comfy["playing"]
    assert r.backend.ready and len(r.api.live) == 1 and not r.api.killed      # 还没热过也不关显卡
    assert not list((r.remote / "jobs").iterdir()) and not list((r.comfy_dir / "input").iterdir())
    assert r.go(job="job2") == VIDEO and r.api.assigns == 1


def test_cancel_before_it_starts(rig, comfy):
    r = rig()
    r.backend.prepare()
    with pytest.raises(cb.Cancelled):
        r.backend.generate({**r.spec(), "stop": lambda: True}, r.tmp / "out.mp4", None, r.phases.append)
    assert not comfy["prompts"] and r.backend.ready
    assert r.go(job="job2") == VIDEO


def test_prepare_failure_is_explained_and_closed(rig):
    r = rig()
    (r.remote / "boot-fails").touch()
    with pytest.raises(cb.BackendError) as e:
        r.backend.prepare()
    assert "没准备好" in e.value.user_message and not r.api.live and r.state is None


def test_prepare_refused_when_budget_spent(rig):
    r = rig(H3_COLAB_DAILY_UNITS="5")
    r.backend.budget.add(5)
    with pytest.raises(cb.BackendError) as e:
        r.backend.prepare()
    assert "额度" in e.value.user_message and r.api.assigns == 0


def test_idle_machine_reclaimed_is_noticed(rig, monkeypatch):
    monkeypatch.setattr(cb.ColabBackend, "BEAT", 0.1)
    r = rig()
    assert r.backend.prepare() and r.backend.ready
    r.api.live.clear()                  # Colab 收回了机器
    r.api.break_next = 1
    for _ in range(100):
        if not r.backend.ready:
            break
        time.sleep(0.05)
    assert not r.backend.ready
    assert r.backend.prepare() and r.api.assigns == 2 and len(r.api.live) == 1


def test_prepare_takes_turns_between_gpus(rig, monkeypatch):
    r = rig(H3_COLAB_GPU="G4, A100")
    waits = []
    monkeypatch.setattr(r.backend, "_sleep", waits.append)
    r.api.no_gpu = 4
    assert r.backend.prepare() is True
    assert r.api.asked == [("G4", False), ("A100", True)] * 2 + [("G4", False)]     # 只有 A100 要高内存
    assert [m["gpu"] for m in r.api.live.values()] == ["G4"]
    assert waits.count(5) >= 12         # 每种都试过一遍才歇 30 秒


def test_standard_memory_a100_has_its_own_turn(rig, monkeypatch):
    r = rig(H3_COLAB_GPU="G4,A100,A100-STD,H100")
    monkeypatch.setattr(r.backend, "_sleep", lambda s: None)
    r.api.no_gpu = 6
    assert r.backend.prepare() is True
    assert r.api.asked == [("G4", False), ("A100", True), ("A100", False), ("H100", False),
                           ("G4", False), ("A100", True), ("A100", False)]
    assert [m["gpu"] for m in r.api.live.values()] == ["A100"]


def test_adopts_gpu_opened_on_the_web(rig):
    r = rig(H3_COLAB_NOTEBOOK="H3")
    r.api.web_open("web", "A100", "H3")
    assert r.backend.prepare(r.phases.append) is True
    assert r.api.assigns == 0 and r.phases == ["waiting_gpu", "booting"]
    assert r.state["endpoint"] == "web" and r.state["rate"] == 13.1     # 有记录，异常退出后也关得掉
    assert r.go() == VIDEO
    assert r.backend.release() is True and r.api.killed == ["web"] and r.state is None


def test_adopts_gpu_opened_while_grabbing(rig, monkeypatch):
    r = rig(H3_COLAB_NOTEBOOK="H3")
    r.api.no_gpu, real = 10 ** 6, r.api.assign

    def assign(*a):
        if r.api.assigns == 2:
            r.api.web_open("web", "A100", "H3")
        return real(*a)

    monkeypatch.setattr(r.api, "assign", assign)
    assert r.backend.prepare() is True
    assert r.api.assigns == 3 and list(r.api.live) == ["web"] and not r.api.killed


@pytest.mark.parametrize("gpu, book", [("A100", "render"), ("A100", None), ("L4", "H3")])
def test_other_web_gpus_are_never_touched(rig, gpu, book):
    r = rig(H3_COLAB_NOTEBOOK="H3")
    r.api.web_open("other", gpu, book)      # 别的工作簿、认不出的、跑不动的都不碰
    assert r.backend.prepare() is True
    assert r.state["endpoint"] == "m1"
    r.backend.release()
    assert list(r.api.live) == ["other"] and r.api.killed == ["m1"]


def test_own_gpu_is_found_next_to_someone_elses(rig):
    r = rig(H3_COLAB_NOTEBOOK="H3")
    r.api.web_open("other", "A100", "render")
    r.api.web_open("web", "A100", "H3")
    assert r.backend.prepare() is True
    assert r.state["endpoint"] == "web" and r.state["rate"] == cb.DEFAULT_RATE and r.api.assigns == 0


def test_adopting_is_off_without_a_notebook(rig):
    r = rig()
    r.api.web_open("web", "A100", "")
    assert r.backend.prepare() is True and r.state["endpoint"] == "m1"


def test_adopted_gpu_is_closed_after_a_crash(rig):
    r = rig(H3_COLAB_NOTEBOOK="H3")
    r.api.web_open("web", "A100", "H3")
    r.backend.prepare()
    again = r.make()
    assert again.alive() and not r.api.live


def test_grabbing_survives_a_network_outage(rig, monkeypatch):
    r = rig()
    r.api.no_gpu, down, real = 1, [12], r.api.find

    def find(nbh):
        if down[0]:
            down[0] -= 1
            raise ConnectionError("断网")
        assert r.api.assigns == 1           # 没确认之前不能再申请
        return real(nbh)

    monkeypatch.setattr(r.api, "find", find)
    assert r.backend.prepare() is True
    assert down == [0] and r.api.assigns == 2 and len(r.api.live) == 1


def test_grabbing_stops_when_a_real_gpu_cannot_be_closed(rig):
    r = rig()
    r.api.gpus, r.api.stubborn = ["T4"], 99
    with pytest.raises(RuntimeError):
        r.backend.prepare()
    assert r.api.assigns == 1 and r.backend._load_state()["endpoint"] == "m1"


def test_wrong_gpu_is_returned(rig):
    r = rig()
    r.api.gpus = ["T4"]
    assert r.go() == VIDEO
    assert r.api.killed == ["m1"] and list(r.api.live) == ["m2"]


def test_lost_reply_when_assigning_does_not_leak(rig):
    r = rig()
    r.api.lost_reply = True
    assert r.go() == VIDEO
    assert r.api.killed == ["m1"] and list(r.api.live) == ["m2"]


def test_boot_failure_closes_gpu(rig):
    r = rig()
    (r.remote / "boot-fails").touch()
    with pytest.raises(RuntimeError, match="模拟安装失败"):
        r.go()
    assert not r.api.live and r.state is None


def test_broken_remote_code_fails_fast(rig, monkeypatch):
    r = rig()
    r.go()
    monkeypatch.setattr(cb, "LAUNCH", "1 / 0")
    with pytest.raises(cb.KernelError):
        r.go(job="job2")


def test_job_error_surfaces_and_next_job_works(rig):
    r = rig()
    r.go()
    with pytest.raises(RuntimeError, match="OOM"):
        r.go(job="job2", prompt="fail")
    assert r.go(job="job3") == VIDEO


def test_corrupt_download_is_retried(rig):
    r = rig()
    r.api.corrupt = 2
    assert r.go() == VIDEO


def test_restart_closes_only_own_leftover(rig):
    r = rig()
    r.go()
    r.api.live["someone-else"] = {"endpoint": "someone-else", "gpu": "A100", "url": "u", "token": "t"}
    again = r.make()                    # 相当于进程崩溃后重启
    assert again.alive()
    assert list(r.api.live) == ["someone-else"] and again._load_state() is None


def test_stop_retries_until_confirmed(rig):
    r = rig()
    r.go()
    r.api.stubborn = 2
    r.backend.release()
    assert not r.api.live and r.state is None


def test_unconfirmed_stop_keeps_record(rig):
    r = rig()
    r.go()
    r.api.stubborn = 99
    with pytest.raises(RuntimeError, match="没有确认关闭"):
        r.backend.release()
    assert r.state["endpoint"] == "m1"
    r.api.stubborn = 0
    assert r.go(job="job2") == VIDEO    # 开新机器前先把旧的关掉
    assert r.api.killed[0] == "m1" and len(r.api.live) == 1


def test_auth_failure_shows_and_recovers(rig):
    r = rig()
    r.api.denied = True
    assert not r.backend.alive() and "授权" in r.backend.offline_reason
    r.api.denied = False
    r.now += 61
    assert r.backend.alive() and r.backend.offline_reason is None


def test_daily_limit(rig):
    r = rig(H3_COLAB_DAILY_UNITS="5")
    r.go()
    r.backend.budget.add(5)
    assert not r.backend.alive() and "额度" in r.backend.offline_reason
    for _ in range(50):
        if not r.api.live:
            break
        time.sleep(0.05)
    assert not r.api.live
    assert r.make().budget.spent        # 重启后还记得
    r.backend.budget._data["date"] = "2000-01-01"
    assert r.backend.alive()


def test_free_day_has_no_limit_but_still_counts(rig):
    today = f"{cb.datetime.now(cb.BEIJING):%Y-%m-%d}"
    r = rig(H3_COLAB_DAILY_UNITS="5", H3_COLAB_FREE_DAY=today)
    r.go()
    r.backend.budget.add(500)
    assert r.backend.alive() and r.backend.offline_reason is None and r.api.live
    assert r.backend.budget.used >= 500
    r.env["H3_COLAB_FREE_DAY"] = "2000-01-01"       # 过了那天就恢复上限
    assert r.make().budget.spent


def test_all_kernels_share_one_heartbeat(tmp_path, monkeypatch):
    """断线后换了内核，旧内核的看门狗不能因为没人联系它就把机器关掉。"""
    code = cb.PRELUDE.replace("__REMOTE__", tmp_path.as_posix()).replace("__WATCHDOG__", "900")
    watchers, old, new = [], {}, {}
    monkeypatch.setattr(threading, "Thread", lambda target, daemon: type("T", (), {
        "start": lambda self: watchers.append(target)})())
    exec(code, old)
    exec(code, new)
    exec(code, new)             # 重连同一个内核不会多开看门狗
    assert len(watchers) == 2
    beat, killed = tmp_path / "beat", []
    runtime = type("R", (), {"unassign": staticmethod(lambda: killed.append(1))})
    monkeypatch.setitem(sys.modules, "google.colab", type(sys)("google.colab"))
    monkeypatch.setitem(sys.modules, "google", type(sys)("google"))
    sys.modules["google.colab"].runtime = runtime

    class Enough(Exception):
        pass

    def watch(naps):
        left = iter(range(naps))

        def nap(_):
            if next(left, None) is None:
                raise Enough
        monkeypatch.setattr(time, "sleep", nap)
        with contextlib.suppress(Enough):
            watchers[0]()

    cb.os.utime(beat, (time.time() - 5000,) * 2)
    exec(cb.PRELUDE_BEAT, new)          # 只有新内核在联系
    watch(3)
    assert not killed
    cb.os.utime(beat, (time.time() - 5000,) * 2)       # 真的全都失联才关
    watch(3)
    assert killed


def test_old_machine_is_replaced(rig):
    r = rig(H3_COLAB_MAX_HOURS="6")
    r.go()
    r.now += 6 * 3600 + 1
    assert r.go(job="job2") == VIDEO and r.api.assigns == 2


def test_close_during_job(rig):
    r = rig()
    threading.Timer(1.5, r.backend.close).start()
    with pytest.raises(Exception):
        r.go(prompt="slow")
    for _ in range(40):
        if not r.api.live:
            break
        time.sleep(0.05)
    assert not r.api.live and r.state is None


def test_int8_attention_is_default_and_can_be_turned_off(rig, monkeypatch):
    r = rig()
    sent = []
    ask = r.backend._ask
    monkeypatch.setattr(r.backend, "_ask", lambda code, **v: (sent.append(v.get("ENV")), ask(code, **v))[1])
    assert r.go() == VIDEO
    assert {e["H3_COMFY_FLAGS"] for e in sent if e} == {"--use-ck-attention"}
    r.env["H3_COLAB_COMFY_FLAGS"] = ""
    assert r.make().flags == ""


def test_secret_file_mode(tmp_path):
    f = tmp_path / "t.json"
    cb.write_private(f, "{}")
    if sys.platform != "win32":
        assert f.stat().st_mode & 0o777 == 0o600
    assert f.read_text() == "{}"
