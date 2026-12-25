"""显卡开关的测试，不需要显卡，也不会真的发推送。

用法：python -m pytest tests/test_session.py -q
"""
import json
import logging
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

import test_gateway as t
from test_gateway import FakeBackend, finished, job, post, submit, until, world  # noqa: F401
import gateway as g
import session as s


class Gpu(FakeBackend):
    """要先 prepare 才能用。grant() 放行一次抢卡；FakeBackend.release 是放行生成，这里改叫 go。"""
    go = FakeBackend.release
    cold_s = 45

    def __init__(self, broken=None, refuse=0, stuck=0, **kw):
        super().__init__(**kw)
        self.broken, self.refuse, self.stuck = broken, refuse, stuck
        self.ready, self.prepared, self.released = False, 0, 0
        self.got, self.phase = threading.Event(), "waiting_gpu"

    def grant(self):
        self.got.set()

    def prepare(self, on_phase, stop):
        self.prepared += 1
        while not self.got.is_set():
            on_phase(self.phase)
            if stop():
                return False
            time.sleep(0.01)
        if self.broken:
            raise self.broken
        on_phase("booting")
        self.ready = True
        return True

    def generate(self, *a):
        assert self.ready, "显卡没开就开始生成了"
        super().generate(*a)

    def release(self):
        assert not self.hold or not self.seen or self.gate._value == 0
        self.released += 1
        if self.released <= self.stuck:
            raise RuntimeError("没确认关掉")
        if self.released <= self.stuck + self.refuse:
            return False
        self.ready = False
        return True


@pytest.fixture
def room(world, monkeypatch):
    """返回 (世界, 管理员, 小明, 推送记录)。"""
    monkeypatch.setattr(s.Session, "TICK", 0.01)
    monkeypatch.setattr(s.Session, "RETRY", 0.05)

    def make(backend=None, **kw):
        w = world(backend=backend or Gpu(), manual_gpu=True, **kw)
        pushed = []
        w.studio.session.push = lambda title, body: pushed.append((title, body))
        return w, w.client("管理员"), w.client("小明"), pushed

    return make


def gpu(c):
    return c.get("/api/state").json()["gpu"]


def press(c, what, hours=3, ok=200):
    r = c.post(f"/api/gpu/{what}", json={"hours": hours} if what == "start" else None)
    assert r.status_code == ok, r.text
    return r.json()


def opened(w, boss):
    press(boss, "start")
    w.backend.grant()
    until(lambda: gpu(boss)["state"] == "open")


def reach(client, state):
    return until(lambda: (v := gpu(client))["state"] == state and v)


# ---------- 权限 ----------

def test_only_admin_can_switch(room):
    w, boss, c, _ = room()
    for what in ("start", "cancel", "close"):
        assert press(c, what, ok=403)["error"] == "只有管理员能开关显卡。"
        assert boss.post(f"/api/gpu/{what}", json={"hours": 1}, headers={"X-CSRF-Token": "x"}).status_code == 403
        assert boss.post(f"/api/gpu/{what}", json={"hours": 1}, headers={"Sec-Fetch-Site": "cross-site"}).status_code == 403
        assert w.client().post(f"/api/gpu/{what}", json={}, headers=t.WRITE).status_code == 401
    assert w.backend.prepared == 0 and gpu(c) is None
    for bad in (2, -1, 99, "3", None, True, False, [1]):
        press(boss, "start", bad, ok=400)
    assert boss.post("/api/gpu/start", content="x").status_code == 400
    assert w.backend.prepared == 0


def test_old_way_without_prepare(world):
    w = world(manual_gpu=True)                          # 后端没有 prepare，比如 ComfyUI
    assert gpu(w.client("小明")) is None and press(w.client("管理员"), "start", ok=409)
    finished(w.client("小明"), submit(w.client("小明")))


def test_old_way_is_the_default(world):
    backend = Gpu()
    backend.ready = True
    w = world(backend=backend)
    finished(w.client("小明"), submit(w.client("小明")))
    assert w.studio.session is None and backend.prepared == 0


# ---------- 正常一轮 ----------

