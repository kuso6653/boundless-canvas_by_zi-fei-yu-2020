"""共享模型、权限、账本与批量预留，使用本地模拟服务商。"""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from test_gateway import world, until, finished, submit  # noqa
from test_providers import Provider, Reply, KEY, SITE, PATH, CREATE, config, ready, save, generate, SETTINGS
from test_board_graph import project
from test_boards import new_board
from test_board_shots import shot
from test_screenplay import ok, act, preview, wait

API = "/api/admin/shared-models"


def setup(w):
    admin = w.client("管理员")
    c = w.client("小明")
    gate = Provider()
    w.studio.personal_http = gate.http()
    uid = next(row["id"] for row in ok(admin.get("/api/admin/users"))["users"] if row["name"] == "小明")
    return admin, c, gate, "/api/admin/users/" + uid


def add(admin, kind, **extras):
    state = ok(admin.post(API + "/save", json=config(kind, **extras)))
    return next(m for m in state["models"] if m["id"] == state["defaults"][kind])


def usage(c, query=""):
    return ok(c.get("/api/usage"+query))


def test_shared_grants_default_and_isolation(world):
    w = world(stock=False)
    admin, c, gate, url = setup(w)
    assert c.get(API).status_code == 403 and c.get("/admin/models").status_code == 303
    assert c.post(API+"/save", json=config("text")).status_code == 403
    assert c.get("/api/usage?everyone=true").status_code == 403
    text = add(admin, "text", name="文案")
    image = add(admin, "image", protocol="images-multi", tools="cutout")
    assert KEY not in admin.get(API).text
    assert KEY not in (w.settings.data / "shared-models.json").read_text()
    assert generate(c,text).status_code == 403
    ok(admin.post(url, json={"shared_image": True, "shared": False}))
    state = ok(c.get("/api/state"))
    assert not state["access"]["personal"]
    assert state["models"]["defaults"] == {"image":image["id"]}
    for path in ("/api/state",PATH,"/my-config","/board"):
        response = c.get(path)
        assert SITE not in response.text and KEY not in response.text and text["id"] not in response.text
    assert generate(c,text).status_code == 403
    assert c.post(PATH+"/save",json=config("text")).status_code == 403
    assert generate(c,image).status_code == 200
    ok(admin.post(url, json={"shared_text": True}))
    second = add(admin,"text",name="备用")
    ok(c.post(PATH+"/default",json={"id":text["id"],"revision":text["revision"]}))
    assert ok(c.get(PATH))["defaults"]["text"] == text["id"]
    assert generate(c,text).status_code == 200
    assert generate(w.client("小红"),image).status_code == 403
    assert not usage(w.client("小红"))["items"]
    assert len(usage(admin,"?everyone=true&owner=小明")["items"]) == 2
    ok(admin.post(API+"/toggle",json=text))
    assert generate(c,text).status_code == 409
    assert "text" not in ok(c.get(PATH))["defaults"]
    ok(admin.post(API+"/delete",json=second))
    w.studio.stop()
    after = world(stock=False, users=w.users).client("小明")
    assert ok(after.get("/api/state"))["models"]["defaults"]["image"] == image["id"]
    assert usage(after)["count"] == 2


def test_usage_single_concurrent_key_caps_and_reconciliation(world):
    w = world(stock=False)
    admin, c, gate, url = setup(w)
    text = add(admin,"text",price="0.50",currency="USD")
    ok(admin.post(url,json={"shared_text":True,"text_daily":1,"budget_usd":1}))
    block, started = threading.Event(), threading.Event()
    class Slow(Provider):
        def __call__(self, req, timeout=60):
            started.set()
            assert block.wait(5)
            return Reply(200, {"choices":[{"message":{"content":"好"}}],"usage":{"total_tokens":123}})
    w.studio.personal_http = Slow().http()
    data = {**text,"prompt":"只在请求中出现的私有内容"}
    header = {"Idempotency-Key":"ticket-001"}
    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(c.post,CREATE,json=data,headers=header)
        try:
            assert started.wait(3)
            assert c.post(CREATE,json=data,headers=header).status_code == 409
            assert generate(c,text).status_code == 429
            assert usage(c)["items"][0]["status"] == "running"
        finally:
            block.set()
        assert future.result().status_code == 200
    report = usage(c)
    item, = report["items"]
    assert item["estimate"] == 500000 and item["actual"] is None and item["tokens"] == 123
    assert all(s not in str(report) for s in [data["prompt"],KEY,SITE])
    path = "/api/usage/" + item["id"] + "/reconcile"
    actual = {"actual":"0.65","currency":"USD","result":"done"}
    assert c.post(path,json=actual).status_code == 403
    ok(admin.post(path,json=actual))
    assert admin.post(path,json=actual).status_code == 409
    assert usage(c)["totals"][0]["actual"] == 650000
    ok(admin.post(url,json={"text_daily":None}))
    assert generate(c,text).status_code == 429
    assert usage(c)["count"] == 1


def test_batch_reservation_no_partial_charge_and_revision(world):
    w = world(stock=False)
    admin,c,gate,url = setup(w)
    ok(admin.post(url,json={"shared_image":True,"image_daily":1}))
    image = add(admin,"image",price="0.08")
    path = "/api/boards/"+new_board(c)
    ids = ["shot01","shot02"]
    ok(c.post(path,json=project([],shots=[shot(i,action="森林") for i in ids])))
    plan = preview(c,path,"image",image,ids)
    assert plan["known"] == {"共享接口 · CNY":160000}
    assert plan["unknown"] == 0
    assert c.post(path+"/batches/confirm",json={"id":plan["id"]}).status_code == 429
    assert not usage(c)["items"] and not gate.requests
    ok(admin.post(url,json={"image_daily":2}))
    image = add(admin,"image",id=image["id"],revision=image["revision"],price="0.1",api_key="")
    assert c.post(path+"/batches/confirm",json={"id":plan["id"]}).status_code == 409
    p = preview(c,path,"image",image,ids)
    act(c,path,"confirm",p)
    act(c,path,"confirm",p)
    wait(c,path,p,["done","done"])
    assert len(gate.requests)==2 and usage(c)["totals"][0]["estimate"] == 200000
    assert generate(c,image).status_code == 429
    assert not usage(c,"?status=reserved")["items"]


