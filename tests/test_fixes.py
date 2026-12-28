"""扣费安全、数据保留和账号相关行为。不联网、不花钱。"""
import json
import threading
import time

import pytest

from test_gateway import FakeBackend, finished, job, post, submit, until, world  # noqa: F401  它先加好导入路径
import channels
from test_board_graph import project
from test_board_shots import shot
from test_boards import color_clip, image_card, new_board, upload, video_card
from test_channels import Gate, KEY, SITE
from test_friends import PASSWORD, USERS, login, register, url
from test_personal import CONFIG, PATH, enable_and_connect

PASSWORD_PATH = "/api/account/password"


def real(world, gate, **kw):
    """走真实协议代码的站点，带一个视频网关接口。"""
    w = world(stock=False, **kw)
    w.studio.http = gate.http()
    admin = w.client("管理员")
    r = admin.post("/api/admin/channels", json=dict(name="网关", base_url=SITE, kind="gateway", model="h3", api_key=KEY))
    assert r.status_code == 200, r.text
    return w, admin, r.json()["id"]


def test_cancel_is_refused_while_the_order_is_in_flight(world):
    """请求已经发出、任务号还没回来时，对方可能已受理：不能取消，也不能退额度。"""
    entered, go = threading.Event(), threading.Event()

    class Slow(Gate):
        def __call__(self, req, timeout=60):
            if req.get_method() == "POST" and req.full_url.endswith("/generations"):
                entered.set()
                assert go.wait(10)
            return super().__call__(req, timeout)

    gate = Slow()
    w, _, cid = real(world, gate)
    c = w.client("小明")
    jid = submit(c, channel=cid)
    assert entered.wait(10)
    assert job(c, jid)["sent"] is True
    r = c.post(f"/api/jobs/{jid}/cancel")
    assert r.status_code == 409 and "不能中断" in r.json()["error"]
    assert c.get("/api/state").json()["today"]["used"] == 1
    go.set()
    finished(c, jid)
    assert len(gate.orders) == 1


def test_refetch_takes_the_finished_video_without_a_new_order(world):
    gate = Gate(video=OSError())
    w, _, cid = real(world, gate)
    c, other = w.client("小明"), w.client("小红")
    jid = submit(c, channel=cid)
    failed = finished(c, jid, "failed")
    assert failed["refetch"] is True and "重新取片" in failed["error"]
    assert c.get("/api/state").json()["today"]["used"] == 0
    assert c.get("/api/usage").json()["items"][0]["status"] == "unknown"
    assert other.post(f"/api/jobs/{jid}/refetch").status_code == 404
    gate.video = b"\x02" * 64
    assert c.post(f"/api/jobs/{jid}/refetch").status_code == 200
    done = finished(c, jid)
    assert done["video"] and c.get(f"/api/jobs/{jid}/video").content == b"\x02" * 64
    assert len(gate.orders) == 1
    until(lambda: c.get("/api/usage").json()["items"][0]["status"] == "done")
    assert c.post(f"/api/jobs/{jid}/refetch").status_code == 409


def test_refused_orders_and_changed_channels_cannot_be_refetched(world):
    gate = Gate({"status": "failed", "error": "内容不合规"})
    w, admin, cid = real(world, gate)
    c = w.client("小明")
    refused = finished(c, submit(c, channel=cid), "failed")
    assert refused["refetch"] is False
    gate.answers = [{"status": "completed", "video_url": f"{SITE}/a.mp4"}]
    gate.video = OSError()
    lost = submit(c, channel=cid)
    assert finished(c, lost, "failed")["refetch"] is True
    assert admin.post(f"/api/admin/channels/{cid}", json={"api_key": "sk-rotated-key-9"}).status_code == 200
    assert job(c, lost)["refetch"] is False
    assert c.post(f"/api/jobs/{lost}/refetch").status_code == 409


def test_done_always_comes_with_the_video(world):
    w = world()
    c = w.client("管理员")
    for _ in range(12):
        jid = submit(c)
        assert "video" in until(lambda: (j := job(c, jid)) and j["status"] == "done" and j)


def test_no_time_estimate_before_anything_was_measured(world):
    w = world(backend=FakeBackend(hold=True))
    c = w.client("小明")
    a = submit(c)
    assert until(lambda: job(c, a))["remaining_s"] is None
    w.backend.release()
    finished(c, a)
    b = submit(c)
    until(lambda: (job(c, b) or {}).get("status") == "running")
    current = w.studio.jobs[b]
    other = w.studio._pace(current).replace(f"|{current.seconds}", "|10")
    w.studio.timings[other] = 400
    w.studio.timings.pop(w.studio._pace(current), None)
    assert job(c, b)["remaining_s"] is None          # 别的时长的耗时不拿来冒充
    w.studio.timings[w.studio._pace(current)] = 400
    assert job(c, b)["remaining_s"] > 0
    w.backend.release()


