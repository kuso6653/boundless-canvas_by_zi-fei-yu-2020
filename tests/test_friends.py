"""注册、资源授权和用户管理。使用临时数据与模拟后端。"""
import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_gateway import FakeBackend, WRITE, finished, post, submit, until, world  # noqa: F401
from test_personal import CONFIG, PATH, enable_and_connect
from test_channels import Gate, KEY, SITE
import friends as fr

USERS = "/api/admin/users"
SWITCH = "/api/admin/registration"
PASSWORD = "example-pw-1234"


def register(w, name="阿花", **extra):
    c = w.client()
    r = c.post("/api/register", json=dict(name=name, password=PASSWORD, **extra), headers=WRITE)
    assert r.status_code == 200, r.text
    c.headers["X-CSRF-Token"] = c.get("/api/state").json()["me"]["csrf"]
    return c


def login(w, name, password=PASSWORD):
    return w.client().post("/api/login", json=dict(name=name, password=password), headers=WRITE)


def url(admin, name="阿花"):
    return USERS + "/" + next(u["id"] for u in admin.get(USERS).json()["users"] if u["name"] == name)


def test_registration_and_admin_boundary(world):
    w = world()
    guest, admin = w.client(), w.client("管理员")
    assert guest.get("/invite").status_code == 404
    assert admin.post("/api/invites").status_code == 404
    assert guest.get("/admin/users").headers["location"] == "/login"
    assert guest.get(USERS).status_code == 401
    assert admin.get("/admin/users").status_code == 200
    body = dict(name="阿花", password=PASSWORD)
    assert guest.post("/api/register", json=body).status_code == 403
    assert guest.post("/api/register", json=body, headers={**WRITE, "Sec-Fetch-Site": "cross-site"}).status_code == 403
    for key in ("admin", "gpu", "shared", "daily"):
        assert guest.post("/api/register", json={**body, key: True}, headers=WRITE).status_code == 400
    c = register(w)
    assert not c.get("/api/state").json()["me"]["admin"]
    assert c.get("/admin/users").headers["location"] == "/"
    assert c.get(USERS).status_code == 403
    for path in (USERS, url(admin), url(admin) + "/delete", SWITCH, "/api/admin/settings"):
        assert c.post(path, json=body).status_code == 403
    assert admin.post(USERS, json=body, headers=WRITE).status_code == 403
    assert c.post("/api/register", json=body).status_code == 409
    assert login(w, "阿花").status_code == 200
    assert login(w, "阿花", PASSWORD + "x").status_code == 401
    assert guest.post("/api/login", json={"code": PASSWORD}, headers=WRITE).status_code == 400
    assert PASSWORD not in (w.settings.data / "friends.json").read_text(encoding="utf-8")
    assert "password" not in admin.get(USERS).text and "credential_hash" not in admin.get(USERS).text


def test_registration_toggle_admin_add_restart(world):
    w = world()
    admin = w.client("管理员")
    assert w.client().get("/api/registration").json()["enabled"]
    assert admin.post(SWITCH, json={"enabled": False}).status_code == 200
    body = dict(name="新用户", password=PASSWORD)
    assert w.client().post("/api/register", json=body, headers=WRITE).status_code == 403
    assert admin.post(USERS, json={**body, "admin": True}).status_code == 400
    assert admin.post(USERS, json={**body, "shared": True, "daily": 4}).status_code == 200
    w.studio.stop()
    again = world(users=w.users)
    assert not again.client().get("/api/registration").json()["enabled"]
    user = again.studio.config.users["新用户"]
    assert user.shared and not user.gpu and not user.admin and user.daily == 4
    assert login(again, user.name).status_code == 200
    assert again.client("管理员").post(SWITCH, json={"enabled": True}).status_code == 200
    register(again)


def test_username_required_and_password_reset(world):
    w = world(users=[{"name": "管理员", "password": PASSWORD, "admin": True},
                     {"name": "小明", "password": PASSWORD}])
    admin, c = w.client("管理员"), w.client("小明")
    assert admin.get("/api/state").json()["me"]["admin"]
    assert not c.get("/api/state").json()["me"]["admin"]
    assert login(w, "无人", PASSWORD).status_code == 401
    assert "口令" not in w.client().get("/login").text
    assert admin.post(url(admin, "小明"), json={"password": "new-password"}).status_code == 200
    assert c.get("/api/state").status_code == 401
    assert login(w, "小明", PASSWORD).status_code == 401
    assert login(w, "小明", "new-password").status_code == 200
    assert login(w, "管理员", PASSWORD).status_code == 200


def test_permissions_submission_and_defaults(world):
    w = world()
    gate = Gate()
    w.studio.http = gate.http()
    admin = w.client("管理员")
    shared = admin.post("/api/admin/channels", json=dict(name="网关", base_url=SITE, kind="gateway",
                                                       model="h3", api_key=KEY)).json()["id"]
    c = register(w)
    target = url(admin)
    info = c.get("/api/state").json()
    assert info["channels"] == [] and info["shared_channels"]["configured"] and info["access"]["gpu_enabled"]
    assert not info["use_gpu"] and not info["online"] and SITE not in str(info)
    assert post(c).status_code == 403
    assert not info["access"]["personal"] and "联系管理员" in info["offline_reason"]
    for route in ("gpu", shared):
        assert post(c, channel=route).status_code == 403
        assert c.post(PATH + "/default", json={"channel": "" if route == "gpu" else route}).status_code in (400, 403)
    assert not w.backend.seen and not gate.orders
    assert admin.post(target, json={"gpu": True}).status_code == 200
    assert c.post(PATH + "/default", json={"channel": ""}).status_code == 200
    assert finished(c, submit(c, channel="gpu"))
    assert post(c, channel=shared).status_code == 403
    assert admin.post(target, json={"gpu": False, "shared": True}).status_code == 200
    assert post(c).status_code == 403
    assert c.post(PATH + "/default", json={"channel": shared}).status_code == 200
    assert finished(c, submit(c))["channel"] == shared
    assert admin.post(target, json={"shared": False}).status_code == 200
    assert post(c).status_code == 403
    w.studio.prefs.set_use_gpu(False)
    assert post(c, channel=shared).status_code == 403
    enable_and_connect(w)
    assert c.post(PATH, json=CONFIG).status_code == 200
    assert finished(c, submit(c))["channel"] == "personal"


