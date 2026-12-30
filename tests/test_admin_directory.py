"""共享供应商的增删改、旧接口兼容、授权和调用。所有上游请求都走模拟服务。"""

import threading

from test_gateway import finished, submit, until, post, world as world
from test_providers import KEY, SITE, generate, save
from test_usage import setup, add, ok, SETTINGS
from test_suppliers import model

DIR = "/api/admin/directory"
SUPPLIERS = "/api/admin/suppliers"
VIDEO = "/api/admin/channels"


def supplier(admin, name="工作室", url=SITE, key=KEY):
    result = ok(admin.post(SUPPLIERS + "/save", json=dict(name=name, base_url=url, api_key=key)))
    return next(s for s in directory(admin)["suppliers"] if s["id"] == result["id"])


def directory(admin):
    r = admin.get(DIR)
    assert KEY not in r.text
    return ok(r)


def change(admin, action, row):
    return ok(admin.post(DIR + "/" + action, json=row))


def add_model(admin, s, kind, protocol, mid):
    m = change(admin, "save", model(s, kind, protocol, mid))
    return next(row for row in directory(admin)["models"] if row["id"] == m["id"])


def test_shared_image_legacy_protocol_is_one_editable_model(world):
    w = world(stock=False)
    admin, user, gate, grant = setup(w)
    w.studio.http = gate.http()
    vendor = supplier(admin)
    image = add_model(admin, vendor, "image", "auto", "gpt-image-2")
    w.studio.shared_models.settings["bindings"][image["id"]]["protocol"] = "images"
    body = model(vendor, "image", "images-multi", "gpt-image-2")
    assert admin.post(DIR + "/save", json=body).status_code == 400
    ok(admin.post(grant, json={"shared_image": True}))
    shown, = ok(user.get("/api/state"))["models"]["models"]
    assert shown["id"] == image["id"] and shown["max_refs"] == 4
    updated = change(admin, "save", dict(body, id=image["id"], revision=image["revision"], name="作画"))
    edited, = directory(admin)["models"]
    assert edited["id"] == updated["id"] == image["id"]
    assert edited["protocol"] == "images-multi" and edited["name"] == "作画"
    assert not gate.requests


def test_config_groups_only_authorized_models_by_public_supplier_name(world):
    w = world(stock=False)
    admin, user, gate, grant = setup(w)
    w.studio.http = gate.http()
    vendor = supplier(admin, name="工作室 · 上海")
    add_model(admin, vendor, "text", "chat", "custom-1")
    add_model(admin, vendor, "video", "videos-json", "grok-imagine-video")
    other = supplier(admin, name="备用站", url="https://other.example")
    image = add_model(admin, other, "image", "images", "custom-2")
    ok(admin.post(grant, json={"shared_text": True, "shared_image": False, "shared": True}))
    path = "/api/my-config/state"
    data = ok(user.get(path))
    text, = data["models"]["models"]
    video, = data["channels"]
    assert text["supplier_name"] == video["supplier_name"] == "工作室 · 上海"
    for endpoint in (path, "/my-config"):
        raw = user.get(endpoint).text
        assert all(value not in raw for value in (vendor["id"], KEY, SITE, vendor["masked"], "备用站", image["id"]))
    ok(admin.post(grant, json={"shared_image": True, "shared": False}))
    data = ok(user.get(path))
    assert not data["channels"]
    assert {m["supplier_name"] for m in data["models"]["models"]} == {"工作室 · 上海", "备用站"}
    change(admin, "toggle", image)
    assert "备用站" not in user.get(path).text
    assert not gate.orders


def test_shared_account_for_all_three_kinds(world):
    w = world(stock=False)
    admin, user, gate, grant = setup(w)
    w.studio.http = gate.http()
    s = supplier(admin)
    assert directory(admin)["models"] == []
    assert change(admin, "catalog", model(s))["models"] == ["custom-1", "custom-2"]
    text = add_model(admin, s, "text", "chat", "custom-1")
    image = add_model(admin, s, "image", "images-multi", "custom-2")
    video = add_model(admin, s, "video", "videos-json", "grok-imagine-video-1.5")
    assert change(admin, "test", text)["ok"]
    assert change(admin, "test", video)["ok"] is None
    assert not gate.orders
    data = directory(admin)
    assert len(data["suppliers"]) == 1 and len(data["models"]) == 3
    assert all(m["supplier"] == s["id"] for m in data["models"])
    assert data["defaults"] == {m["category"]: m["id"] for m in data["models"]}
    assert user.get(DIR).status_code == 403
    for path in (
        SUPPLIERS + "/save",
        SUPPLIERS + "/delete",
        DIR + "/save",
        DIR + "/catalog",
        DIR + "/test",
        DIR + "/toggle",
        DIR + "/default",
        DIR + "/delete",
    ):
        assert user.post(path, json=model(s)).status_code == 403
    assert admin.post(DIR + "/delete", json=text, headers={"X-CSRF-Token": "invalid"}).status_code == 403
    ok(admin.post(grant, json={"shared_text": True, "shared_image": False, "shared": False}))
    assert generate(user, text).status_code == 200
    assert generate(user, image).status_code == 403
    assert post(user, channel=video["id"]).status_code == 403
    assert user.get("/api/state").json()["default_channel"] is None
    ok(admin.post(grant, json={"shared_image": True, "shared": True}))
    assert generate(user, image).status_code == 200
    assert finished(user, submit(user))["channel"] == video["id"]
    entry = next(m for m in directory(admin)["models"] if m["id"] == video["id"])
    assert entry["last_success"] > 0 and entry["checked"]["catalog"] == "unlisted"
    assert "last_success" not in user.get("/api/state").text
    assert gate.orders[-1][0]["model"] == video["model"]
    assert gate.keys[SITE + "/v1/videos"] == "Bearer " + KEY
    for path in ("/api/state", "/api/my-config/state", "/my-config", "/board"):
        raw = user.get(path).text
        assert SITE not in raw and KEY not in raw and s["masked"] not in raw
    assert KEY not in admin.get("/admin").text
    for filename in ("shared-models.json", "channels.json"):
        assert KEY not in (w.settings.data / filename).read_text(encoding="utf8")
    assert not (w.settings.data / "shared-update.json").exists()
    stored = directory(admin)
    w.studio.stop()
    again = world(stock=False, users=w.users)
    assert directory(again.client("管理员")) == stored


