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
    assert r.status_code == 429 and "算 2 份额度，今天只剩 1 份" in r.json()["error"]
    finished(c, submit(c))
    assert "已经用完" in post(c).json()["error"]
    submit(boss, seconds="10")
    assert boss.get("/api/state").json()["today"] == {"used": 1, "limit": None}     # 不限的人看到的是真实条数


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