def test_unknown_refused_personal_exemption_and_video(world):
    w = world(stock=False)
    a,c,gate,url = setup(w)
    ok(a.post(url,json={"shared_text":True,"budget_cny":1}))
    text = add(a,"text")
    assert generate(c,text).status_code == 409 and not gate.requests
    ok(a.post(url,json={"budget_cny":None}))
    class Broken(Provider):
        def __call__(self, req, timeout=60):
            raise TimeoutError()
    w.studio.personal_http = Broken().http()
    assert generate(c,text).status_code == 502
    unknown = usage(c)["items"][0]
    assert unknown["status"] == "unknown"
    ok(a.post("/api/usage/"+unknown["id"]+"/reconcile", json={"actual":"0","currency":"CNY","result":"failed"}))
    assert not usage(c)["totals"]
    gate,c = ready(w)
    ok(a.post(url,json={"count_personal":False,"video_daily":0,"text_daily":0,"daily":1}))
    assert generate(c,save(c,"text",price="0.1")).status_code == 200
    video = save(c,"video",price="0.08")
    jid = submit(c,channel=video["id"],seconds="10")
    finished(c,jid)
    until(lambda: usage(c,"?category=video")["items"][0]["status"]=="done")
    item, = usage(c,"?category=video")["items"]
    assert item["quantity"] == 10 and item["estimate"] == 800000 and not item["counted"]
    assert c.get("/api/state").json()["today"]["used"] == 0
    assert generate(c,text).status_code == 429


@pytest.mark.parametrize("field,value",[("text_daily",-1),("image_daily",True),("count_personal",1),("budget_usd",1.5)])
def test_bad_limits(world,field,value):
    admin,_,_,url = setup(world(stock=False))
    assert admin.post(url,json={field:value}).status_code == 400


def test_waiting_shot_reserves_and_releases_daily_quota(world, monkeypatch):
    from test_gateway import post
    import shot_batches
    w = world()
    a, c, gate, url = setup(w)
    ok(a.post(url, json={"daily":1, "video_daily":5}))
    path = "/api/boards/" + new_board(c)
    ok(c.post(path,json=project([],shots=[shot("shot01"),shot("shot02",action="停靠")])))
    monkeypatch.setattr(shot_batches, "TTL", 60)
    cid = w.studio.channels.rows[0]["id"]
    for action in ("cancel","expire"):
        p = preview(c,path,"video",{"id":cid},["shot02"],tails=["shot02"])
        act(c,path,"confirm",p)
        assert len(usage(c, "?status=reserved")["items"]) == 1
        assert post(c,channel=cid).status_code == 429
        if action == "cancel":
            act(c,path,"cancel",p)
        else:
            ledger = w.app.state.batches
            ledger.rows[p["id"]]["expires"] = 0
            with w.studio.usage.db(True) as db:
                db.execute("UPDATE deadlines SET expires=0 WHERE batch=?", (p["id"],))
        assert not usage(c, "?status=reserved")["items"]
        wait(c,path,p,["cancelled"])
    assert finished(c,submit(c,channel=cid))["status"] == "done"


def test_shared_script_assistant_and_vision_grant(world):
    import json
    from test_screenplay import Scripted
    w = world(stock=False)
    a, c, _, url = setup(w)
    gate = Scripted()
    w.studio.personal_http = gate.http()
    row = add(a, "text", tools="vision", price="0.025")
    ok(a.post(url,json={"shared_text":True, "text_daily":2}))
    args = {"id":row["id"], "revision":row["revision"]}
    assert c.post("/api/create/assist",data={**args,"task":"polish","prompt":"黄昏"}).status_code == 200
    path = "/api/boards/" + new_board(c) + "/script"
    gate.answer = json.dumps({"story":"旅人走过一条小路"})
    body = {**args, "stage":"story", "seconds":5, "idea":"旅人"}
    assert ok(c.post(path,json=body))["story"] == "旅人走过一条小路"
    assert c.post(path,json=body).status_code == 429
    assert usage(c)["totals"][0]["estimate"] == 50000
    ok(a.post(url,json={"shared_text":False}))
    assert c.post(path,json=body).status_code == 403


def test_shared_video_reservation_per_second_and_mixed_currencies(world):
    w = world(stock=False)
    a, c, gate, url = setup(w)
    w.studio.http = gate.http()
    cid = ok(a.post("/api/admin/channels",json={"name":"共享视频", "base_url":SITE, "kind":"gateway",
                "model":"h3", "api_key":KEY, "currency":"CNY", "price":"0.08"}))["id"]
    ok(a.post(url,json={"shared_text":True,"budget_cny":1,"budget_usd":1}))
    text = add(a,"text",currency="USD",price="0.8")
    ok(generate(c,text))
    jid = submit(c,channel=cid,seconds="10")
    finished(c,jid)
    until(lambda: usage(c,"?category=video")["items"][0]["status"] == "done")
    assert {r["currency"]:r["estimate"] for r in usage(c)["totals"]} == {"USD":800000,"CNY":800000}
    from test_gateway import post
    assert post(c,channel=cid,seconds="5").status_code == 429
    assert len(gate.orders)==1
