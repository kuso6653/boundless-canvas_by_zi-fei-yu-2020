"""图片的派生版本。所有坐标按原图像素计算，远端生成只替换选区。"""
import io
import json
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter, ImageOps

from basics import Fail

REMOTE = {"inpaint", "outpaint", "cutout"}
LOCAL = {"erase", "upscale"}
MAX_PIXELS = 40_000_000
MAX_MASK_SIDE = 2048


@dataclass(frozen=True)
class Edit:
    operation: str
    size: tuple
    position: tuple
    prompt: str


def validate(source, body, mask):
    op = body.get("operation")
    width, height = source["width"], source["height"]
    x = y = 0
    prompt = body.get("prompt", "").strip()
    if op not in LOCAL | REMOTE:
        raise Fail(400, "未选择有效的图片工具。")
    if op in ("inpaint", "outpaint") and not 0 < len(prompt) <= 5000:
        raise Fail(400, "请描述需要生成的画面，最多 5000 字。")
    if op in ("inpaint", "erase"):
        if not mask:
            raise Fail(400, "请先标出需要修改的区域。")
    elif mask is not None:
        raise Fail(400, "此操作不接受手绘选区。")
    if op == "upscale":
        if body.get("factor") not in ("2", "4"):
            raise Fail(400, "请选择 2 倍或 4 倍。")
        factor = int(body["factor"])
        width, height = width * factor, height * factor
        prompt = f"本地放大 {factor} 倍"
    elif op == "outpaint":
        try:
            bounds = json.loads(body.get("bounds", ""))
        except ValueError:
            bounds = None
        if (not isinstance(bounds, list) or len(bounds) != 4
                or any(type(v) is not int or v < 0 for v in bounds)):
            raise Fail(400, "请检查扩图尺寸和位置。")
        w, h, x, y = bounds
        if (w, h) == (width, height) or x + width > w or y + height > h:
            raise Fail(400, "请扩大画布并确保原图完全在画布内。")
        width, height = w, h
    elif op == "cutout":
        prompt = "移除背景，完整保留主体和细节，输出真正的透明背景。"
    elif op == "erase":
        prompt = "手动移除背景"
    if width * height > MAX_PIXELS:
        raise Fail(400, "输出超过 4000 万像素，请缩小尺寸或放大倍数。")
    return Edit(op, (width, height), (x, y), prompt)


def source_image(path):
    try:
        with Image.open(path) as im:
            return im.convert("RGBA")
    except OSError:
        raise Fail(410, "原图无法读取，请重新选择。") from None


def selection(data, size):
    """浏览器提交的 PNG 中，非透明区域代表选中。"""
    ratio = min(1, MAX_MASK_SIDE / max(size))
    expected = tuple(max(1, int(v * ratio + .5)) for v in size)
    try:
        with Image.open(io.BytesIO(data), formats=("PNG",)) as upload:
            if upload.size != expected or "A" not in upload.getbands():
                raise Fail(400, "选区与原图尺寸不符，请重新绘制。")
            alpha = upload.getchannel("A")
    except (OSError, ValueError, Image.DecompressionBombError):
        raise Fail(400, "请使用有效的透明 PNG 选区。") from None
    if not alpha.getbbox():
        raise Fail(400, "请先标出需要修改的区域。")
    return alpha.resize(size, Image.Resampling.BILINEAR) if expected != size else alpha


def local(path, edit, mask):
    source = source_image(path)
    if edit.operation == "erase":
        keep = ImageOps.invert(selection(mask, source.size))
        alpha = ImageChops.multiply(source.getchannel("A"), keep)
        if not alpha.getbbox():
            raise Fail(400, "选区会清除整个主体，请缩小选区。")
        source.putalpha(alpha)
        return source
    if edit.operation != "upscale":
        raise Fail(400, "请选择本地工具。")
    large = source.resize(edit.size, Image.Resampling.LANCZOS)
    rgb = large.convert("RGB").filter(ImageFilter.UnsharpMask(radius=1.2, percent=65, threshold=3))
    rgb.putalpha(large.getchannel("A"))
    return rgb


def png(image):
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return buf.getvalue()


