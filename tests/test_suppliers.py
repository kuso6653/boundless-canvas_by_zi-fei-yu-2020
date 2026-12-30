"""个人供应商、旧 MiniMax 配置和统一模型编辑器，所有请求均由内存服务响应。"""
import threading

from test_gateway import world, finished, submit, until  # noqa: F401
from test_personal import CONFIG, enable_and_connect
from test_providers import KEY, SITE, PATH, SETTINGS, ready, generate, save

ROOT = "/api/my-config"
SAVE = ROOT + "/suppliers/save"
DELETE = ROOT + "/suppliers/delete"
GROK = "grok-imagine-video-1.5"


def editor(client):
    response = client.get(ROOT + "/state")
    assert response.status_code == 200 and KEY not in response.text
    return response.json()["models"]


def vendor(client, name="工作室", key=KEY):
    response = client.post(SAVE, json=dict(name=name, api_key=key, base_url=SITE + "/v1"))
    assert response.status_code == 200, response.text
    return next(s for s in editor(client)["suppliers"] if s["id"] == response.json()["id"])


def model(s, category="video", protocol="videos-json", mid=GROK):
    return dict(supplier_id=s["id"], supplier_revision=s["revision"], name=mid, model=mid,
                category=category, protocol=protocol)


def add(client, body):
    response = client.post(PATH + "/save", json=body)
    assert response.status_code == 200, response.text
    data = editor(client)
    return next(m for m in data["models"] if m["id"] == data["defaults"][body["category"]])


def test_suppliers_multiple_models_accounts_and_restart(world):
    w = world(stock=False)
    gate, a = ready(w)
    s = vendor(a)
    assert s["base_url"] == SITE and not editor(a)["models"]
    body = model(s)
    assert GROK not in a.post(ROOT + "/catalog", json=body).json()["models"]
    assert not gate.orders
    first = add(a, body)
    assert a.post(PATH + "/save", json={**body, "name": "别名"}).status_code == 400
    text = add(a, model(s, "text", "chat", "custom-1"))
    image = add(a, model(s, "image", "images", "custom-1"))
    assert len(w.studio.personal.rows["小明"]["credentials"]) == 1
    assert generate(a, text).status_code == generate(a, image).status_code == 200
    second = add(a, model(vendor(a, "备用", "other-key")))
    assert a.post(PATH + "/default", json=first).status_code == 200
    public = a.get("/api/state").json()
    assert public["default_channel"] == first["id"]
    assert len({m["name"] for m in public["channels"]}) == 2
    assert SITE not in str(public) and "other-key" not in str(public)
    assert finished(a, submit(a))["channel"] == first["id"]
    assert gate.orders[-1][0]["model"] == GROK and gate.keys[SITE + "/v1/videos"] == "Bearer " + KEY
    assert finished(a, submit(a, channel=second["id"]))["channel"] == second["id"]
    assert gate.keys[SITE + "/v1/videos"] == "Bearer other-key"
    assert KEY not in (w.settings.data / "personal-channels.json").read_text()
    data = editor(a)
    w.studio.stop()
    restored = world(stock=False, users=w.users)
    assert editor(restored.client("小明")) == data


def test_edit_supplier_address_keeps_key_and_updates_models(world):
    w = world(stock=False)
    gate, a = ready(w)
    assert a.post(SAVE, json=dict(name="新账号", base_url=SITE, api_key="")).status_code == 400
    s = vendor(a)
    text = add(a, model(s, "text", "chat", "custom-1"))
    add(a, model(s))
    assert a.post(SAVE, json={**s, "base_url": SITE + "/v1/", "api_key": ""}).status_code == 200
    data = editor(a)
    assert data["models"][0]["revision"] == text["revision"]
    s, = data["suppliers"]
    assert a.post(SAVE, json={**s, "base_url": SITE + "/proxy/v1", "api_key": ""}).status_code == 200
    data = editor(a)
    assert all(m["base_url"] == SITE + "/proxy" and m["masked"] == s["masked"] for m in data["models"])
    assert generate(a, text).status_code == 409
    current = next(m for m in data["models"] if m["id"] == text["id"])
    assert generate(a, current).status_code == 200
    url, headers, _ = gate.requests[-1]
    assert url == SITE + "/proxy/v1/chat/completions" and headers["Authorization"] == "Bearer " + KEY