def test_legacy_models_rotation_default_and_isolation(world):
    w = world(stock=False)
    admin, user, gate, grant = setup(w)
    w.studio.http = gate.http()
    text = add(admin, "text")
    old = ok(
        admin.post(VIDEO, json=dict(name="视频", kind="gateway", base_url=SITE, api_key=KEY, model="h3"))
    )
    ok(admin.post(VIDEO + "/" + old["id"] + "/test"))
    (first,) = directory(admin)["suppliers"]
    other = supplier(admin, "备用", key="second-key")
    assert len(directory(admin)["suppliers"]) == 2
    second = add_model(admin, other, "video", "gateway", "h3")
    assert user.get("/api/state").json()["default_channel"] == second["id"]
    ok(user.post("/api/my-config/default", json={"channel": second["id"]}))
    change(admin, "default", old)
    assert user.get("/api/state").json()["default_channel"] == second["id"]
    assert w.client("小红").get("/api/state").json()["default_channel"] == old["id"]
    assert (
        admin.post(SUPPLIERS + "/save", json={**first, "base_url": "https://other.example"}).status_code
        == 400
    )
    assert admin.post(SUPPLIERS + "/delete", json=first).status_code == 409
    ok(admin.post(SUPPLIERS + "/save", json={**first, "name": "新名称", "api_key": "updated-key"}))
    assert admin.post(DIR + "/save", json=model(first)).status_code == 409
    assert admin.post(DIR + "/toggle", json=old).status_code == 409
    before = {m["id"]: m for m in directory(admin)["models"]}
    assert "checked" not in before[old["id"]]
    assert before[second["id"]]["revision"] == second["revision"]
    assert before[text["id"]]["revision"] != text["revision"]
    ok(admin.post(grant, json={"shared_text": True}))
    assert generate(user, before[text["id"]]).status_code == 200
    assert gate.requests[-1][1]["Authorization"] == "Bearer updated-key"
    assert finished(user, submit(user, channel=old["id"]))["channel"] == old["id"]
    assert gate.keys[SITE + "/v1/videos/generations"] == "Bearer updated-key"
    assert w.studio.channels.get(second["id"])["api_key"] == "second-key"
    change(admin, "toggle", second)
    assert post(user, channel=second["id"]).status_code == 400
    disabled = next(m for m in directory(admin)["models"] if m["id"] == second["id"])
    assert not disabled["enabled"]
    assert admin.post(DIR + "/default", json=disabled).status_code == 400
    change(admin, "delete", disabled)
    ok(admin.post(SUPPLIERS + "/delete", json=other))
    assert other["id"] not in w.studio.shared_models.settings["credentials"]


def test_shared_supplier_blank_key_and_confirmed_move(world):
    w = world(stock=False)
    admin, _, gate, _ = setup(w)
    w.studio.http = gate.http()
    save_url = SUPPLIERS + "/save"
    assert admin.post(save_url, json=dict(name="新供应商", base_url=SITE, api_key="")).status_code == 400
    s = supplier(admin)
    video = add_model(admin, s, "video", "videos-json", "sample")
    image = add_model(admin, s, "image", "images", "custom-2")
    change(admin, "test", video)
    ok(admin.post(save_url, json={**s, "base_url": SITE + "/v1", "api_key": ""}))
    assert w.studio.channels.get(video["id"])["checked"]
    (s,) = directory(admin)["suppliers"]
    dest = "https://new.example/proxy/v1"
    body = {**s, "base_url": dest, "api_key": ""}
    assert admin.post(save_url, json=body).status_code == 400
    assert admin.post(save_url, json={**body, "confirm_reuse_url": SITE}).status_code == 400
    assert w.studio.channels.get(video["id"])["base_url"] == SITE
    ok(admin.post(save_url, json={**body, "confirm_reuse_url": dest}))
    data = directory(admin)
    assert all(m["masked"] == s["masked"] and m["base_url"] == dest[:-3] for m in data["models"])
    assert data["defaults"]["image"] == image["id"] and data["defaults"]["video"] == video["id"]
    current = w.studio.channels.get(video["id"])
    assert current["api_key"] == KEY and "checked" not in current
    assert current["revision"] != video["revision"]
    assert not gate.orders


