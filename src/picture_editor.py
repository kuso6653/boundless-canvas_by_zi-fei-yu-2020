"""图片的派生版本。所有坐标按原图像素计算，远端生成只替换选区。"""
import io
import json
from dataclasses import dataclass

from PIL import Image, ImageChops, ImageFilter, ImageOps

import align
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
        prompt = f"放大 {factor} 倍"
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
        prompt = "移除背景"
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


def instruction(edit, canvas):
    """有的模型不看尺寸参数，还会顺手重画整张图，所以把比例和“别动原图”写进要求里。"""
    ratio = {(1536, 1024): "3:2", (1024, 1536): "2:3"}.get(canvas, "1:1")
    if edit.operation == "inpaint":
        return f"只修改蒙版标出的区域，其余部分的内容、位置、光线和颜色保持不变。\n{edit.prompt}\n画面比例 {ratio}"
    if edit.operation == "outpaint":
        return f"把画面向四周透明的部分自然延伸，原图里的内容、位置、大小、光线和颜色保持不变。\n{edit.prompt}\n画面比例 {ratio}"
    return "移除背景，完整保留主体的形状、位置、颜色和细节，输出真正的透明背景。"


def prepare(path, edit, mask):
    source = source_image(path)
    canvas, box = working_area(edit.size)
    size = (box[2] - box[0], box[3] - box[1])
    params = {"prompt": instruction(edit, canvas), "size": "%dx%d" % canvas}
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


def extend_boundary(image, source, xy, widest=72):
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
        width = min(space, limit, widest, max(1, round(min(w,h)*.055)))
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


def same_shape(size, other):
    return abs(size[0] / size[1] / (other[0] / other[1]) - 1) < 0.02


def finish(path, edit, mask, result):
    """把服务商返回的图合成为新版本，返回 (图片, 需要告诉用户的话)。

    付过费的结果不丢弃：对得上就精确贴回原图，对不上就把模型的整张图存成新版本并说明。
    """
    canvas, box = working_area(edit.size)
    # 有的接口按请求的带边画布返回，有的只返回其中的画面
    framed = same_shape(result.size, canvas)
    if framed and result.size != canvas:
        result = result.resize(canvas, Image.Resampling.LANCZOS)
    if edit.operation == "cutout":
        return cutout(result.convert("RGBA"), box if framed else None)
    source = source_image(path)
    if edit.operation == "outpaint":
        return outpaint(edit, source, result, box if framed else None)
    chosen = selection(mask, source.size)
    keep = ImageOps.invert(chosen)
    fit = align.locate(source, result, keep)
    if fit:
        image = align.match_tone(align.warp(result, fit, source.size)[0], source, keep)
    elif framed:
        image = result.crop(box).resize(source.size, Image.Resampling.LANCZOS)
    elif same_shape(result.size, source.size):
        image = result.resize(source.size, Image.Resampling.LANCZOS)
    else:
        return result.convert("RGBA"), "模型重画了整张图，和原图对不上，已把模型的结果存为新版本。"
    # 选区边缘向内柔化，选区以外一个像素都不动
    soft = ImageChops.darker(chosen, chosen.filter(ImageFilter.GaussianBlur(max(1, min(source.size) * .006))))
    return Image.composite(image.convert("RGBA"), source, soft), ""


def cutout(image, box):
    alpha = image.getchannel("A")
    lo, hi = alpha.getextrema()
    if hi == 0:
        raise Fail(502, "服务商返回了一张空白图片，未保存。请核对扣费记录。")
    if lo > 0:
        return image, "模型没有返回透明背景，已把它的结果存为普通新版本。可以改用「手动涂抹擦除」，或换一个支持透明背景的模型。"
    # 主体没有超出原图范围才裁掉补的边，否则会切掉主体
    if box:
        x0, y0, x1, y1 = alpha.point(lambda v: 255 if v > 8 else 0).getbbox() or box
        if x0 >= box[0] and y0 >= box[1] and x1 <= box[2] and y1 <= box[3]:
            image = image.crop(box)
    return image, ""


def outpaint(edit, source, result, box):
    opaque = source.getchannel("A").getextrema()[0] == 255
    fit = align.locate(source, result) if opaque else None
    if fit:
        image, missing = align.warp(result, fit, edit.size, edit.position)
        if missing < 0.04:
            image = align.match_edges(image, source, edit.position).convert("RGBA")
            extend_boundary(image, source, edit.position, 28)       # 内容已经对齐，接缝只需很窄的过渡
            image.paste(source, edit.position)
            return image, ""
    elif box:
        image = result.crop(box).convert("RGBA").resize(edit.size, Image.Resampling.LANCZOS)
        extend_boundary(image, source, edit.position)
        image.paste(source, edit.position)
        return image, ""
    return (ImageOps.fit(result.convert("RGB"), edit.size, Image.Resampling.LANCZOS).convert("RGBA"),
            "模型重画了整张图，原图部分和之前略有不同，已存为新版本。")
