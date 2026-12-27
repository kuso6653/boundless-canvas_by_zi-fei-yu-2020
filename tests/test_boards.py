"""画布测试。用法同 test_gateway.py。"""
import io
import json
import sys
import time
from pathlib import Path

import pytest
from PIL import Image, ImageStat

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))
import boards as b
import gateway as g
from test_gateway import PIC, FakeBackend, World, finished, job, picture, submit, until, world  # noqa: F401


def upload(c, data=PIC):
    r = c.post("/api/assets", files={"image": ("a.jpg", data)})
    assert r.status_code == 200, r.text
    return r.json()


def new_board(c, name="画布 1"):
    r = c.post("/api/boards", json={"name": name})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def image_card(asset, i="aaaaaa01", **kw):
    return {"id": i, "type": "image", "asset": asset, "x": 0, "y": 0, "from": None, **kw}


def video_card(job_id, i, **kw):
    return {"id": i, "type": "video", "job": job_id, "x": 0, "y": 0, "from": None, **kw}


def save(c, board, cards, story=(), rev=1, name="画布 1"):
    return c.post(f"/api/boards/{board}", json={"rev": rev, "name": name, "cards": cards, "story": list(story)})


def color_clip(path, color, size=(320, 192), frames=24, tone=True, fps=24):
    """一段纯色、带固定音量声音的小视频。"""
    import av
    import numpy as np

    with av.open(str(path), "w", format="mp4") as box:
        v = box.add_stream("libx264", rate=fps)
        v.width, v.height, v.pix_fmt = *size, "yuv420p"
        a = box.add_stream("aac", rate=44100, layout="mono") if tone else None
        for _ in range(frames):
            box.mux(v.encode(av.VideoFrame.from_image(Image.new("RGB", size, color))))
        box.mux(v.encode())
        if a:
            wave = (0.3 * np.sin(np.arange(int(44100 * frames / fps)) / 20)).astype(np.float32)[None]
            for at in range(0, wave.shape[1], 1024):
                f = av.AudioFrame.from_ndarray(wave[:, at:at + 1024], format="fltp", layout="mono")
                f.sample_rate, f.pts = 44100, at
                box.mux(a.encode(f))
            box.mux(a.encode())


def near(image, color, room=12):
    return all(abs(m - c) < room for m, c in zip(ImageStat.Stat(image).mean, color))


# ---------- 素材 ----------

def test_board_page_and_apis_need_login(world):
    w = world()
    c = w.client("小明")
    asset, board = upload(c)["id"], new_board(c)
    assert c.get("/board").status_code == 200
    out = w.client()
    assert out.get("/board").headers["location"] == "/login"
    for path in ("/api/boards", f"/api/boards/{board}", f"/api/assets/{asset}", "/api/films/x/video"):
        assert out.get(path).status_code == 401, path
    del c.headers["X-CSRF-Token"]
    for path in ("/api/assets", "/api/assets/from-job", "/api/boards", f"/api/boards/{board}",
                 f"/api/boards/{board}/delete", f"/api/boards/{board}/film"):
        assert c.post(path, json={}).status_code == 403, path


def test_assets(world, monkeypatch):
    w = world()
    c, other = w.client("小明"), w.client("小红")
    a = upload(c, picture(2000, 1000))
    assert (a["width"], a["height"]) == (2000, 1000)
    size = lambda q: Image.open(io.BytesIO(c.get(f"/api/assets/{a['id']}{q}").content)).size
    assert size("") == (800, 400) and size("?full=1") == (2000, 1000)
    assert other.get(f"/api/assets/{a['id']}").status_code == 404
    assert c.post("/api/assets", files={"image": ("a.jpg", b"junk")}).status_code == 400
    assert c.post("/api/assets").status_code == 400
    assert c.post("/api/assets", data={"prompt": "x"}, files={"image": ("a.jpg", PIC)}).status_code == 400
    monkeypatch.setattr(b, "MAX_ASSETS", 1)
    assert c.post("/api/assets", files={"image": ("a.jpg", PIC)}).status_code == 429


def test_generate_from_asset(world):
    w = world()
    c, other = w.client("小明"), w.client("小红")
    a = upload(c, picture(600, 1000))["id"]
    ask = {"prompt": "抬头", "tier": "standard", "from_asset": a}
    assert other.post("/api/jobs", data=ask).status_code == 404
    r = c.post("/api/jobs", data=ask)
    assert r.status_code == 202
    j = finished(c, r.json()["id"])
    assert (j["width"], j["height"]) == (768, 1344)