def test_personal_and_shared_stores_do_not_mix(world):
    w = world(stock=False)
    admin, user, gate, grant = setup(w)
    ok(admin.post(SETTINGS, json={"allow_personal": True}))
    mine = save(user, "video", protocol="videos-json", model="mine")
    site = supplier(admin)
    assert user.post("/api/my-config/connections/save", json=model(site)).status_code == 409
    assert not admin.get("/api/my-config/state").json()["models"]["suppliers"]
    shared = add_model(admin, site, "video", "videos-json", "site")
    assert user.get("/api/state").json()["default_channel"] == mine["id"]
    assert shared["id"] != mine["id"]
    assert admin.post(DIR + "/delete", json=mine).status_code == 409


def test_shared_inflight_and_legacy_simple(world):
    w = world(stock=False)
    admin, user, gate, grant = setup(w)
    w.studio.http = gate.http()
    old = ok(
        admin.post(
            VIDEO, json=dict(name="自建", kind="simple", base_url="http://video.internal", api_key=KEY)
        )
    )
    (s,) = directory(admin)["suppliers"]
    edited = change(
        admin,
        "save",
        {**model(s, "video", "simple", ""), "id": old["id"], "name": "私有部署", "revision": old["revision"]},
    )
    assert edited["id"] == old["id"]
    assert admin.post(DIR + "/save", json=model(s, "text", "chat", "custom-1")).status_code == 400
    other = supplier(admin)
    current = add_model(admin, other, "video", "gateway", "h3")
    release = threading.Event()
    w.studio.http.sleep = lambda _: release.wait(8)
    try:
        jid = submit(user, channel=current["id"])
        until(lambda: w.studio.jobs[jid].remote)
        assert admin.post(SUPPLIERS + "/save", json={**other, "api_key": "changed-key"}).status_code == 409
        assert admin.post(SUPPLIERS + "/save", json={**other, "base_url": SITE + "/new", "api_key": ""}).status_code == 409
        assert admin.post(DIR + "/delete", json=current).status_code == 409
        assert admin.post(DIR + "/toggle", json=current).status_code == 409
        assert w.studio.channels.get(current["id"])["api_key"] == KEY
    finally:
        release.set()
    assert finished(user, jid)["channel"] == current["id"]


def test_recover_interrupted_supplier_update(world, monkeypatch):
    w = world(stock=False)
    admin, _, _, _ = setup(w)
    s = supplier(admin)
    add_model(admin, s, "text", "chat", "custom-1")
    video = add_model(admin, s, "video", "videos-json", "sample")
    store = w.studio.shared_models

    def interrupt(payload):
        raise OSError("interrupted")

    monkeypatch.setattr(store, "_finish", interrupt)
    assert admin.post(SUPPLIERS + "/save", json={**s, "api_key": "replacement-key"}).status_code == 500
    assert "replacement-key" not in store.pending.read_text(encoding="utf8")
    assert admin.get(DIR).status_code == 503
    w.studio.stop()
    restored = world(stock=False, users=w.users)
    assert restored.studio.channels.get(video["id"])["api_key"] == "replacement-key"
    assert restored.studio.shared_models.settings["credentials"][s["id"]] == "replacement-key"
    assert not store.pending.exists()


def test_old_video_form_does_not_rotate_other_models(world):
    w = world(stock=False)
    admin, user, gate, grant = setup(w)
    w.studio.http = gate.http()
    video = ok(
        admin.post(VIDEO, json=dict(name="视频", kind="gateway", base_url=SITE, api_key=KEY, model="h3"))
    )
    (vendor,) = directory(admin)["suppliers"]
    text = add_model(admin, vendor, "text", "chat", "custom-1")
    image = add_model(admin, vendor, "image", "images-multi", "custom-2")
    ok(admin.post(VIDEO + "/" + video["id"], json={"api_key": "video-only-key"}))
    data = directory(admin)
    assert len(data["suppliers"]) == 2
    by_id = {item["id"]: item for item in data["models"]}
    assert by_id[video["id"]]["supplier"] != vendor["id"]
    change(admin, "default", by_id[video["id"]])
    ok(admin.post(grant, json={"shared_text": True, "shared_image": True}))
    for m in (text, image):
        assert generate(user, m).status_code == 200
        assert gate.requests[-1][1]["Authorization"] == "Bearer " + KEY
    assert w.studio.channels.get(video["id"])["api_key"] == "video-only-key"