def test_shared_keys_are_encrypted_and_old_plain_files_migrate(world, tmp_path):
    w = world()
    path = w.settings.data / "channels.json"
    assert "sk-stock-0000" not in path.read_text(encoding="utf-8")
    plain = [{"id": "a1", "name": "旧接口", "base_url": SITE, "kind": "simple", "api_key": KEY, "enabled": True,
              "model": "", "auth": "bearer"}]
    path.write_text(json.dumps(plain), encoding="utf-8")
    again = channels.Channels(path, w.studio.personal.cipher)
    assert again.get("a1")["api_key"] == KEY and KEY not in path.read_text(encoding="utf-8")


def test_damaged_channel_file_is_never_overwritten(world):
    w = world()
    path = w.settings.data / "channels.json"
    path.write_text('[{"id": "a', encoding="utf-8")
    with pytest.raises(RuntimeError, match="已停止启动"):
        channels.Channels(path, w.studio.personal.cipher)
    assert path.read_text(encoding="utf-8") == '[{"id": "a'


def test_users_change_their_own_password_and_keep_their_models(world):
    w = world(stock=False)
    enable_and_connect(w)
    c = register(w)
    assert c.post(PATH, json=CONFIG).status_code == 200
    old_cookie = dict(c.cookies)
    assert c.post(PASSWORD_PATH, json={"old": "不对的密码", "new": "another-pass-1"}).status_code == 400
    assert c.post(PASSWORD_PATH, json={"old": PASSWORD, "new": "short"}).status_code == 400
    assert c.post(PASSWORD_PATH, json={"old": PASSWORD, "new": PASSWORD}).status_code == 400
    r = c.post(PASSWORD_PATH, json={"old": PASSWORD, "new": "another-pass-1"})
    assert r.status_code == 200, r.text
    stale = w.client()
    stale.cookies.update(old_cookie)
    assert stale.get("/api/state").status_code == 401                 # 别的设备要重新登录
    state = c.get("/api/state").json()                                # 这台设备换了新会话
    assert state["channels"] and state["default_channel"] == "personal"
    assert login(w, "阿花").status_code == 401 and login(w, "阿花", "another-pass-1").status_code == 200
    boss = w.client("管理员")
    assert boss.post(PASSWORD_PATH, json={"old": w.password("管理员"), "new": "another-pass-1"}).status_code == 403


def test_pictures_and_profiles_can_be_deleted_once_unused(world):
    w = world()
    c, other = w.client("小明"), w.client("小红")
    asset = upload(c)["id"]
    board = "/api/boards/" + new_board(c)
    hero = c.post("/api/library/save", json=dict(kind="character", name="船长", description="蓝外套",
                                                 refs=[asset], favorite=False)).json()
    assert c.post(board, json=project([image_card(asset)])).status_code == 200

    def delete(client, kind, ident, rev):
        return client.post("/api/library/delete", json={"kind": kind, "id": ident, "rev": rev})

    r = delete(c, "image", asset, 0)
    assert r.status_code == 409 and "画布" in r.json()["error"] and "船长" in r.json()["error"]
    assert delete(other, "character", hero["id"], hero["rev"]).status_code == 404
    assert delete(c, "character", hero["id"], hero["rev"]).status_code == 200
    saved = c.get(board).json()
    assert c.post(board, json={**saved, "cards": []}).status_code == 200
    assert delete(other, "image", asset, 0).status_code == 404
    assert delete(c, "image", asset, 0).status_code == 200
    assert c.get(f"/api/assets/{asset}").status_code == 404
    assert not list((w.settings.data / "assets").glob(asset + "*"))


def test_only_the_latest_export_of_each_board_is_kept(world, tmp_path):
    pytest.importorskip("av")
    clip = tmp_path / "clip.mp4"
    color_clip(clip, "red", frames=24, tone=False)
    w = world(backend=FakeBackend(body=clip.read_bytes()))
    c = w.client("小明")
    jid = submit(c)
    finished(c, jid)
    bid = new_board(c)
    board = "/api/boards/" + bid
    card = video_card(jid, "cccccc01")
    assert c.post(board, json=project([card], story=[card["id"]])).status_code == 200
    films = []
    for _ in range(2):
        films.append(c.post(board + "/film").json()["id"])
        until(lambda: (f := c.get(board).json()["film"]) and f["status"] == "done")
    folder = w.settings.data / "films"
    until(lambda: not (folder / f"{films[0]}.mp4").exists())
    assert c.get(f"/api/films/{films[0]}/video").status_code == 404
    assert c.get(f"/api/films/{films[1]}/video").status_code == 200
    assert c.post(board + "/delete").status_code == 200
    assert not list(folder.iterdir())


