"""双视图、采用版本、分镜生成、跨账号和两条独立导出路径。"""
import io

import pytest

from test_gateway import world, submit, finished, until  # noqa: F401
from test_boards import new_board, image_card, upload, video_card, color_clip, near
from test_board_graph import project, node
from test_providers import save, ready, SETTINGS


def shot(key, **fields):
    return {"id": key, "name": key, "seconds": 5, **fields}


def test_shot_roundtrip_and_conflict(world):
    w = world()
    user = w.client("小明")
    path = "/api/boards/" + new_board(user)
    old = user.get(path).json()
    assert old["shots"] == []
    aid = upload(user)["id"]
    data = project([image_card(aid), node("text001")], shots=[
        shot("shot01", images=["aaaaaa01"], image="aaaaaa01", inputs=["text001"], group="开场"),
        shot("shot02", camera="平移", props="花盆", seconds=7)])
    assert user.post(path, json=data).status_code == 200
    assert user.post(path, json=old).status_code == 409
    assert user.post(path, json=project([], rev=2)).status_code == 409
    item = user.get(path).json()
    item["shots"].reverse()
    assert user.post(path, json=item).status_code == 200
    w.studio.stop()
    same = world(users=w.users).client("小明")
    after = same.get(path).json()
    assert after["shots"][0]["camera"] == "平移" and after["shots"][1]["image"] == "aaaaaa01"
    assert after["cards"] == item["cards"]
    assert same.post(path, json={**after, "shots": []}).status_code == 200
    assert same.get("/api/assets/" + aid).status_code == 200


def test_shot_rejects_invalid_candidates_and_cross_account(world):
    w = world()
    a, b = w.client("小明"), w.client("小红")
    path = "/api/boards/" + new_board(a)
    cards = [image_card(upload(a)["id"])]
    for bad in ([shot("shot01")] * 2, [shot("shot01", image="aaaaaa01")],
                [shot("shot01", videos=["aaaaaa01"])], [shot("shot01", images=["absent"])],
                [shot("shot01", inputs=[{}])], [shot("shot01", seconds=False)], [shot("shot01", seconds=61)],
                [shot("shot01", bridges={"aaaaaa01": {}})], [shot("shot01", config={"key": "no"})]):
        assert a.post(path, json=project(cards, shots=bad)).status_code == 400
    assert b.post(path, json=project(cards, shots=[])).status_code == 404
    assert b.post(path + "/plan", json={"rev": 1, "shot": "shot01", "operation": "video"}).status_code == 404


def test_shot_preview_and_explicit_run(world):
    w = world()
    gate, c = ready(w)
    image = save(c, "image", protocol="images-edit")
    movie = save(c, "video")
    before = list(gate.requests)  # 配置视频接口时会读取模型目录。
    path = "/api/boards/" + new_board(c)
    first, ref = upload(c)["id"], upload(c)["id"]
    cards = [image_card(first), image_card(ref, "ref001"), node("text001", text="黄昏")]
    row = shot("shot01", group="旅程", images=["aaaaaa01"], image="aaaaaa01", inputs=["ref001", "text001"],
               framing="中景", action="靠站", audio="鸟鸣", dialogue="到了", camera="推近",
               imagePrompt="站台", videoPrompt="停车", config={"style": "油画", "videoModel": movie["id"]})
    board = project(cards, settings={"style": "素描", "negative": "水印", "ratio": "16:9"}, shots=[row])
    assert c.post(path, json=board).status_code == 200
    args = {"rev": 2, "shot": "shot01", "operation": "image", "id": image["id"], "revision": image["revision"]}
    still = c.post(path + "/plan", json=args).json()
    assert still["sources"] == [ref] and "站台" in still["prompt"] and "鸟鸣" not in still["prompt"]
    video = {**args, "operation": "video", "id": movie["id"], "revision": movie["revision"]}
    plan = c.post(path + "/plan", json=video).json()
    assert all(word in plan["prompt"] for word in ["黄昏", "停车", "鸟鸣", "到了", "推近", "中景", "油画", "水印"])
    assert "16:9" in still["prompt"] and "16:9" not in plan["prompt"]       # 视频的画幅由首帧决定
    assert "素描" not in plan["prompt"] and plan["first"] == first
    assert c.post(path + "/shot-video", json={**video, "rev": 1}).status_code == 409
    assert c.post(path + "/shot-video", json={**video, "id": "gpu"}).status_code == 409
    assert not gate.orders and gate.requests == before
    assert c.post(path + "/render", json=args).json()["asset"]["sources"] == [ref]
    job = c.post(path + "/shot-video", json=video).json()["id"]
    assert finished(c, job)["prompt"] == plan["prompt"] and len(gate.orders) == 1
    assert len(gate.orders[0][0]["images"]) == 2
    assert c.get(path).json()["shots"][0]["video"] is None
    w.client("管理员").post(SETTINGS, json={"allow_personal": False})
    assert c.post(path + "/shot-video", json=video).status_code == 403
    assert len(gate.orders) == 1


def test_timeline_export_order_gaps_and_deleted_video(world):
    av = pytest.importorskip("av")
    w = world()
    user = w.client("小明")
    path = "/api/boards/" + new_board(user)
    ids = []
    for color in ("red", "blue"):
        jid = submit(user)
        finished(user, jid)
        color_clip(w.studio.video_path(w.studio.jobs[jid]), color)
        ids.append(jid)
    cards = [video_card(jid, f"clip0{i}") for i, jid in enumerate(ids)]
    story = ["clip00", "clip01"]
    shots = [shot("shot01", videos=["clip01"], video="clip01"), shot("shot02", videos=["clip00"])]
    data = project(cards, shots=shots, story=story)
    assert user.post(path, json=data).status_code == 200
    assert "02" in user.post(path + "/film?timeline=shots&rev=2").json()["error"]
    shots[1]["video"] = "clip00"
    assert user.post(path, json={**data, "rev": 2}).status_code == 200
    assert user.post(path + "/film?timeline=shots&rev=2").status_code == 409
    for timeline, key, expected in [("story", "film", (255, 0, 0)), ("shots", "shotFilm", (0, 0, 255))]:
        film = user.post(path + "/film?timeline=" + timeline + "&rev=3").json()["id"]
        until(lambda: user.get(path).json()[key]["status"] == "done")
        with av.open(io.BytesIO(user.get("/api/films/" + film + "/video").content)) as box:
            assert near(next(box.decode(video=0)).to_image(), expected)
    after = user.get(path).json()
    assert after["story"] == story and after["film"]["jobs"] == ids and after["shotFilm"]["jobs"] == ids[::-1]
    assert user.post("/api/jobs/" + ids[0] + "/delete").status_code == 200
    assert user.get(path).json()["shots"][1]["video"] is None
