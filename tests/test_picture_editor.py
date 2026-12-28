"""验证编辑请求与像素语义。只连接内存服务商。"""
import base64
import json
from email.parser import BytesParser
from email.policy import default
from io import BytesIO

import pytest
from PIL import Image

from test_gateway import world  # noqa: F401
from test_pictures import upload
from test_providers import ready, save, SETTINGS
from test_channels import Reply
import picture_editor as editor
import channels


def form_data(req):
    raw = ("Content-Type: " + req.get_header("Content-type") + "\r\n\r\n").encode() + req.data
    form = BytesParser(policy=default).parsebytes(raw)
    return {p.get_param("name", header="content-disposition"): p.get_payload(decode=True) for p in form.iter_parts()}


class EditGate:
    def __init__(self):
        self.calls = []
        self.bad = None

    def __call__(self, req, timeout=60):
        assert req.full_url.endswith("/v1/images/edits")
        params = form_data(req)
        self.calls.append(params)
        size = tuple(map(int, params["size"].decode().split("x")))
        if self.bad == "size":
            size = (360, 240)
        image = Image.new("RGBA", size, "blue")
        if params.get("background") == b"transparent" and self.bad != "opaque":
            image.paste((0, 0, 0, 0), (0, 0, size[0] // 2, size[1]))
        return Reply(200, {"data": [{"b64_json": base64.b64encode(editor.png(image)).decode()}]})


def setup(w):
    _, client = ready(w)
    gate = EditGate()
    w.studio.personal_http = channels.Http(gate)
    m = save(client, "image", protocol="images-edit", tools="inpaint,outpaint,cutout")
    a = upload(client, "red")
    return client, gate, a, m


def post(c, a, op, m=None, mask=None, **extra):
    body = {"operation": op, "prompt": "补全河流", **extra}
    if m:
        body.update(id=m["id"], revision=m["revision"])
    files = {"image": ("mask.png", mask)} if mask is not None else None
    return c.post("/api/pictures/" + a["id"] + "/edit", data=body, files=files)


def load(c, a):
    return Image.open(BytesIO(c.get("/api/assets/" + a["id"] + "?full=1").content)).convert("RGBA")


def mask(size=(180, 240)):
    layer = Image.new("RGBA", size)
    layer.paste("white", (0, 0, size[0] // 2, size[1]))
    return editor.png(layer)


def test_mask_request_and_original_pixel_preservation(world):
    c, gate, a, model = setup(world(stock=False))
    reply = post(c, a, "inpaint", model, mask())
    assert reply.status_code == 200, reply.text
    edited = reply.json()["asset"]
    assert edited["sources"] == [a["id"]] and edited["operation"] == "inpaint"
    params = gate.calls[0]
    alpha = Image.open(BytesIO(params["mask"])).getchannel("A")
    assert alpha.size == Image.open(BytesIO(params["image"])).size == (1024, 1536)
    assert alpha.getpixel((100, 800)) == 0 and alpha.getpixel((950, 800)) == 255
    result = load(c, edited)
    assert result.size == (180, 240)
    assert result.getpixel((40, 80)) == (0, 0, 255, 255)
    assert result.getpixel((140, 80)) == (255, 0, 0, 255)
    assert load(c, a).getpixel((40, 80)) == (255, 0, 0, 255)


def test_outpaint_offset_no_change_inside_source(world):
    c, gate, a, model = setup(world(stock=False))
    bounds = [420, 264, 124, 17]
    reply = post(c, a, "outpaint", model, bounds=json.dumps(bounds))
    assert reply.status_code == 200, reply.text
    image = load(c, reply.json()["asset"])
    assert image.size == (420, 264)
    assert image.crop((124, 17, 304, 257)).tobytes() == load(c, a).tobytes()
    assert image.getpixel((123, 17)) == (0, 0, 255, 255)
    assert gate.calls[0]["size"] == b"1536x1024"


def test_paid_results_are_kept_even_when_not_as_asked(world):
    c, gate, a, model = setup(world(stock=False))
    gate.bad = "opaque"         # 没有透明背景：留下结果，但不冒充去好了背景
    reply = post(c, a, "cutout", model).json()
    assert "透明背景" in reply["note"] and reply["asset"]["operation"] == "edit"
    gate.bad = "size"           # 不按请求的尺寸返回
    reply = post(c, a, "cutout", model).json()
    assert not reply["note"] and load(c, reply["asset"]).getchannel("A").getextrema() == (0, 255)
    gate.bad = None
    reply = post(c, a, "cutout", model).json()
    assert reply["asset"]["operation"] == "cutout"
    assert gate.calls[-1]["output_format"] == b"png" and "mask" not in gate.calls[-1]
    assert c.get("/api/pictures").json()["total"] == 4


def scene(size=(640, 480), seed=3):
    """有足够轮廓的画面，方便对齐。"""
    import random
    from PIL import ImageDraw
    rng, image = random.Random(seed), Image.new("RGB", size, "#8ab")
    draw = ImageDraw.Draw(image)
    for _ in range(60):
        x, y, r = rng.randrange(size[0]), rng.randrange(size[1]), rng.randrange(8, 60)
        draw.ellipse((x - r, y - r, x + r, y + r), fill=tuple(rng.randrange(256) for _ in range(3)))
    return image


def close(a, b, limit=14):
    import numpy as np
    return np.abs(np.asarray(a.convert("RGB"), float) - np.asarray(b.convert("RGB"), float)).mean() < limit


def test_inpaint_lines_up_when_the_model_returns_another_size(tmp_path):
    source = scene()
    source.save(tmp_path / "a.png")
    layer = Image.new("RGBA", source.size)
    layer.paste("white", (400, 300, 560, 420))
    data = editor.png(layer)
    edit = editor.Edit("inpaint", source.size, (0, 0), "x")
    changed = source.copy()
    changed.paste("yellow", (380, 280, 580, 440))
    image, note = editor.finish(tmp_path / "a.png", edit, data, changed.resize((1448, 1086)))
    assert not note and image.size == source.size
    assert image.getpixel((480, 360))[:3] == pytest.approx((255, 255, 0), abs=12)
    assert image.crop((0, 0, 390, 480)).convert("RGB").tobytes() == source.crop((0, 0, 390, 480)).tobytes()


def test_outpaint_finds_the_original_inside_a_redrawn_picture(tmp_path):
    whole = scene((1000, 480))
    source = whole.crop((180, 0, 820, 480))
    source.save(tmp_path / "a.png")
    edit = editor.Edit("outpaint", (1000, 480), (180, 0), "x")
    redrawn = Image.new("RGB", (1200, 900), "#8ab")         # 模型缩小后画在另一种比例的画布里
    redrawn.paste(whole.resize((1200, 576)), (0, 150))
    image, note = editor.finish(tmp_path / "a.png", edit, None, redrawn)
    assert not note and image.size == (1000, 480)
    assert image.crop((180, 0, 820, 480)).convert("RGB").tobytes() == source.tobytes()
    assert close(image.crop((0, 0, 180, 480)), whole.crop((0, 0, 180, 480)))
    assert close(image.crop((820, 0, 1000, 480)), whole.crop((820, 0, 1000, 480)))
    other, note = editor.finish(tmp_path / "a.png", edit, None, scene((1254, 1254), 99))       # 完全是另一张图
    assert "重画" in note and other.size == (1000, 480)


def test_local_tools_no_key_submission_and_alpha(world):
    w = world(stock=False)
    c, gate, a, model = setup(w)
    w.client("管理员").post(SETTINGS, json={"allow_personal": False})
    assert post(c, a, "inpaint", model, mask()).status_code == 403
    removal = post(c, a, "erase", mask=mask()).json()["asset"]
    assert load(c, removal).getpixel((20, 5))[3] == 0
    for factor in (2, 4):
        enlarged = post(c, removal, "upscale", factor=str(factor)).json()["asset"]
        assert enlarged["sources"] == [removal["id"]]
        assert load(c, enlarged).size == (180 * factor, 240 * factor)
        assert load(c, enlarged).getchannel("A").getextrema() == (0, 255)
    assert not gate.calls


def test_rejected_edits_never_sent(world):
    w = world(stock=False)
    c, gate, a, model = setup(w)
    disabled = save(c, "image", protocol="images-edit", model="other")
    assert post(c, a, "inpaint", disabled, mask()).status_code == 400
    assert post(c, a, "cutout", {**model, "revision": "stale"}).status_code == 409
    assert post(w.client("小红"), a, "upscale", factor="2").status_code == 404
    for bad in (b"x", mask((200, 200)), editor.png(Image.new("RGBA", (180, 240))), None):
        assert post(c, a, "inpaint", model, bad).status_code == 400
    for bad in ([40, 40, 0, 0], [180, 240, 0, 0], [181, 240, 2, 0], [10000, 5000, 0, 0], [200, 300, -1, 0]):
        assert post(c, a, "outpaint", model, bounds=json.dumps(bad)).status_code == 400
    assert post(c, a, "upscale", factor="3").status_code == 400
    assert post(c, a, "inpaint", model, mask(), prompt="").status_code == 400
    assert not gate.calls
