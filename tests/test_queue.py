"""轮流排队的测试。用法：python -m pytest tests/test_queue.py -q"""
from test_gateway import FakeBackend, finished, job, submit, until, world  # noqa: F401  world 是夹具

USERS = [{"name": "管理员", "admin": True, "daily": None}, {"name": "甲"}, {"name": "乙"}, {"name": "丙"}]


def room(world, **kw):
    w = world(backend=FakeBackend(hold=True), users=[dict(u) for u in USERS], **kw)
    return w, *(w.client(u["name"]) for u in USERS)


def running(w, job_id):
    until(lambda: w.studio.running == job_id)


def made(w):
    return [s["prompt"] for s in w.backend.seen]


def test_friends_take_turns(world):
    w, _, a, b, c = room(world)
    first = submit(a, "甲1")
    running(w, first)
    a2, a3 = submit(a, "甲2"), submit(a, "甲3")
    b1, c1 = submit(b, "乙1"), submit(c, "丙1")
    assert [job(x, i)["ahead"] for x, i in ((b, b1), (c, c1), (a, a2), (a, a3))] == [1, 2, 3, 4]
    w.backend.release()
    running(w, b1)
    submit(b, "乙2")                    # 正在做的人再交，排在已经在等的人后面
    w.backend.release(10)
    finished(a, a3)
    until(lambda: len(made(w)) == 6)
    assert made(w) == ["甲1", "乙1", "丙1", "甲2", "乙2", "甲3"]


def test_new_submit_estimate_uses_own_turn(world):
    w, boss, a, b, c = room(world)
    running(w, submit(a, "甲1"))
    submit(a, "甲2"), submit(a, "甲3")
    q = {n: x.get("/api/state").json()["queue"] for n, x in (("管", boss), ("甲", a), ("乙", b))}
    assert (q["管"]["count"], q["乙"]["count"], q["甲"]["count"]) == (1, 1, 3)
    assert q["管"]["wait_s"] <= q["乙"]["wait_s"] < q["甲"]["wait_s"]
    submit(b, "乙1")
    assert [x.get("/api/state").json()["queue"]["suggest"] for x in (boss, a, b, c)] == [None, None, None, "fast"]
    submit(c, "丙1")
    q = a.get("/api/state").json()["queue"]
    assert (q["people"], q["suggest"]) == (2, "fast")


def test_everyone_takes_turns_admin_too(world):
    w, boss, a, b, _ = room(world)
    a1 = submit(a, "甲1")
    running(w, a1)
    a2, b1 = submit(a, "甲2"), submit(b, "乙1")
    mine, more = submit(boss, "管1"), submit(boss, "管2")
    assert [job(x, i)["ahead"] for x, i in ((b, b1), (boss, mine), (a, a2), (boss, more))] == [1, 2, 3, 4]
    w.backend.release()
    running(w, b1)
    w.backend.release()
    running(w, mine)
    seen = job(a, a2)
    assert (seen["status"], seen["ahead"]) == ("queued", 1)      # 管理员的也算在前面的条数里
    assert a.get("/api/state").json()["queue"]["people"] == 1
    w.backend.release(10)
    finished(boss, more)
    assert made(w) == ["甲1", "乙1", "管1", "甲2", "管2"]


def test_admin_not_blocked_by_full_queue(world):
    w, boss, a, b, _ = room(world)
    w.write(limits={"per_user_queue": 3, "total_queue": 2})
    w.reload()
    running(w, submit(a))
    submit(a), submit(b)
    submit(boss)


def test_turns_survive_restart(world, tmp_path):
    w, _, a, b, _ = room(world)
    first = submit(a, "甲1")
    running(w, first)
    a2, b1 = submit(a, "甲2"), submit(b, "乙1")
    w.backend.release()
    running(w, b1)
    assert w.studio.order() == [a2]
    w.studio.queue.append(b1)           # 相当于还没开始就重启
    w.studio.running = None
    assert w.studio.order() == [b1, a2]