def test_frame_from_video(world, tmp_path):
    pytest.importorskip("av")
    w = world()
    c, other = w.client("小明"), w.client("小红")
    one = submit(c)
    finished(c, one)
    path = w.studio.video_path(w.studio.jobs[one])
    color_clip(tmp_path / "a.mp4", "red")
    color_clip(tmp_path / "b.mp4", "blue")
    b.join_videos([tmp_path / "a.mp4", tmp_path / "b.mp4"], path)       # 前一秒红，后一秒蓝

    def take(at, client=c):
        return client.post("/api/assets/from-job", json={"job": one, "at": at})

    def look(at):
        a = take(at).json()
        return Image.open(io.BytesIO(c.get(f"/api/assets/{a['id']}?full=1").content))

    assert near(look(0.5), (255, 0, 0)) and near(look(1.5), (0, 0, 255))
    assert near(look(None), (0, 0, 255)) and near(look(999), (0, 0, 255)) and near(look(0), (255, 0, 0))
    assert look("source").size == (800, 450)
    for bad in (-1, "x", True and [], {}):
        assert take(bad).status_code == 400, bad
    assert take(None, other).status_code == 404
    path.unlink()
    assert take(None).status_code == 410


# ---------- 画布 ----------

def test_save_and_reload(world):
    w = world()
    c = w.client("小明")
    a, one, board = upload(c)["id"], submit(c), new_board(c)
    cards = [image_card(a), video_card(one, "bbbbbb01", x=400.26, y=-20, **{"from": "aaaaaa01"})]
    r = save(c, board, cards, ["bbbbbb01"], name="  海边   故事 ")
    assert r.json() == {"rev": 2}
    got = c.get(f"/api/boards/{board}").json()
    assert got["name"] == "海边 故事" and got["story"] == ["bbbbbb01"] and got["rev"] == 2
    assert got["cards"][1] == {"id": "bbbbbb01", "type": "video", "x": 400.3, "y": -20, "from": "aaaaaa01", "job": one}
    assert got["assets"] == {a: [800, 450]} and got["jobs"][0]["id"] == one
    assert save(c, board, cards).status_code == 409                     # 旧版本号：别的窗口改过
    live = c.get(f"/api/state?board={board}").json()["board"]
    assert live["rev"] == 2 and live["jobs"][0]["id"] == one and live["film"] is None
    # 重启后还在
    again = b.Boards(w.settings.data, None, w.studio)
    assert again.boards[board]["cards"] == got["cards"] and a in again.assets


def test_boards_are_private(world):
    w = world()
    ming, hong, admin = w.client("小明"), w.client("小红"), w.client("管理员")
    a, one, board = upload(ming)["id"], submit(ming), new_board(ming)
    theirs = new_board(hong)
    for other in (hong, admin):
        assert other.get(f"/api/boards/{board}").status_code == 404
        assert save(other, board, []).status_code == 404
        assert other.post(f"/api/boards/{board}/delete").status_code == 404
        assert other.get(f"/api/state?board={board}").status_code == 404
    assert save(hong, theirs, [image_card(a)]).status_code == 404       # 不能借画布看别人的图和视频
    assert save(hong, theirs, [video_card(one, "bbbbbb01")]).status_code == 404
    assert [x["id"] for x in hong.get("/api/boards").json()["boards"]] == [theirs]


def test_bad_boards(world):
    w = world()
    c = w.client("小明")
    a, one, board = upload(c)["id"], submit(c), new_board(c)
    ok = image_card(a)
    for cards in ("x", [1], [{**ok, "id": "../x"}], [{**ok, "id": 5}], [ok, ok], [{**ok, "x": "1"}], [{**ok, "x": 1e9}],
                  [{**ok, "y": True}], [{**ok, "type": "script"}], [{**ok, "asset": "nope"}], [{**ok, "asset": None}]):
        assert save(c, board, cards).status_code in (400, 404), cards
    bad = json.dumps({"rev": 1, "name": "x", "cards": [{**ok, "x": float("nan")}], "story": []})
    assert c.post(f"/api/boards/{board}", content=bad, headers={"Content-Type": "application/json"}).status_code == 400
    assert save(c, board, [], name=" ").status_code == 400 and save(c, board, [], name="长" * 41).status_code == 400
    many = [image_card(a, f"aaaaaa{i:03}") for i in range(b.MAX_CARDS + 1)]
    assert "最多" in save(c, board, many).json()["error"]
    assert save(c, board, many[:-1]).status_code == 200
    assert c.post(f"/api/boards/{board}", content=b" " * 200_000).status_code == 413
    # 断掉的来历、重复和不是视频的故事段会被清掉
    r = save(c, board, [{**ok, "from": "gone00"}, video_card(one, "bbbbbb01")], ["bbbbbb01", "bbbbbb01", "aaaaaa01", "zz", 3], rev=2)
    got = c.get(f"/api/boards/{board}").json()
    assert r.status_code == 200 and got["story"] == ["bbbbbb01"] and got["cards"][0]["from"] is None