def test_whole_round(room):
    w, boss, c, pushed = room(Gpu(hold=True))
    a, b = submit(c), submit(c)                         # 没开时也能提交，只是排队
    time.sleep(0.1)
    j = job(c, b)
    assert (j["status"], j["ahead"], j["hold"]) == ("queued", 1, "off")
    assert "remaining_s" not in j and "wait_s" not in j                # 不给假的时间
    q = c.get("/api/state").json()["queue"]
    assert (q["hold"], q["cold_s"], q["boot"], q["count"]) == ("off", 0, False, 2)
    assert w.backend.prepared == 0                      # 提交不会自己去开显卡

    press(boss, "start", 6)
    assert gpu(c) is None
    v = gpu(boss)
    assert v["state"] == "grabbing" and v["phase"] == "waiting_gpu" and v["limit_s"] == 6 * 3600 and not v["stopping"]
    assert job(c, a)["hold"] == "grabbing" and not pushed
    w.backend.grant()
    assert reach(boss, "open")["state"] == "open"
    assert gpu(boss)["on_s"] == 0
    assert pushed == [("可以玩了", "显卡开好了，排队的 2 条先开始做。玩完记得点「关闭显卡」，不关会一直扣单元。")]
    until(lambda: job(c, a)["status"] == "running")
    assert job(c, b)["hold"] is None and job(c, b)["remaining_s"] > 0
    w.backend.go(2)
    finished(c, a), finished(c, b)

    w.studio.session.got -= 9 * 3600                    # 没有时限，开多久都不会自己关
    time.sleep(0.1)
    assert gpu(boss)["state"] == "open" and gpu(boss)["on_s"] >= 9 * 3600 and w.backend.released == 0
    press(boss, "close")
    reach(boss, "off")
    assert w.backend.released == 1 and not w.backend.warm and len(pushed) == 1
    assert gpu(boss)["note"] is None and w.backend.prepared == 1


def test_close_while_generating(room):
    w, boss, c, pushed = room(Gpu(hold=True))
    opened(w, boss)
    a, b = submit(c), submit(c)
    until(lambda: len(w.backend.seen) == 1)
    press(boss, "close")
    assert gpu(boss)["state"] == "closing" and gpu(boss)["busy"] and gpu(c) is None
    time.sleep(0.1)
    assert w.backend.released == 0 and job(c, a)["status"] == "running"     # 做完手上那条才关
    assert job(c, b)["hold"] == "off"
    press(boss, "start", ok=409)                        # 还没关好，不能马上再抢
    w.backend.go()
    finished(c, a)
    reach(boss, "off")
    assert w.backend.released == 1 and len(w.backend.seen) == 1
    assert job(c, b)["status"] == "queued"              # 没做的留在队里
    opened(w, boss)                                     # 下次开机接着做
    w.backend.go()
    finished(c, b)


# ---------- 取消、关闭、连点 ----------

def test_cancel_while_grabbing(room):
    w, boss, c, pushed = room()
    a = submit(c)
    press(boss, "start")
    press(boss, "close", ok=409)
    press(boss, "cancel"), press(boss, "cancel")
    reach(boss, "off")
    assert not pushed and gpu(boss)["note"] is None and job(c, a)["status"] == "queued"
    assert w.backend.released == 1                      # 确认一遍没有显卡留着
    press(boss, "cancel"), press(boss, "close")         # 已经停了，再点也没事
    opened(w, boss)
    finished(c, a)


def test_stopping_is_shown(room):
    slow = threading.Event()

    class Slow(Gpu):
        def prepare(self, on_phase, stop):
            on_phase("waiting_gpu")
            until(stop), slow.wait(5)
            return False

    w, boss, c, _ = room(Slow())
    press(boss, "start"), press(boss, "cancel")
    assert gpu(boss)["stopping"] is True and c.get("/api/state").json()["queue"]["hold"] == "off"
    press(boss, "start", ok=409)
    slow.set()
    reach(boss, "off")


def test_cancel_just_as_gpu_arrives(room):
    class Racy(Gpu):
        def prepare(self, on_phase, stop):
            until(stop)
            self.ready = True                           # 刚要停就抢到了
            return True

    w, boss, c, pushed = room(Racy())
    press(boss, "start"), press(boss, "cancel")
    reach(boss, "off")
    assert w.backend.released == 1 and not w.backend.ready and not pushed


def test_double_click_starts_once(room):
    w, boss, c, _ = room()
    crowd = [threading.Thread(target=press, args=(boss, "start")) for _ in range(6)]
    [x.start() for x in crowd], [x.join() for x in crowd]
    assert w.backend.prepared == 1
    w.backend.grant()
    reach(boss, "open")
    press(boss, "start", ok=409), press(boss, "cancel", ok=409)
    press(boss, "close"), press(boss, "close")
    reach(boss, "off")
    assert w.backend.released == 1


# ---------- 没抢到、出错、被收回 ----------