def working_area(size):
    """原始比例不变，缩放后居中放进模型支持的横、竖或方形尺寸。"""
    w, h = size
    canvas = (1536, 1024) if w/h > 1.22 else (1024, 1536) if h/w > 1.22 else (1024, 1024)
    scale = min(canvas[0]/w, canvas[1]/h)
    dw, dh = max(1, round(w * scale)), max(1, round(h * scale))
    left, top = (canvas[0] - dw) // 2, (canvas[1] - dh) // 2
    return canvas, (left, top, left + dw, top + dh)


def prepare(path, edit, mask):
    source = source_image(path)
    canvas, box = working_area(edit.size)
    size = (box[2] - box[0], box[3] - box[1])
    params = {"prompt": edit.prompt, "size": "%dx%d" % canvas}
    layer = Image.new("RGBA", canvas)
    stencil = None
    if edit.operation == "outpaint":
        base = Image.new("RGBA", edit.size)
        base.paste(source, edit.position)
        protected = Image.new("L", edit.size)
        protected.paste(255, (*edit.position, edit.position[0] + source.width, edit.position[1] + source.height))
    elif edit.operation == "inpaint":
        base = source
        protected = ImageOps.invert(selection(mask, source.size))
    else:
        base = source
        protected = None
        params.update(background="transparent", output_format="png")
    layer.paste(base.resize(size, Image.Resampling.LANCZOS), box)
    if protected is not None:
        alpha = Image.new("L", canvas, 255)
        alpha.paste(protected.resize(size, Image.Resampling.BILINEAR), box)
        if alpha.getextrema()[0] > 0:
            raise Fail(400, "选区太小，请加粗画笔或扩大画布。")
        stencil = Image.new("RGBA", canvas, "white")
        stencil.putalpha(alpha)
    return params, png(layer), png(stencil) if stencil else None


def extend_boundary(image, source, xy):
    """模型有时重绘整个场景。在扩展区域内接续原图边缘，原图保持逐像素不变。"""
    import numpy as np

    x, y = xy
    w, h = source.size
    if source.getchannel("A").getextrema()[0] != 255:
        return
    # 四边只处理窄条，避免大画布创建整幅浮点数组。对纯色图不引入额外色带。
    for side, space in enumerate((x, y, image.width-x-w, image.height-y-h)):
        vertical = side % 2 == 0
        limit = w if vertical else h
        width = min(space, limit, 72, max(1, round(min(w,h)*.055)))
        if width < 3:
            continue
        if side == 0:
            strip = source.crop((0,0,width,h)).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            place = (x-width,y)
        elif side == 1:
            strip = source.crop((0,0,w,width)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            place = (x,y-width)
        elif side == 2:
            strip = source.crop((w-width,0,w,h)).transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            place = (x+w,y)
        else:
            strip = source.crop((0,h-width,w,h)).transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            place = (x,y+h)
        extrema = strip.getextrema()[:3]
        if max(high-low for low,high in extrema) < 8:
            continue
        ramp = np.linspace(1, 0, width, dtype=np.float32)
        if side < 2:
            ramp = ramp[::-1]
        feather = ramp*ramp*(3-2*ramp)
        alpha = np.broadcast_to(feather if vertical else feather[:,None], (strip.height,strip.width))
        image.paste(strip, place, Image.fromarray((alpha*255).astype("uint8")))


def finish(path, edit, mask, result):
    canvas, box = working_area(edit.size)
    if result.size != canvas:
        raise Fail(502, "服务商返回尺寸与请求不符，未覆盖原图。请核对接口支持的尺寸和扣费记录。")
    image = result.crop(box).convert("RGBA").resize(edit.size, Image.Resampling.LANCZOS)
    if edit.operation == "cutout":
        lo, hi = image.getchannel("A").getextrema()
        if lo > 0 or hi == 0:
            raise Fail(502, "结果缺少透明背景或可见主体，未保存。请检查模型能力和扣费记录。")
        return image
    source = source_image(path)
    if edit.operation == "outpaint":
        extend_boundary(image, source, edit.position)
        image.paste(source, edit.position)
        return image
    return Image.composite(image, source, selection(mask, source.size))