def test_board_limit_and_delete_keeps_work(world, monkeypatch):
    w = world()
    c = w.client("小明")
    monkeypatch.setattr(b, "MAX_BOARDS", 2)
    one = submit(c)
    first, _ = new_board(c), new_board(c)
    assert c.post("/api/boards", json={"name": "x"}).status_code == 429
    save(c, first, [video_card(one, "bbbbbb01")])
    assert c.post(f"/api/boards/{first}/delete").status_code == 200
    assert c.get(f"/api/boards/{first}").status_code == 404
    finished(c, one)
    assert c.get(f"/api/jobs/{one}/video").status_code == 200


# ---------- 拼接和导出 ----------

def test_deleted_work_does_not_break_the_board(world):
    w = world()
    c = w.client("小明")
    a, b = submit(c, "1"), submit(c, "2")
    finished(c, a), finished(c, b)
    board = new_board(c)
    cards = [video_card(a, "aaaaaa01"), video_card(b, "aaaaaa02", **{"from": "aaaaaa01"})]
    assert save(c, board, cards, ["aaaaaa01", "aaaaaa02"]).status_code == 200
    assert c.post(f"/api/jobs/{a}/delete").status_code == 200
    for _ in range(2):
        full = c.get(f"/api/boards/{board}").json()
        assert [x["job"] for x in full["cards"]] == [b] and full["cards"][0]["from"] is None and full["story"] == ["aaaaaa02"]
        assert full["rev"] >= 3 and [j["id"] for j in full["jobs"]] == [b]
        # 旧窗口或撤销把删掉的带回来，存得下去，但不会放回画布
        assert save(c, board, cards, ["aaaaaa01", "aaaaaa02"], rev=full["rev"]).status_code == 200


def test_join_order_size_and_sound(tmp_path):
    av = pytest.importorskip("av")
    import numpy as np

    color_clip(tmp_path / "1.mp4", "red")
    color_clip(tmp_path / "2.mp4", "lime", size=(192, 320), tone=False)     # 竖的、没有音轨
    color_clip(tmp_path / "3.mp4", "blue", frames=36)
    seen = []
    b.join_videos([tmp_path / f"{i}.mp4" for i in (1, 2, 3)], tmp_path / "out.mp4", seen.append)
    assert seen == [1, 2, 3]
    with av.open(str(tmp_path / "out.mp4")) as box:
        frames = [f.to_image() for f in box.decode(video=0)]
    assert len(frames) == 24 + 24 + 36 and frames[0].size == (320, 192)
    assert near(frames[10], (255, 0, 0)) and near(frames[-5], (0, 0, 255))
    assert near(frames[30].crop((150, 60, 170, 130)), (0, 255, 0)) and near(frames[30].crop((0, 0, 60, 192)), (0, 0, 0))
    with av.open(str(tmp_path / "out.mp4")) as box:
        r = av.AudioResampler(format="fltp", layout="mono", rate=48000)
        wave = np.concatenate([x.to_ndarray()[0] for f in box.decode(audio=0) for x in r.resample(f)])
    loud = [float(np.abs(wave[int(48000 * s):int(48000 * (s + 0.5))]).max()) for s in (0.25, 1.25, 2.25)]
    assert abs(len(wave) / 48000 - 3.5) < 0.05 and loud[0] > 0.2 and loud[1] < 0.02 and loud[2] > 0.2, (len(wave), loud)


