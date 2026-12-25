"""邀请链接和朋友管理的测试。用法：python -m pytest tests/test_friends.py -q"""
import json
import threading

import pytest
from test_gateway import FakeBackend, WRITE, finished, submit, world  # noqa: F401  world 是夹具

import friends as fr
import gateway as g

INVITE = {"X-CSRF-Token": "invite"}


def make(admin, people=2, days=7, daily=3):
    r = admin.post("/api/invites", json={"people": people, "days": days, "daily": daily})
    assert r.status_code == 200, r.text
    return r.json()


def look(c, token):
    return c.post("/api/invite/look", json={"token": token}, headers=INVITE)


def join(w, token, name, c=None):
    c = c or w.client()
    r = c.post("/api/invite/accept", json={"token": token, "name": name}, headers=INVITE)
    if r.status_code == 200:
        c.headers["X-CSRF-Token"] = c.get("/api/state").json()["me"]["csrf"]
    return c, r


def test_join_then_use_and_login_elsewhere(world):
    w = world()
    boss = w.client("管理员")
    token = make(boss)["token"]
    assert w.client().get("/invite").status_code == 200     # 不登录也能打开
    seen = look(w.client(), token).json()
    assert (seen["host"], seen["left"], seen["daily"], seen["me"]) == ("管理员", 2, 3, None)
    c, r = join(w, token, "  阿 花 ")
    assert r.json()["name"] == "阿 花" and "httponly" in r.headers["set-cookie"].lower()
    me = c.get("/api/state").json()
    assert me["me"]["name"] == "阿 花" and me["me"]["admin"] is False and me["today"] == {"used": 0, "limit": 3}
    finished(c, submit(c))
    other = w.client()                                      # 换一台设备用口令登录
    assert other.post("/api/login", json={"code": r.json()["code"]}, headers=WRITE).status_code == 200
    assert len(other.get("/api/state").json()["jobs"]) == 1
    assert look(c, token).json()["me"] == "阿 花"
    assert join(w, token, "别名", c)[1].status_code == 409      # 已经登录的不会被换成另一个人
    row = boss.get("/api/friends").json()["friends"][0]
    assert (row["name"], row["today"], row["total"]) == ("阿 花", 1, 1) and row["last"]


def test_friend_never_gets_admin_power(world):
    w = world()
    boss = w.client("管理员")
    token = make(boss)["token"]
    c, _ = join(w, token, "阿花")
    boss_job = submit(boss)
    for path, body in (("/api/invites", {"people": 1, "days": 1, "daily": 1}), ("/api/invites/x/stop", {}),
                       ("/api/friends/x", {"daily": 5}), ("/api/friends/x/code", {}),
                       ("/api/gpu/start", {"hours": 1}), ("/api/gpu/cancel", {}), ("/api/gpu/close", {})):
        assert c.post(path, json=body).status_code == 403, path
        assert w.client().post(path, json=body, headers=WRITE).status_code == 401, path
    assert c.get("/api/friends").status_code == 403 and w.client().get("/api/friends").status_code == 401
    assert c.get("/api/state?everyone=1").json()["jobs"] == [] and c.get(f"/api/jobs/{boss_job}/image").status_code == 404
    assert boss.post("/api/invites", json={"people": 1, "days": 1, "daily": 1}, headers={"X-CSRF-Token": "x"}).status_code == 403


def test_names_cannot_collide(world):
    w = world()
    boss = w.client("管理员")
    finished(boss, submit(boss))
    w.studio.jobs[next(iter(w.studio.jobs))].owner = "旧朋友"       # 已经不在名单里、但作品还在的人
    token = make(boss, people=5)["token"]
    assert join(w, token, "Amy")[1].status_code == 200
    for name in ("管理员", " 小明", "小\u200b明", "旧朋友", "amy", "ＡＭＹ", "A my"):
        assert join(w, token, name)[1].status_code == 409, name
    for name in ("", "   ", "\u200b", "一" * 13, None, 5, ["a"]):
        assert join(w, token, name)[1].status_code == 400, name
    assert look(w.client(), token).json()["left"] == 4       # 没成功的不占名额


