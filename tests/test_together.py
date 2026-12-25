"""网关、显卡开关和 colab_backend 合起来跑：Colab 和 ComfyUI 是假的，中间的代码都是真的。

用法：python -m pytest tests/test_together.py -q
"""
import time

import pytest

from test_colab_backend import comfy, rig  # noqa: F401
from test_gateway import finished, job, submit, until, world  # noqa: F401
from test_session import gpu, opened, press, reach
import session as s  # 要在上面几行之后，它们会把 src 加进路径


@pytest.fixture
def real(rig, world, monkeypatch):
    monkeypatch.setattr(s.Session, "TICK", 0.02)
    monkeypatch.setattr(s.Session, "RETRY", 0.05)

    def make(**api):
        r = rig()
        for k, v in api.items():
            setattr(r.api, k, v)
        r.backend.grant = lambda: None
        w = world(backend=r.backend, manual_gpu=True)
        pushed = []
        w.studio.session.push = lambda title, body: pushed.append(title)
        return r, w, w.client("管理员"), w.client("小明"), pushed

    return make


def test_queue_grab_generate_end(real):
    r, w, boss, c, pushed = real(no_gpu=2)
    a = submit(c)
    time.sleep(0.2)
    assert job(c, a)["hold"] == "off" and r.api.assigns == 0       # 提交不会申请显卡
    opened(w, boss)
    finished(c, a)
    finished(c, submit(c))
    assert r.api.assigns == 3 and pushed == ["可以玩了"]             # 抢了三次，之后两条共用一台
    press(boss, "close")
    reach(boss, "off")
    assert not r.api.live


def test_cancel_leaves_no_gpu(real):
    r, w, boss, c, pushed = real(no_gpu=10**9)
    press(boss, "start")
    until(lambda: r.api.assigns > 1)
    press(boss, "cancel")
    reach(boss, "off")
    assert not r.api.live and not pushed


def test_reclaimed_while_generating_is_not_regrabbed(real):
    r, w, boss, c, pushed = real()
    opened(w, boss)
    a, b = submit(c, prompt="slow"), submit(c)
    until(lambda: (job(c, a).get("progress") or 0) > 0 or job(c, a).get("step"))
    r.api.live.clear()
    r.api.kernels.clear()
    r.api.break_next = 50
    assert finished(c, a, "failed")["error"] == s.GpuLost.user_message
    reach(boss, "off")
    assert r.api.assigns == 1 and not r.api.live                    # 没有自己再去申请
    assert job(c, b)["status"] == "queued" and pushed[-1] == "显卡没了"


def test_not_confirmed_closed_keeps_trying(real):
    r, w, boss, c, _ = real()
    opened(w, boss)
    r.api.stubborn = 7                                              # 后端一轮试 5 次，要第二轮才关掉
    press(boss, "close")
    until(lambda: gpu(boss)["trouble"])
    reach(boss, "off")
    assert not r.api.live


def test_daily_limit_closes_and_says_so(real, monkeypatch):
    r, w, boss, c, pushed = real()
    opened(w, boss)
    monkeypatch.setattr(w.studio, "_probed", float("-inf"))
    r.backend.budget.add(1000)
    assert reach(boss, "off")["state"] == "off" and gpu(c) is None
    assert not r.api.live and pushed == ["可以玩了", "今天额度用完，显卡已关"]
    assert press(boss, "start", ok=503)["error"] == "今天的显卡额度用完了，明天再来。"
