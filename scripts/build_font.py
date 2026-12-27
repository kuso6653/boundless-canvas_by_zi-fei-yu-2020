"""从思源黑体（Noto Sans SC，SIL OFL 1.1）切出网页自带的字体。改了界面文案后重跑一次。

用法：python scripts/build_font.py [NotoSansSC-VF.ttf]，需要 fonttools 和 brotli。
界面用到的字切成一小份，每次都加载；其余常用字切成几份，用户写到时浏览器才下载。
"""
import re
import sys
from pathlib import Path

from fontTools import subset
from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

SRC = Path(__file__).resolve().parents[1] / "src"
OUT = SRC / "web" / "static" / "font"


def common():
    """GB2312 一级汉字，3755 个。"""
    return {ord(bytes((a, b)).decode("gb2312")) for a in range(0xB0, 0xD8) for b in range(0xA1, 0xFF)
            if not (a == 0xD7 and b > 0xF9)}


def ranges(codes):
    out = []
    for c in sorted(codes):
        if out and out[-1][1] == c - 1:
            out[-1][1] = c
        else:
            out.append([c, c])
    return ", ".join(f"U+{a:X}" if a == b else f"U+{a:X}-{b:X}" for a, b in out)


def main(source):
    files = [*SRC.glob("web/*.html"), *SRC.glob("web/static/js/*.js"), *SRC.glob("*.py")]
    text = "".join(p.read_text(encoding="utf-8") for p in files if not p.name.startswith("build_"))
    ui = {ord(c) for c in re.findall(r"[^\x00-\x1f]", text)} | set(range(0x20, 0x7F)) | {ord(c) for c in "，。、；：？！「」“”‘’（）…—·×÷％"}
    rest = sorted(common() - ui)
    size = -(-len(rest) // 4)
    slices = [ui, *(set(rest[i:i + size]) for i in range(0, len(rest), size))]
    OUT.mkdir(exist_ok=True)
    css = ["/* 由 build_font.py 生成。思源黑体，SIL Open Font License 1.1，见 OFL.txt */"]
    for i, codes in enumerate(slices):
        font = TTFont(source)
        have = codes & set(font.getBestCmap())
        options = subset.Options(flavor="woff2", layout_features=["kern", "tnum", "palt", "locl", "ccmp"], notdef_outline=True)
        cut = subset.Subsetter(options)
        cut.populate(unicodes=have)
        cut.subset(font)
        font = instancer.instantiateVariableFont(font, {"wght": (400, 800)})
        font.flavor = "woff2"
        path = OUT / f"ui-{i}.woff2"
        font.save(path)
        css.append(f'@font-face {{ font-family: "Canvas Sans"; src: url("ui-{i}.woff2") format("woff2"); font-weight: 400 800; '
                   f"font-display: swap; unicode-range: {ranges(have)}; }}")
        print(path.name, len(have), f"{path.stat().st_size / 1024:.0f} KB")
    (OUT / "font.css").write_text("\n".join(css) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main(sys.argv[1] if len(sys.argv) > 1 else r"C:\Windows\Fonts\NotoSansSC-VF.ttf")