def test_batch_video_runs_a_few_at_a_time(world):
    w = world(backend=FakeBackend(hold=True))
    c = w.client("小明")
    asset = upload(c)["id"]
    board = "/api/boards/" + new_board(c)
    ids = [f"shot{i:02}" for i in range(1, 6)]
    card = image_card(asset)
    shots = [shot(i, action=i, image=card["id"], images=[card["id"]]) for i in ids]
    assert c.post(board, json=project([card], shots=shots)).status_code == 200
    cid = w.studio.channels.rows[0]["id"]
    plan = c.post(board + "/batches/preview", json=dict(operation="video", shots=ids, rev=2, fallback=cid)).json()
    assert c.post(board + "/batches/confirm", json={"id": plan["id"]}).status_code == 200

    def statuses():
        return [i["status"] for i in c.get(board + "/batches").json()["batches"][0]["items"]]

    until(lambda: statuses().count("running") == 3)
    time.sleep(0.6)
    assert statuses() == ["running"] * 3 + ["pending"] * 2 and len(w.backend.seen) == 3
    batch = c.get(board + "/batches").json()["batches"][0]
    assert batch["expires"] - time.time() > 3600         # 确认以后不再是十分钟就作废
    w.backend.release(5)
    until(lambda: statuses() == ["done"] * 5)


def test_admin_task_list_pages_past_sixty(world):
    from studio import Job
    w = world()
    boss = w.client("管理员")
    for i in range(65):
        row = Job(f"{i:024x}", "小明" if i % 2 else "小红", "x", "standard", 768, 768, 1, i + 1, status="done")
        w.studio.jobs[row.id] = row
    first = boss.get("/api/admin/jobs").json()
    assert first["pages"] == 3 and len(first["jobs"]) == 30 and first["counts"]["done"] == 65
    assert len(boss.get("/api/admin/jobs?page=3").json()["jobs"]) == 5
    assert boss.get("/api/admin/jobs?owner=小明").json()["counts"]["all"] == 32
    assert w.client("小明").get("/api/admin/jobs").status_code == 403


def test_search_own_works(world):
    w = world()
    c = w.client("小明")
    for text in ("海边的电车", "山里的火车", "海浪"):
        finished(c, submit(c, text))
    found = c.get("/api/state?page=1&q=海").json()
    assert found["gallery"]["total"] == 2 and found["gallery"]["all"] == 3
    assert {j["prompt"] for j in found["jobs"]} == {"海边的电车", "海浪"}


def test_slow_generation_does_not_take_the_shared_thread_pool(world):
    w = world()
    slots = w.app.state.ctx.slots
    slots.per_user = 0
    c = w.client("小明")
    r = c.post("/api/create/content", json={"category": "image", "prompt": "x", "id": "shared-x", "revision": "r"})
    assert r.status_code == 429 and "不会扣费" in r.json()["error"]


def test_text_is_compressed_and_videos_are_not(world):
    w = world()
    c = w.client("小明")
    r = c.get("/static/js/board.js?v=1", headers={"Accept-Encoding": "gzip"})
    assert r.headers["content-encoding"] == "gzip" and "immutable" in r.headers["cache-control"]
    assert c.get("/static/js/board.js", headers={"Accept-Encoding": "gzip"}).headers["cache-control"] == "no-cache"
    assert c.get("/", headers={"Accept-Encoding": "gzip"}).headers["content-encoding"] == "gzip"
    jid = submit(c)
    finished(c, jid)
    video = c.get(f"/api/jobs/{jid}/video", headers={"Accept-Encoding": "gzip"})
    assert "content-encoding" not in video.headers and video.headers["accept-ranges"] == "bytes"


def test_old_records_in_flight_are_not_called_unsent(world, tmp_path):
    """旧版本的记录没有 sent 字段：升级时正在提交的任务可能已经扣费，不能说成“还没提交”。"""
    folder = tmp_path / "data" / "jobs"
    folder.mkdir(parents=True)
    old = {"id": "a" * 24, "owner": "小明", "prompt": "升级前", "tier": "standard", "width": 1344, "height": 768,
           "seed": 1, "created": time.time(), "status": "running", "channel": "old-channel"}
    (folder / "a.json").write_text(json.dumps(old), encoding="utf-8")
    row = world().studio.jobs["a" * 24]
    assert row.status == "failed" and "核对服务商记录" in row.error