def test_join_mixed_frame_rates(tmp_path):
    av = pytest.importorskip("av")
    paths = [tmp_path / f"{fps}.mp4" for fps in (30, 12, 25)]
    for path, color, fps in zip(paths, ("red", "lime", "blue"), (30, 12, 25)):
        color_clip(path, color, frames=fps, fps=fps)
    b.join_videos(paths, tmp_path / "out.mp4")
    with av.open(str(tmp_path / "out.mp4")) as box:
        audio = box.streams.audio[0]
        assert abs(float(audio.duration * audio.time_base) - 3) < .05
        frames = [f.to_image() for f in box.decode(video=0)]
    assert len(frames) == 72
    for i, color in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255))):
        assert near(frames[24*i], color) and near(frames[24*i+23], color)


def test_join_uses_largest_size(tmp_path):
    av = pytest.importorskip("av")
    color_clip(tmp_path / "1.mp4", "red", size=(160, 96))
    color_clip(tmp_path / "2.mp4", "blue", size=(320, 192))
    b.join_videos([tmp_path / "1.mp4", tmp_path / "2.mp4"], tmp_path / "out.mp4")
    with av.open(str(tmp_path / "out.mp4")) as box:
        first = next(box.decode(video=0)).to_image()
    assert first.size == (320, 192) and near(first, (255, 0, 0))


def test_export(world, tmp_path):
    av = pytest.importorskip("av")
    (tmp_path / "drive").mkdir()
    w = world(backend=FakeBackend(hold=True), backup=tmp_path / "drive" / "h3")
    c, other = w.client("小明"), w.client("小红")
    ids = [submit(c, x) for x in "甲乙"]
    board = new_board(c)
    cards = [video_card(j, f"bbbbbb0{i}") for i, j in enumerate(ids)]
    save(c, board, cards, ["bbbbbb01"])
    go = lambda client=c: client.post(f"/api/boards/{board}/film")
    assert "还没做好" in go().json()["error"]
    save(c, board, cards, ["bbbbbb01", "bbbbbb00"], rev=2)
    assert "还没做好" in go().json()["error"]
    w.backend.release(2)
    for i, color in zip(ids, ("red", "blue")):
        finished(c, i)
        color_clip(w.studio.video_path(w.studio.jobs[i]), color)
    assert go(other).status_code == 404
    film = go().json()["id"]
    live = lambda: c.get(f"/api/state?board={board}").json()["board"]["film"]
    done = until(lambda: (f := live())["status"] != "running" and f)
    assert done["status"] == "done" and done["jobs"] == ids[::-1] and done["name"].endswith("画布 1.mp4")
    url = f"/api/films/{film}/video"
    with av.open(io.BytesIO(c.get(url).content)) as box:
        frames = [f.to_image() for f in box.decode(video=0)]
    assert len(frames) == 48 and near(frames[5], (0, 0, 255)) and near(frames[40], (255, 0, 0))    # 按故事顺序，乙在前
    assert c.get(url, headers={"Range": "bytes=0-9"}).status_code == 206
    assert c.get(url + "?download=1").headers["content-disposition"].startswith("attachment")
    assert other.get(url).status_code == 404
    until(lambda: any(film[:6] in p.name and p.suffix == ".mp4" for p in (tmp_path / "drive/h3").iterdir()))
    # 坏片段：报失败，不留半截文件，之后还能再导出
    w.studio.video_path(w.studio.jobs[ids[0]]).write_bytes(b"broken")
    bad = go().json()["id"]
    assert until(lambda: (f := live())["status"] != "running" and f)["status"] == "failed"
    assert c.get(f"/api/films/{bad}/video").status_code == 409 and not list(w.settings.data.glob("films/*.part"))
    color_clip(w.studio.video_path(w.studio.jobs[ids[0]]), "red")
    go()
    until(lambda: live()["status"] == "done")


def test_export_interrupted_by_restart(world):
    w = world()
    folder = w.settings.data / "films"
    (folder / "f1.json").write_text(json.dumps({"id": "f1", "owner": "小明", "board": "x", "jobs": [], "done": 0, "name": "a.mp4",
                                                "status": "running", "error": None, "created": time.time()}), encoding="utf-8")
    again = b.Boards(w.settings.data, None, w.studio)
    assert again.films["f1"]["status"] == "failed" and "重启" in again.films["f1"]["error"]


def test_export_needs_av(world, monkeypatch):
    w = world()
    c = w.client("小明")
    monkeypatch.setitem(sys.modules, "av", None)
    assert c.post(f"/api/boards/{new_board(c)}/film").status_code == 501
    one = submit(c)
    finished(c, one)
    assert c.post("/api/assets/from-job", json={"job": one, "at": None}).status_code == 501
