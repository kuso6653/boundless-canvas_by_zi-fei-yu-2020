"""视频时长的测试。用法：python -m pytest tests/test_lengths.py -q"""
import json

import pytest

from test_gateway import FakeBackend, finished, g, job, post, submit, until, world  # noqa: F401  world 是夹具


def test_length_reaches_the_card_and_the_page(world):
    w = world()
    c = w.client("小明")
    plain, long = submit(c), submit(c, seconds="10")
    assert finished(c, plain)["seconds"] == 5 and finished(c, long)["seconds"] == 10
    assert [s["seconds"] for s in w.backend.seen] == [5, 10]


def test_only_two_lengths(world):
    w = world()
    c, boss = w.client("小明"), w.client("管理员")
    for x in (c, boss):
        assert x.get("/api/state").json()["limits"]["lengths"] == [5, 10]
    assert post(boss, seconds="15").status_code == 400
    for bad in ("15", "7", "0", "-5", "10.0", "", "abc", "٥", "9" * 50):
        r = post(c, seconds=bad)
        assert r.status_code == 400 and r.json()["error"] == "不能做这个时长。", bad


def test_long_ones_use_more_of_the_day(world):
    w = world(users=[{"name": "管理员", "admin": True, "daily": None}, {"name": "小明", "daily": 3}])
    c, boss = w.client("小明"), w.client("管理员")
    finished(c, submit(c, seconds="10"))
    assert c.get("/api/state").json()["today"] == {"used": 2, "limit": 3}
    r = post(c, seconds="10")
    assert r.status_code == 429 and "算 2 条，今天只剩 1 条" in r.json()["error"]
    finished(c, submit(c))
    assert "已经用完" in post(c).json()["error"]
    submit(boss, seconds="10")
    assert boss.get("/api/state").json()["today"] == {"used": 1, "limit": None}     # 不限的人看到的是真实条数


def test_estimate_grows_with_length(world):
    w = world(backend=FakeBackend(hold=True))
    c = w.client("小明")
    wide = c.get("/api/state").json()["tiers"][0]["shapes"][0]
    assert wide["seconds"] == wide["times"]["5"] == 277 and "15" not in wide["times"]
    assert wide["times"]["10"] == pytest.approx(821, rel=0.02)          # A100 80GB 实测
    a = submit(c, seconds="10")
    until(lambda: w.studio.running == a)
    b = submit(c)
    assert job(c, b)["wait_s"] > 800
    w.backend.release(2)
    finished(c, b)


def test_lengths_learn_apart_and_old_records_still_count(tmp_path):
    path, backend = tmp_path / "eta.json", FakeBackend()
    path.write_text(json.dumps({"version": 2, "backend": "fake", "scale": 1, "runs": {"1344x768@20": [[300, 13]] * 3}, "colds": []}))
    eta = g.Eta(path, backend)
    before = eta.total(1344, 768, 20, 10)
    assert eta.total(1344, 768, 20) == 300
    for _ in range(3):
        eta.learn(1344, 768, 20, 900, 25, None, 10)
    assert before != 900 and g.Eta(path, backend).total(768, 1344, 20, 10) == 900 and eta.total(1344, 768, 20) == 300


def test_job_saved_before_lengths_existed(world, tmp_path):
    w = world(folder=tmp_path / "x")
    c = w.client("小明")
    old = submit(c)
    finished(c, old)
    w.studio.stop()
    f = tmp_path / "x" / "data" / "jobs" / f"{old}.json"
    row = json.loads(f.read_text(encoding="utf-8"))
    del row["seconds"]
    f.write_text(json.dumps(row), encoding="utf-8")
    again = world(folder=tmp_path / "x", users=w.users)
    assert job(again.client("小明"), old)["seconds"] == 5


def test_measured_length_survives_restart_and_old_jobs(world, tmp_path):
    pytest.importorskip("av")
    from test_boards import color_clip

    clip = tmp_path / "short.mp4"
    color_clip(clip, "red", frames=39, tone=False)
    folder = tmp_path / "studio"
    w = world(folder=folder, backend=FakeBackend(body=clip.read_bytes()))
    c = w.client("小明")
    key = submit(c, seconds="10")
    result = finished(c, key)
    assert result["actual_seconds"] == pytest.approx(39 / 24)
    assert result["seconds"] == 10
    w.studio.stop()
    path = folder / "data" / "jobs" / f"{key}.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record.pop("actual_seconds") == result["actual_seconds"]
    path.write_text(json.dumps(record), encoding="utf-8")
    again = world(folder=folder, users=w.users)
    restored = job(again.client("小明"), key)
    assert restored["seconds"] == 10 and restored["actual_seconds"] == result["actual_seconds"]


def test_mock_makes_the_length_asked(tmp_path):
    av = pytest.importorskip("av")
    from PIL import Image
    Image.new("RGB", (160, 96), "red").save(tmp_path / "a.png")
    g.mock_video(tmp_path / "a.png", 160, 96, tmp_path / "a.mp4", False, 10)
    with av.open(str(tmp_path / "a.mp4")) as box:
        assert box.streams.video[0].frames == 243
