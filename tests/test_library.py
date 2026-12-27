"""角色、场景、版本引用与看图权限，全部使用模拟服务商。"""
import json

import pytest

from test_gateway import world, submit, finished, PIC  # noqa: F401
from test_boards import upload, new_board
from test_providers import ready, save, SETTINGS, KEY

SAVE = "/api/library/save"
PLACE = "/api/library/board"
ASSIST = "/api/create/assist"


def items(c, **kw):
    return c.get("/api/library", params=kw).json()["items"]


@pytest.mark.parametrize("kind", ["character", "scene"])
def test_versioned_profiles_and_boards(world, kind):
    w = world()
    a, b = w.client("小明"), w.client("小红")
    ids = [upload(a)["id"], upload(a)["id"]]
    data = {"kind": kind, "name": "车站", "description": "清晨", "refs": ids, "folder": "夏日",
            "tags": ["车站", "旅行"], "favorite": True}
    row = a.post(SAVE, json=data).json()
    assert row["rev"] == 1
    assert items(a, q="旅行", folder="夏日", favorite=True) == [row]
    assert not items(b)
    assert b.post(SAVE, json=data).status_code == 404
    assert b.post(SAVE, json=row).status_code == 404
    assert b.post(PLACE, json={**row, "board": new_board(b)}).status_code == 404
    board = new_board(a)
    assert a.post(PLACE, json={**row, "board": board}).json()["added"] == 2
    assert a.post(PLACE, json={**row, "board": board}).json()["added"] == 0
    path = "/api/boards/" + board
    first = a.get(path).json()
    assert [c["asset"] for c in first["cards"]] == ids
    assert len(items(a, project=board)) == 3
    new = a.post(SAVE, json={**row, "description": "夜晚", "refs": ids[::-1]}).json()
    assert new["rev"] == 2
    assert a.post(SAVE, json=row).status_code == 409
    assert a.post(PLACE, json={**row, "board": board}).status_code == 409
    assert a.post(path, json=first).status_code == 200
    second = a.post(PLACE, json={**new, "board": ""}).json()["id"]
    assert {p["description"] for p in a.get(path).json()["profiles"].values()} == {"清晨"}
    assert len(list((w.settings.data / "assets").glob("*.json"))) == 2
    assert a.post(path + "/delete").status_code == 200
    w.studio.stop()
    restored = world(users=w.users).client("小明")
    latest = restored.get("/api/boards/" + second).json()
    assert {p["description"] for p in latest["profiles"].values()} == {"夜晚"}
    assert [c["asset"] for c in latest["cards"]] == ids[::-1]
    assert items(restored, kind=kind)[0]["rev"] == 2


def test_gallery_media_metadata(world):
    w = world()
    a = w.client("小明")
    uploaded = a.post("/api/assets?original=true", files={"image": ("ref.jpg", PIC)}).json()
    aid = uploaded["id"]
    jid = submit(a)
    finished(a, jid)
    for kind, ident in (("video", jid), ("image", aid)):
        original = items(a, kind=kind)[0]
        assert original["id"] == ident
        body = {**original, "favorite": True, "tags": ["夜景"], "folder": "资料"}
        assert a.post(SAVE, json=body).status_code == 200
        assert a.post(SAVE, json=body).status_code == 409
        assert not items(w.client("小红"), kind=kind)
    assert len(items(a, favorite=True, folder="资料")) == 2
    assert a.get("/api/pictures?favorites=true").json()["total"] == 1
    assert a.get("/api/state").json()["jobs"][0]["favorite"]
    assert a.post("/api/pictures/" + aid + "/favorite", json={"favorite": False}).status_code == 200
    assert len(items(a, q="夜景", favorite=True)) == 1
    w.studio.stop()
    restored = world(users=w.users).client("小明")
    assert items(restored, favorite=True)[0]["id"] == jid


@pytest.mark.parametrize("protocol,image_key", [("chat", "image_url"), ("responses", "input_image"),
                                                ("gemini", "inline_data"), ("messages", "base64")])
def test_vision_protocols(world, protocol, image_key):
    gate, c = ready(world())
    model = save(c, "text", protocol=protocol, tools="vision")
    aid = upload(c)["id"]
    data = {"task": "reverse", "id": model["id"], "revision": model["revision"], "asset": aid}
    assert c.post(ASSIST, data=data).json()["text"] == "远景"
    raw = gate.requests[-1][2].decode()
    assert image_key in raw and "/9j/" in raw and KEY not in raw and aid not in raw
    assert c.post(ASSIST, data={**data, "task": "polish"}).status_code == 400
    del data["asset"]
    for task in ("polish", "expand", "style", "motion", "character", "scene", "turnaround"):
        response = c.post(ASSIST, data={**data, "task": task, "prompt": "列车", "style": "水彩"})
        assert response.status_code == 200, response.text
        assert "/9j/" not in str(json.loads(gate.requests[-1][2]))
    assert len(gate.requests) == 8


def test_no_implicit_vision_or_cross_account(world):
    w = world()
    gate, c = ready(w)
    aid = upload(w.client("小红"))["id"]
    plain = save(c, "text")
    visual = save(c, "text", tools="vision", model="visual")
    def ask(row, **args):
        return c.post(ASSIST, data={"id": row["id"], "revision": row["revision"], "task": "describe", **args})
    assert ask(plain, asset=aid).status_code == 400
    assert ask(visual, asset=aid).status_code == 404
    assert ask(visual).status_code == 400
    assert ask(visual, asset=aid, job="anything").status_code == 400
    assert ask(visual, revision="stale", asset=aid).status_code == 409
    w.client("管理员").post(SETTINGS, json={"allow_personal": False})
    assert ask(visual, asset=aid).status_code == 403
    assert not gate.requests