def test_link_limits(world, monkeypatch):
    w = world()
    boss = w.client("管理员")
    one = make(boss, people=1)["token"]
    assert join(w, one, "甲")[1].status_code == 200
    assert look(w.client(), one).status_code == join(w, one, "乙")[1].status_code == 410 and "名额" in look(w.client(), one).json()["error"]
    stopped = make(boss)
    assert boss.post(f"/api/invites/{stopped['id']}/stop").status_code == 200
    assert look(w.client(), stopped["token"]).status_code == 410
    late = make(boss, days=1)["token"]
    real = fr.time.time
    monkeypatch.setattr(fr.time, "time", lambda: real() + 86401)
    assert join(w, late, "丙")[1].status_code == 410
    monkeypatch.undo()
    assert [i["token"] for i in boss.get("/api/friends").json()["invites"]] == [late]
    for bad in ({}, {"people": 0, "days": 1, "daily": 1}, {"people": 21, "days": 1, "daily": 1}, {"people": True, "days": 1, "daily": 1},
                {"people": 1, "days": 31, "daily": 1}, {"people": 1, "days": 1, "daily": 0}, {"people": "2", "days": 1, "daily": 1}):
        assert boss.post("/api/invites", json=bad).status_code == 400, bad


def test_last_seat_goes_to_one_person(world):
    w = world()
    token = make(w.client("管理员"), people=1)["token"]
    got, ready = [], threading.Barrier(6)

    def go(n):
        c = w.client()
        ready.wait()
        got.append(c.post("/api/invite/accept", json={"token": token, "name": f"人{n}"}, headers=INVITE).status_code)

    threads = [threading.Thread(target=go, args=(n,)) for n in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert sorted(got) == [200] + [410] * 5 and len(w.studio.config.friends.rows) == 1


def test_guessing_is_slowed_but_dead_links_are_not_guesses(world):
    w = world()
    boss = w.client("管理员")
    dead = make(boss)
    boss.post(f"/api/invites/{dead['id']}/stop")
    c = w.client()
    assert {look(c, dead["token"]).status_code for _ in range(30)} == {410}
    assert [look(c, x).status_code for x in (None, 5, "", "é")] == [404] * 4
    assert [look(c, f"no{i}").status_code for i in range(17)] == [404] * 16 + [429]
    assert w.client("小明").get("/api/state").status_code == 200       # 不影响口令登录
    assert c.post("/api/invite/look", json={"token": "x"}).status_code == 403
    assert c.post("/api/invite/look", json={"token": "x"}, headers={**INVITE, "Sec-Fetch-Site": "cross-site"}).status_code == 403


def test_manage_friend_and_restart(world, tmp_path):
    w = world()
    boss = w.client("管理员")
    c, r = join(w, make(boss)["token"], "阿花")
    old = r.json()["code"]
    fid = boss.get("/api/friends").json()["friends"][0]["id"]
    assert boss.post(f"/api/friends/{fid}", json={"daily": 8}).status_code == 200
    assert c.get("/api/state").json()["today"]["limit"] == 8
    for bad in ({}, {"daily": 0}, {"disabled": 1}, {"admin": True}, {"daily": 5, "admin": True}):
        assert boss.post(f"/api/friends/{fid}", json=bad).status_code == 400, bad
    new = boss.post(f"/api/friends/{fid}/code").json()["code"]
    assert c.get("/api/state").status_code == 401                          # 换口令后旧登录马上失效
    login = lambda code: w.client().post("/api/login", json={"code": code}, headers=WRITE).status_code
    assert (login(old), login(new)) == (401, 200)
    assert boss.post(f"/api/friends/{fid}", json={"disabled": True}).status_code == 200 and login(new) == 401
    assert boss.post(f"/api/friends/{fid}", json={"disabled": False}).status_code == 200 and login(new) == 200
    text = (tmp_path / "data" / "friends.json").read_text(encoding="utf-8")
    assert old not in text and new not in text                              # 口令不落盘
    again = g.create_app(w.settings, FakeBackend())
    assert [u for u in again.state.studio.config.users] == ["阿花", "管理员", "小明", "小红"]
    assert boss.post("/api/friends/nope", json={"daily": 5}).status_code == 404


def test_broken_file_stops_startup(tmp_path):
    path = tmp_path / "friends.json"
    path.write_text("{坏的", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        fr.Friends(path)