def test_gives_up_at_the_limit(room):
    w, boss, c, pushed = room()
    press(boss, "start", 1)
    w.studio.session.since -= 3601
    reach(boss, "off")
    note = "抢了 1 小时没抢到显卡，已经停了。"
    assert pushed == [("没抢到显卡", note)] and gpu(boss)["note"] == note and gpu(c) is None
    press(boss, "start", 1)
    assert gpu(boss)["note"] is None


def test_until_it_is_got(room):
    w, boss, c, pushed = room()
    press(boss, "start", 0)
    assert gpu(boss)["limit_s"] == 0 and gpu(boss)["hours"][0] == 0
    w.studio.session.since -= 90 * 3600
    time.sleep(0.1)
    assert gpu(boss)["state"] == "grabbing" and not pushed      # 多久都不会自己停
    press(boss, "cancel")
    reach(boss, "off")
    press(boss, "start", 0)
    w.backend.grant()
    reach(boss, "open")
    assert [x[0] for x in pushed] == ["可以玩了"]


def test_limit_does_not_apply_once_booting(room):
    w, boss, c, _ = room()
    w.backend.phase = "booting"
    press(boss, "start", 1)
    until(lambda: gpu(boss)["phase"] == "booting")
    w.studio.session.since -= 9999
    time.sleep(0.1)
    assert gpu(boss)["state"] == "grabbing"
    w.backend.grant()
    reach(boss, "open")


@pytest.mark.parametrize("error, text", [(t.Told("x"), t.Told.user_message), (OSError("secret-path"), "开显卡时出错了，这次没开成，可以再抢一次。")])
def test_prepare_fails(room, error, text):
    w, boss, c, pushed = room(Gpu(broken=error))
    press(boss, "start")
    w.backend.grant()
    reach(boss, "off")
    assert gpu(boss)["note"] == text and pushed == [("显卡没开成", text)] and w.backend.released == 1


def test_gpu_taken_back_when_idle(room):
    w, boss, c, pushed = room()
    opened(w, boss)
    w.backend.ready = False
    reach(boss, "off")
    assert [p[0] for p in pushed] == ["可以玩了", "显卡没了"] and "收回" in gpu(boss)["note"]
    time.sleep(0.1)
    assert w.backend.prepared == 1                      # 不自动重抢


def test_gpu_taken_back_while_generating(room):
    class Greedy(Gpu):
        def generate(self, spec, out, on_step, on_phase):
            super().generate(spec, out, on_step, on_phase)
            self.ready = False
            on_phase("waiting_gpu")                     # 后端想自己再申请一台
            raise AssertionError("不该走到这里")

    w, boss, c, pushed = room(Greedy(hold=True))
    opened(w, boss)
    a, b = submit(c), submit(c)
    until(lambda: w.backend.seen)
    w.backend.go()
    assert finished(c, a, "failed")["error"] == s.GpuLost.user_message
    reach(boss, "off")
    assert job(c, b)["status"] == "queued" and len(w.backend.seen) == 1 and pushed[-1][0] == "显卡没了"


def spend(backend):
    backend.offline_reason = "今天的显卡额度用完了，明天再来。"


def test_daily_limit_closes_and_says_so(room):
    w, boss, c, pushed = room(Gpu(stuck=1))
    s.Session.RETRY = 0.3
    opened(w, boss)
    spend(w.backend)
    w.backend.ready = False                             # 后端到上限会自己关
    until(lambda: gpu(boss)["trouble"])
    assert [p[0] for p in pushed] == ["可以玩了"]        # 没确认关掉，先不说已关
    reach(boss, "off")
    assert pushed[1:] == [("今天额度用完，显卡已关", w.backend.offline_reason)] and gpu(boss)["note"] is None
    w.backend.offline_reason = None
    opened(w, boss)                                     # 第二天照常能开，不会重复推送
    press(boss, "close")
    reach(boss, "off")
    assert [p[0] for p in pushed] == ["可以玩了", "今天额度用完，显卡已关", "可以玩了"]


def test_daily_limit_does_not_start_next_job(room):
    w, boss, c, _ = room(Gpu(hold=True))
    opened(w, boss)
    a, b = submit(c), submit(c)
    until(lambda: w.backend.seen)
    spend(w.backend)
    w.backend.go(2)
    finished(c, a)
    time.sleep(0.2)
    assert len(w.backend.seen) == 1 and job(c, b)["status"] == "queued"


def test_not_confirmed_closed(room):
    w, boss, c, _ = room(Gpu(stuck=2, refuse=2))
    s.Session.RETRY = 0.3
    opened(w, boss)
    press(boss, "close")
    until(lambda: gpu(boss)["trouble"])
    assert gpu(boss)["state"] == "closing" and gpu(c) is None
    press(boss, "start", ok=409)
    reach(boss, "off")
    assert w.backend.released == 5 and gpu(boss)["trouble"] is False


