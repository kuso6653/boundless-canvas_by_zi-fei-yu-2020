"""把模型重画过的图和原图对齐。

很多图片接口不按请求的尺寸返回，还会把整幅画面缩放、平移后重画。这里按内容（轮廓）找出
原图在结果里的位置和大小，编辑结果才能准确贴回去。只处理缩放和平移，不处理旋转和变形。
"""
from dataclasses import dataclass

import numpy as np
from PIL import Image

GOOD = 0.28                 # 低于这个相似度就不认为对上了


@dataclass(frozen=True)
class Fit:
    scale: float            # 原图 1 像素等于结果里几个像素
    x: float                # 原图左上角在结果里的位置，可以是负数
    y: float
    score: float


def outline(image, size):
    """缩小后的轮廓强度。看轮廓不看颜色，换了光线也对得上。"""
    grey = np.asarray(image.convert("RGB").resize(size, Image.Resampling.LANCZOS).convert("L"), np.float32)
    gy, gx = np.gradient(grey)
    return np.sqrt(gx * gx + gy * gy)


def _match(target, spectrum, spectrum2, shape, template, mask):
    """带遮罩的归一化互相关，返回 (分数, 行, 列)。"""
    count = float(mask.sum())
    centred = (template - (template * mask).sum() / count) * mask
    power = float((centred ** 2).sum())
    if count < 64 or power < 1e-3:
        return 0.0, 0, 0

    def slide(kernel, against):
        return np.fft.irfft2(against * np.conj(np.fft.rfft2(kernel, shape)), shape)

    rows, cols = target.shape[0] - template.shape[0] + 1, target.shape[1] - template.shape[1] + 1
    top = slide(centred, spectrum)[:rows, :cols]
    total = slide(mask, spectrum)[:rows, :cols]
    spread = slide(mask, spectrum2)[:rows, :cols] - total ** 2 / count
    score = top / np.sqrt(np.maximum(spread, 1e-3 * count) * power)
    row, col = np.unravel_index(int(np.argmax(score)), score.shape)
    return float(score[row, col]), int(row), int(col)


def _search(source, result, keep, side, scales):
    """side 是结果缩到多大再比。返回按结果原始像素计的 Fit。"""
    shrink = min(1, side / max(result.size))
    small = tuple(max(8, round(v * shrink)) for v in result.size)
    margin = max(small) // 8            # 允许原图边缘略微超出结果
    target = np.pad(outline(result, small), margin)
    shape = tuple(int(2 ** np.ceil(np.log2(n * 1.02))) if n > 1 else 2 for n in target.shape)
    spectrum, spectrum2 = np.fft.rfft2(target, shape), np.fft.rfft2(target ** 2, shape)
    best = Fit(0, 0, 0, 0.0)
    # 先缩到用得着的最大尺寸，后面每一档都从小图再缩，省下反复处理大图的时间
    ready = source.resize(tuple(max(8, min(v, round(v * max(scales) * shrink))) for v in source.size), Image.Resampling.LANCZOS)
    for scale in scales:
        size = tuple(round(v * scale * shrink) for v in source.size)
        if min(size) < 24 or size[1] > target.shape[0] or size[0] > target.shape[1]:
            continue
        mask = np.ones((size[1], size[0]), np.float32)
        if keep is not None:
            mask = (np.asarray(keep.resize(size, Image.Resampling.BILINEAR)) > 250).astype(np.float32)
        score, row, col = _match(target, spectrum, spectrum2, shape, outline(ready, size), mask)
        if score > best.score:
            # 用取整后的实际大小换算，减小误差
            best = Fit(size[0] / source.width / shrink, (col - margin) / shrink, (row - margin) / shrink, score)
    return best


def locate(source, result, keep=None):
    """原图在结果里的位置。keep 是灰度图，白色表示应当没变的部分。对不上时返回 None。"""
    source = source.convert("RGB")
    result = result.convert("RGB")
    small, large = sorted((result.width / source.width, result.height / source.height))
    rough = _search(source, result, keep, 288, np.geomspace(small * 0.45, large * 1.08, 44))
    if rough.score < GOOD * 0.8:
        return None
    fine = _search(source, result, keep, 640, rough.scale * np.linspace(0.98, 1.02, 13))
    return fine if fine.score >= GOOD else None