def test_disable_reset_delete_and_reservation(world):
    w = world()
    enable_and_connect(w)
    admin, c = w.client("管理员"), register(w)
    target = url(admin)
    assert c.post(PATH, json=CONFIG).status_code == 200
    for bad in ({"disabled": 1}, {"gpu": "yes"}, {"daily": 0}, {"daily": True}, {"admin": True},
                {"password": "short"}, {"name": "另一个人"}, {}):
        assert admin.post(target, json=bad).status_code == 400
    assert admin.post(target, json={"disabled": True}).status_code == 200
    assert login(w, "阿花").status_code == 401
    assert admin.post(target, json={"disabled": False}).status_code == 200
    assert c.get("/api/state").status_code == 401
    assert admin.post(target, json={"password": "new-password"}).status_code == 200
    assert login(w, "阿花").status_code == 401
    assert "阿花" not in w.studio.personal.rows
    assert login(w, "阿花", "new-password").status_code == 200
    other = register(w, "Amy")
    assert other.post(PATH, json=CONFIG).status_code == 200
    job = finished(other, submit(other))
    assert admin.post(url(admin, "Amy") + "/delete").status_code == 200
    assert other.get("/api/state").status_code == 401
    assert "Amy" not in w.studio.personal.rows and "Amy" not in w.studio.config.users
    assert job["id"] in w.studio.jobs
    w.studio.stop()
    again = world(users=w.users)
    assert login(again, "Amy").status_code == 401
    assert again.client("管理员").post(USERS, json=dict(name="Ａ my", password=PASSWORD)).status_code == 409


def test_fixed_account_overrides_and_admin_protection(world):
    w = world()
    admin, c = w.client("管理员"), w.client("小明")
    target, root = url(admin, "小明"), url(admin, "管理员")
    assert admin.post(root, json={"disabled": True}).status_code == 403
    assert admin.post(root + "/delete").status_code == 403
    assert admin.post(target, json={"gpu": False, "daily": None}).status_code == 200
    info = c.get("/api/state").json()
    assert not info["use_gpu"] and info["today"]["limit"] is None
    assert admin.post(target + "/delete").status_code == 200
    assert c.get("/api/state").status_code == 401
    w.studio.stop()
    assert login(world(users=w.users), "小明", w.password("小明")).status_code == 401


def test_running_work_prevents_deletion(world):
    w = world(backend=FakeBackend(hold=True))
    admin, c = w.client("管理员"), w.client("小明")
    path = url(admin, "小明") + "/delete"
    job = submit(c)
    until(lambda: w.backend.seen)
    assert admin.post(path).status_code == 409
    w.backend.release()
    finished(c, job)
    assert admin.post(path).status_code == 200


def test_names_and_concurrent_signup(world):
    w = world()
    admin = w.client("管理员")
    finished(admin, submit(admin))
    next(iter(w.studio.jobs.values())).owner = "旧用户"

    def join(name):
        return w.client().post("/api/register", json=dict(name=name, password=PASSWORD), headers=WRITE).status_code

    with ThreadPoolExecutor(3) as pool:
        assert sorted(pool.map(join, ("Amy", "ＡＭＹ", "a my"))) == [200, 409, 409]
    for name in ("管理员", " 小明", "小\u200b明", "旧用户"):
        assert join(name) == 409
    for name in ("", "   ", "\u200b", "一" * 13, None, 5, ["a"]):
        assert join(name) == 400
    for _ in range(7):
        status = join("")
    assert status == 429


def test_broken_file_stops_startup(tmp_path):
    path = tmp_path / "friends.json"
    path.write_text("{坏的", encoding="utf-8")
    with pytest.raises(json.JSONDecodeError):
        fr.Friends(path)


def test_permission_rechecked_after_upload(world, monkeypatch):
    import gateway
    w = world()
    c, admin = w.client("小明"), w.client("管理员")
    target = url(admin, "小明")
    decode = gateway.read_image

    def during_decode(data):
        assert admin.post(target, json={"gpu": False}).status_code == 200
        return decode(data)

    monkeypatch.setattr(gateway, "read_image", during_decode)
    assert post(c, channel="gpu").status_code == 403
    assert not w.studio.jobs and not w.backend.seen


def test_admin_list_reports_quota_in_five_second_units(world):
    w = world()
    admin, c = w.client("管理员"), register(w)
    assert admin.post(url(admin), json={"gpu": True, "daily": 2}).status_code == 200
    finished(c, submit(c, seconds="10"))
    row = next(r for r in admin.get(USERS).json()["users"] if r["name"] == "阿花")
    assert row["today"] == row["daily"] == 2
    assert post(c).status_code == 429