def test_offline_backend_cannot_start(room):
    w, boss, c, _ = room()
    w.backend.up, w.backend.offline_reason = False, "显卡授权失效了，请联系管理员。"
    until(lambda: not c.get("/api/state").json()["online"], 15)
    assert press(boss, "start", ok=503)["error"] == "显卡授权失效了，请联系管理员。"


# ---------- 重启、空闲、设置 ----------

def test_restart_goes_back_to_off(room, tmp_path):
    w, boss, c, _ = room(Gpu(hold=True))
    opened(w, boss)
    a, b = submit(c), submit(c)
    until(lambda: w.backend.seen)
    w.studio.stop()
    again = Gpu()
    w2, boss2, c2, _ = room(again, users=w.users)
    assert gpu(boss2)["state"] == "off" and again.prepared == 0
    assert job(c2, a)["status"] == "failed" and job(c2, b)["hold"] == "off"
    w.backend.go()
    opened(w2, boss2)
    finished(c2, b)


def test_restart_while_grabbing(room):
    w, boss, c, pushed = room()
    press(boss, "start")
    until(lambda: w.backend.prepared)
    w.studio.stop()
    time.sleep(0.1)
    assert not pushed and not any(x.name == "h3-grab" and x.is_alive() for x in threading.enumerate())


def test_idle_minutes_is_ignored(room):
    calls = []
    w, boss, c, _ = room(idle_minutes=0.1 / 60, on_idle=lambda: calls.append(1))
    opened(w, boss)
    finished(c, submit(c))
    time.sleep(1.2)
    assert gpu(boss)["state"] == "open" and w.backend.released == 0 and not calls


def test_settings(tmp_path):
    env = {"H3_CONFIG": "a", "H3_DATA": str(tmp_path)}
    assert g.Settings.from_env(env).manual_gpu is False
    x = g.Settings.from_env({**env, "H3_MANUAL_GPU": "1", "H3_BARK_URL": "https://bark/KEY", "H3_PUBLIC_URL": "https://v"})
    assert (x.manual_gpu, x.bark_url, x.public_url) == (True, "https://bark/KEY", "https://v") and "KEY" not in repr(x)


# ---------- 推送 ----------

def test_bark_request_and_secrecy(caplog):
    got, answer = [], [200]

    class Phone(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            got.append((self.path, self.headers["Content-Type"], json.loads(body)))
            self.send_response(answer[0])
            self.end_headers()

        def log_message(self, *a):
            pass

    server = HTTPServer(("127.0.0.1", 0), Phone)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    caplog.set_level(logging.DEBUG)
    try:
        address = f"http://127.0.0.1:{server.server_port}/SECRETKEY"
        s.Bark(address + "/", "https://v.example")._send("可以玩了", "正文")
        assert got == [("/SECRETKEY", "application/json; charset=utf-8",
                        {"title": "可以玩了", "body": "正文", "group": "让图动起来", "level": "timeSensitive", "url": "https://v.example"})]
        answer[0] = 500
        s.Bark(address)._send("a", "b")
        assert "url" not in got[1][2]
    finally:
        server.shutdown()
        server.server_close()
    s.Bark(address)._send("a", "b")                     # 连不上
    s.Bark("https://bad host/SECRETKEY")._send("a", "b")
    s.Bark("bark/SECRETKEY")("a", "b")                  # 格式不对就停用
    s.Bark("")("a", "b")
    assert "SECRETKEY" not in caplog.text and "HTTP 500" in caplog.text and caplog.text.count("推送失败") == 3


def test_bark_address_never_reaches_the_page(room):
    w, boss, _, _ = room(bark_url="https://bark.example/SECRETKEY")
    assert "SECRETKEY" not in boss.get("/api/state").text


# ---------- 模拟后端 ----------

def test_mock_with_button(world, tmp_path):
    pytest.importorskip("av")
    data = tmp_path / "data"
    data.mkdir()
    (data / "mock_no_gpu").touch()
    w = world(backend=g.MockBackend(speed=400, offline_flag=data / "mock_offline"), manual_gpu=True)
    boss = w.client("管理员")
    a = submit(boss, tier="fast")
    press(boss, "start")
    time.sleep(0.5)
    assert gpu(boss)["phase"] == "waiting_gpu"
    (data / "mock_no_gpu").unlink()
    finished(boss, a)
    assert gpu(boss)["state"] == "open"
    (data / "mock_lost").touch()
    reach(boss, "off")