def warp(result, fit, size, offset=(0, 0)):
    """把结果换算到原图的坐标系。size 是输出大小，offset 是原图左上角在输出里的位置。

    返回 (图, 结果没有覆盖到的最大宽度占输出边长的比例)。没覆盖到的窄边用镜像补上。"""
    left, top = fit.x - offset[0] * fit.scale, fit.y - offset[1] * fit.scale
    right, bottom = left + size[0] * fit.scale, top + size[1] * fit.scale
    lack = [max(0, -left), max(0, -top), max(0, right - result.width), max(0, bottom - result.height)]
    missing = max(lack[0] / size[0], lack[2] / size[0], lack[1] / size[1], lack[3] / size[1]) / fit.scale
    pad = int(np.ceil(max(lack))) + 2
    pad = min(pad, min(result.size) - 1)
    pixels = np.pad(np.asarray(result.convert("RGB")), ((pad, pad), (pad, pad), (0, 0)), mode="symmetric")
    moved = Image.fromarray(pixels).transform(size, Image.Transform.AFFINE,
                                              (fit.scale, 0, left + pad, 0, fit.scale, top + pad),
                                              Image.Resampling.BICUBIC)
    return moved, missing


def _smooth(values, width):
    """沿边做滑动平均，values 是 (长度, 3)。"""
    width = max(1, int(width)) | 1
    if len(values) < 3:
        return values
    width = min(width, len(values) * 2 - 1)
    padded = np.pad(values, ((width // 2, width // 2), (0, 0)), mode="edge")
    total = np.cumsum(np.vstack([np.zeros((1, values.shape[1])), padded]), 0)
    return (total[width:] - total[:-width]) / width


def match_edges(moved, source, offset):
    """扩图用：让新画出来的部分在接缝处和原图同色，越远修正越少。原图范围内不管，之后会整块盖上。"""
    canvas = np.asarray(moved, np.float32).copy()
    original = np.asarray(source.convert("RGB"), np.float32)
    x, y = offset
    w, h = source.size
    height, width = canvas.shape[:2]
    inside = canvas[y:y + h, x:x + w].copy()
    band = max(2, round(min(w, h) * 0.012))
    reach = max(8, min(w, h) * 0.3)
    wide = min(w, h) * 0.05

    def fade(distance):
        t = np.clip(1 - distance / reach, 0, 1)
        return t * t * (3 - 2 * t)

    for start, stop, strip, edge in ((0, x, np.s_[:, :band], x), (x + w, width, np.s_[:, -band:], x + w - 1)):
        if stop > start:
            shift = _smooth((original[strip] - inside[strip]).mean(1), wide)
            rows = np.clip(np.arange(height) - y, 0, h - 1)
            weight = fade(np.abs(np.arange(start, stop) - edge))
            canvas[:, start:stop] += shift[rows][:, None, :] * weight[None, :, None]
    for start, stop, strip, edge in ((0, y, np.s_[:band, :], y), (y + h, height, np.s_[-band:, :], y + h - 1)):
        if stop > start:
            shift = _smooth((original[strip] - inside[strip]).mean(0), wide)
            weight = fade(np.abs(np.arange(start, stop) - edge))
            canvas[start:stop, x:x + w] += shift[None, :, :] * weight[:, None, None]
    return Image.fromarray(np.clip(canvas, 0, 255).astype(np.uint8))


def match_tone(moved, source, keep):
    """重绘用：按没改动的部分把整体色调拉回原图。"""
    a, b = np.asarray(moved, np.float32), np.asarray(source.convert("RGB"), np.float32)
    same = np.asarray(keep) > 250
    if same.sum() < 256:
        return moved
    shift = np.median(b[same] - a[same], axis=0)
    return Image.fromarray(np.clip(a + np.clip(shift, -24, 24), 0, 255).astype(np.uint8))
