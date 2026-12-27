"""自由画布的版本兼容、输入解析、账号权限和主动执行。"""
import json
import pytest

from test_gateway import world, finished, submit  # noqa: F401
from test_boards import image_card, video_card, save as old_save, new_board, upload
from test_library import SAVE
from test_providers import ready, save


def node(ident, kind="text", **kw):
    return {"id": ident, "type": kind, "x": 10, "y": 20, "from": None, "text": "清晨", **kw}


def project(cards, **kw):
    return {"rev": 1, "schema": 2, "links": [], "settings": {}, "cast": [], "story": [], "cards": cards,
            "name": "春天", **kw}


def test_legacy_board_roundtrip_and_old_client_guard(world):
    w = world()
    user = w.client("小明")
    target = new_board(user)
    path = "/api/boards/" + target
    job = submit(user)
    finished(user, job)
    cards = [image_card(upload(user)["id"]), video_card(job, "video01", x=120, y=-42, **{"from": "aaaaaa01"})]
    assert old_save(user, target, cards, ["video01"]).status_code == 200
    before = user.get(path).json()
    assert before["links"] == [] and before["settings"] == {} and before["cards"] == cards
    before["cards"].append(node("text01"))
    before["links"] = [["text01", "aaaaaa01"]]
    assert user.post(path, json=before).status_code == 200
    assert old_save(user, target, cards, rev=3).status_code == 409
    after = user.get(path).json()
    assert after["cards"] == before["cards"] and after["story"] == ["video01"]
    assert user.post(path, json=before).status_code == 409
    assert user.post("/api/jobs/" + job + "/delete").status_code == 200
    assert user.get(path).json()["links"] == before["links"]


def test_graph_owner_version_order_branch_and_snapshot(world):
    w = world()
    gate, a = ready(w)
    b = w.client("小红")
    model = save(a, "image", protocol="images-multi")
    path = "/api/boards/" + new_board(a)
    cards = [node("text01"), node("maker1", "generate", config={"style": "水彩", "imageModel": model["id"]})]
    ids = []
    for kind, name in (("character", "白猫"), ("scene", "花园")):
        aid = upload(a)["id"]
        ids.append(aid)
        item = a.post(SAVE, json={"kind": kind, "name": name, "description": name + "设定",
                                  "refs": [aid], "favorite": False}).json()
        cards.append(node(kind + "1", kind, profile=item["id"], profile_rev=1, group="group01"))
        assert a.post(SAVE, json={**item, "description": "更新"}).status_code == 200
    graph = project(cards, settings={"style": "油画", "ratio": "1:1", "negative": "水印", "prompt": "特写"},
                    cast=["scene1"], links=[["text01", "maker1"], ["character1", "maker1"], ["scene1", "maker1"]])
    assert a.post(path, json=graph).status_code == 200
    assert b.post("/api/boards/" + new_board(b), json=graph).status_code == 404
    plan = {"operation": "image", "rev": 2, "node": "maker1", "draft": "花开"}
    reply = a.post(path + "/plan", json=plan).json()
    assert reply["sources"] == ids[::-1]
    for text in ("白猫设定", "花园设定", "水彩", "构图比例 1:1", "清晨", "花开", "水印", "特写"):
        assert text in reply["prompt"]
    assert "油画" not in reply["prompt"] and "更新" not in reply["prompt"]
    assert len(reply["nodes"]) == 3
    assert not gate.requests and not gate.orders
    assert b.post(path + "/plan", json=plan).status_code == 404
    assert a.post(path + "/render", json={**plan, "id": "wrong"}).status_code == 409
    run = {**plan, "id": model["id"], "revision": model["revision"]}
    result = a.post(path + "/render", json=run)
    assert result.status_code == 200, result.text
    asset = result.json()["asset"]
    assert asset["sources"] == ids[::-1] and len(gate.requests) == 1
    raw = json.loads((w.settings.data / "assets" / (asset["id"] + ".json")).read_text(encoding="utf8"))
    assert raw["board_input"]["revision"] == 2 and "api_key" not in str(raw)
    updated = a.get(path).json()
    updated["settings"]["style"] = "素描"
    updated["cards"].append(image_card(asset["id"], "result01", **{"from": "maker1"}))
    assert a.post(path, json=updated).status_code == 200
    assert a.post(path + "/render", json=run).status_code == 409
    assert len(gate.requests) == 1
    w.studio.stop()
    after = world(users=w.users).client("小明").get(path).json()
    assert after["cast"] == ["scene1"] and after["profiles"]["character1"]["description"] == "白猫设定"
    assert after["cards"][-1]["from"] == "maker1" and after["links"] == graph["links"]


def test_invalid_graph_never_orders(world):
    gate, a = ready(world())
    path = "/api/boards/" + new_board(a)
    image = upload(a)["id"]
    cards = [node("text01"), node("maker1", "generate"), image_card(image, "first01"),
             image_card(image, "second1", **{"from": "first01"})]
    for edges in [[["text01", "maker1"]] * 2, [["first01", "first01"]], [["second1", "first01"]],
                  [["maker1", "text01"]], [["text01", "missing"]], [["text01", "text01"]], ["oops"]]:
        assert a.post(path, json=project(cards, links=edges)).status_code == 400
    assert a.post(path, json=project(cards, cast=["first01"])).status_code == 400
    assert a.post(path, json=project(cards, settings={"ratio": "bad"})).status_code == 400
    assert a.post(path, json=project(cards, settings={"api_key": "private"})).status_code == 400
    assert a.post(path, json=project(cards, links=[["text01", "first01"]])).status_code == 200
    assert not gate.orders and not gate.requests