def test_supplier_security_access_and_deletion(world):
    w = world(stock=False)
    gate, a = ready(w)
    b = w.client("小红")
    s = vendor(a)
    assert not editor(b)["suppliers"]
    for path in (SAVE, DELETE):
        assert b.post(path, json=s).status_code == 409
    for path in (ROOT + "/catalog", PATH + "/save"):
        assert b.post(path, json=model(s)).status_code == 409
    assert not gate.requests
    assert a.post(SAVE, json={**s, "base_url": "https://other.example"}).status_code == 400
    assert a.post(SAVE, json={**s, "name": "改名"}).status_code == 200
    assert a.post(PATH + "/save", json=model(s)).status_code == 409
    s, = editor(a)["suppliers"]
    m = add(a, {**model(s), "base_url": "https://other.example", "api_key": "different"})
    assert m["base_url"] == SITE and m["masked"] == s["masked"]
    assert a.post(DELETE, json=s).status_code == 409
    admin = w.client("管理员")
    assert admin.post(SETTINGS, json={"allow_personal": False}).status_code == 200
    assert editor(a) is None
    for path in (SAVE, DELETE, ROOT + "/catalog", PATH + "/save"):
        assert a.post(path, json=model(s)).status_code == 403
    assert admin.post(SETTINGS, json={"allow_personal": True}).status_code == 200
    assert a.post(PATH + "/delete", json={**m, **model(s)}).status_code == 200
    assert a.get(ROOT + "/state").json()["needs_choice"]
    assert a.post(DELETE, json=s).status_code == 200
    assert not editor(a)["suppliers"] and not w.studio.personal.rows["小明"]["credentials"]


def test_legacy_default_and_capabilities(world):
    w = world(stock=False)
    gate = enable_and_connect(w)
    a = w.client("小明")
    assert a.post(ROOT, json=CONFIG).status_code == 200
    data = editor(a)
    old, = data["models"]
    s, = data["suppliers"]
    assert old["model"] == CONFIG["model"] and old["id"] == data["defaults"]["video"] == "personal"
    assert old["supplier"] == s["id"] and old["protocol"] == "gateway"
    second = add(a, model(s))
    assert a.post(PATH + "/default", json=old).status_code == 200
    assert finished(a, submit(a))["channel"] == "personal"
    assert gate.orders[-1][0]["model"] == CONFIG["model"]
    assert a.post(SAVE, json={**s, "name": "视频站", "api_key": "rotated-key"}).status_code == 200
    assert a.post(PATH + "/default", json=second).status_code == 409
    public = a.get("/api/state").json()
    legacy = next(m for m in public["channels"] if m["id"] == "personal")
    assert legacy["max_s"] == 15 and legacy["resolutions"] == ["768p", "1080p"]
    assert finished(a, submit(a))["channel"] == "personal"
    assert gate.keys[SITE + "/v1/videos/generations"] == "Bearer rotated-key"
    now = next(m for m in editor(a)["models"] if m["id"] == "personal")
    assert a.post(PATH + "/delete", json=now).status_code == 200
    assert editor(a)["defaults"]["video"] is None
    assert [m["id"] for m in editor(a)["models"]] == [second["id"]]


def test_inflight_protection_and_moving_existing_model(world):
    w = world(stock=False)
    _, a = ready(w)
    old = save(a, "video")
    original, = editor(a)["suppliers"]
    other = vendor(a)
    changes = {**model(other, "video", "gateway", "h3"), "id": old["id"], "revision": old["revision"]}
    release = threading.Event()
    w.studio.personal_http.sleep = lambda _: release.wait(6)
    try:
        jid = submit(a)
        until(lambda: w.studio.jobs[jid].remote)
        assert a.post(SAVE, json={**original, "api_key": "rotated-key"}).status_code == 409
        assert a.post(SAVE, json={**original, "base_url": SITE + "/proxy", "api_key": ""}).status_code == 409
        assert a.post(PATH + "/save", json=changes).status_code == 409
    finally:
        release.set()
    assert finished(a, jid)["channel"] == old["id"]
    moved = add(a, changes)
    assert moved["supplier"] == other["id"] and moved["id"] == old["id"]
    assert a.post(DELETE, json=original).status_code == 200


def test_legacy_same_credentials_grouped_without_merging_separate_accounts(world):
    w = world(stock=False)
    _, a = ready(w)
    text = save(a, "text")
    image = save(a, "image")
    extra = save(a, "text", name="另一个账号", api_key="other-key")
    enable_and_connect(w)
    assert a.post(ROOT, json=CONFIG).status_code == 200
    data = editor(a)
    assert len(data["suppliers"]) == 2
    grouped = {m["id"]: m["supplier"] for m in data["models"]}
    assert grouped["personal"] == grouped[text["id"]] == grouped[image["id"]] != grouped[extra["id"]]
    s = next(s for s in data["suppliers"] if s["id"] == grouped["personal"])
    assert a.post(SAVE, json={**s, "name": "主站"}).status_code == 200
    assert len(w.studio.personal.rows["小明"]["credentials"]) == 2
    assert a.get("/api/state").json()["channels"][0]["name"] == "主站 · minimax-h3"
    assert finished(a, submit(a))["channel"] == "personal"
