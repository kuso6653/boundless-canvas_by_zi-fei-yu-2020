"""参考图的测试。用法：python -m pytest tests/test_refs.py -q"""
import io
import json

import pytest
from PIL import Image

from test_gateway import FakeBackend, PIC, finished, g, job, picture, world  # noqa: F401  world 是夹具
from test_gateway import submit as plain

def post(c, refs, prompt="参考图1 里的人转过身", **data):
    files = [("image", ("a.jpg", PIC))] + [("ref", (f"r{i}.jpg", r)) for i, r in enumerate(refs)]
    return c.post("/api/jobs", data={"prompt": prompt, "tier": "standard", **data}, files=files)


def submit(c, refs, **data):
    r = post(c, refs, **data)
    assert r.status_code == 202, r.text
    return r.json()["id"]


def colour(data):
    return Image.open(io.BytesIO(data)).convert("RGB").getpixel((5, 5))


def solid(rgb, size=(300, 400)):
    buf = io.BytesIO()
    Image.new("RGB", size, rgb).save(buf, "PNG")
    return buf.getvalue()


def test_refs_reach_the_card_in_order_and_go_away_with_the_work(world):
    w = world()
    c = w.client("小明")
    made = submit(c, [solid((250, 0, 0), (4000, 2000)), solid((0, 0, 250))])
    assert finished(c, made)["refs"] == 2
    paths = w.backend.seen[0]["refs"]
    first, second = (Image.open(p) for p in paths)
    assert first.size == (1536, 768) and second.size == (300, 400)
    assert first.convert("RGB").getpixel((9, 9))[0] > 240 and second.convert("RGB").getpixel((9, 9))[2] > 240
    assert colour(c.get(f"/api/jobs/{made}/ref/1").content)[0] > 240
    assert colour(c.get(f"/api/jobs/{made}/ref/2").content)[2] > 240
    assert c.post(f"/api/jobs/{made}/delete").status_code == 200
    assert not any(p.exists() for p in paths)


def test_other_people_cannot_open_refs(world):
    w = world()
    c = w.client("小明")
    made = submit(c, [PIC])
    assert w.client("小红").get(f"/api/jobs/{made}/ref/1").status_code == 404
    assert w.client().get(f"/api/jobs/{made}/ref/1").status_code == 401
    for n in ("0", "2", "-1", "x"):
        assert c.get(f"/api/jobs/{made}/ref/{n}").status_code in (400, 404, 422), n


def test_none_or_too_many_or_broken(world):
    w = world()
    c = w.client("小明")
    none = plain(c)
    assert finished(c, none)["refs"] == 0 and w.backend.seen[0]["refs"] == []
    limit = c.get("/api/state").json()["limits"]["refs"]
    assert limit == 8
    assert finished(c, submit(c, [PIC] * limit))["refs"] == limit
    assert post(c, [PIC] * (limit + 1)).status_code == 400
    r = post(c, [PIC, b"not a picture"])
    assert r.status_code == 400 and r.json()["error"].startswith("参考图 2：")
    assert post(c, [picture(60, 60)]).status_code == 400
    assert c.post("/api/jobs", data={"prompt": "x", "tier": "standard", "ref": "字"}, files={"image": ("a.jpg", PIC)}).status_code == 400
    names = {p.name.split(".")[0] for p in (w.studio.dirs["images"]).iterdir()}
    assert names == set(w.studio.jobs)             # 没收下的不留文件


def test_job_saved_before_refs_existed(world, tmp_path):
    w = world(folder=tmp_path / "x")
    c = w.client("小明")
    old = plain(c)
    finished(c, old)
    w.studio.stop()
    f = tmp_path / "x" / "data" / "jobs" / f"{old}.json"
    row = json.loads(f.read_text(encoding="utf-8"))
    del row["refs"]
    f.write_text(json.dumps(row), encoding="utf-8")
    again = world(folder=tmp_path / "x", users=w.users)
    assert job(again.client("小明"), old)["refs"] == 0
