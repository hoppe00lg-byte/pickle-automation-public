#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""노랑+흰색 초대형 카피 대표 썸네일 합성기 — Pillow 만 쓴다(0원, 외부 API 없음).

디노 AI 브라우저 통합판의 1번 대표 썸네일을 우리 파이프라인용으로 다시 만든 모듈이다.
같은 규칙 하나로 **16:9 블로그 대표 이미지**와 **9:16 쇼츠 썸네일**을 모두 만든다.

    흰색 윗줄(첫 줄)  →  밝은 노랑(#FFE600) 아랫줄(나머지)
    검정 두꺼운 외곽선(stroke) + 부드러운 그림자(blur)  →  어떤 배경에서도 읽힌다

쓰는 법(코드)
    from thumb_copy import render_cover
    render_cover(["월세 세액공제", "최대 170만 원"], "out.jpg")                # 1200×675
    render_cover(["전기차 보조금", "650만 원"], "short.jpg", ratio="9:16")     # 1080×1920
    render_cover(["A", "B"], "photo.jpg", background="photo.png")             # 사진 위에 얹기

쓰는 법(명령줄)
    python3 scripts/thumb_copy.py --out /tmp/a.jpg --line "월세 세액공제" --line "최대 170만 원"
    python3 scripts/thumb_copy.py --out /tmp/b.jpg --ratio 9:16 --bg photo.jpg --line "..."

글꼴: 저장소 assets/fonts/Pretendard-ExtraBold.otf → 시스템 Noto Sans CJK Bold → 맑은 고딕 순으로
찾는다. 글꼴 경로를 직접 주려면 font_path= 로 넘긴다.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

# ---------------------------------------------------------------- 색
WHITE = (255, 255, 255)
YELLOW = (255, 230, 0)          # 밝은 노랑 — 요청받은 값(#FFE600)
BLACK = (0, 0, 0)
INK_TOP = (11, 18, 32)          # 기본 배경 그라데이션 시작(짙은 남색)
INK_BOTTOM = (42, 15, 28)       # 기본 배경 그라데이션 끝(짙은 자주)
ACCENT = (255, 45, 45)

SIZES = {
    "16:9": (1200, 675),        # 블로그 대표 이미지
    "1.91:1": (1200, 630),      # OG 기본 비율
    "9:16": (1080, 1920),       # 쇼츠·릴스 썸네일
    "1:1": (1080, 1080),        # 카드형
}

HERE = Path(__file__).resolve().parent
FONT_CANDIDATES = [
    HERE.parent / "assets" / "fonts" / "Pretendard-ExtraBold.otf",
    HERE.parent / "assets" / "fonts" / "NotoSansKR-Bold.otf",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJKkr-Bold.otf",
    "/usr/share/fonts/pickle-hwp/NotoSansCJKkr-Regular.otf",
    "C:/Windows/Fonts/malgunbd.ttf",
    "C:/Windows/Fonts/malgun.ttf",
    "/System/Library/Fonts/AppleSDGothicNeo.ttc",
]


def find_font(explicit: str | os.PathLike | None = None) -> str:
    """굵은 한글 글꼴 경로 하나. 없으면 빈 문자열(호출부가 판단)."""
    if explicit:
        p = Path(explicit)
        if p.exists():
            return str(p)
    for cand in FONT_CANDIDATES:
        p = Path(cand)
        if p.exists():
            return str(p)
    return ""


def _rgba(img: Image.Image) -> Image.Image:
    return img if img.mode == "RGBA" else img.convert("RGBA")


def _gradient(size: tuple[int, int], top=INK_TOP, bottom=INK_BOTTOM) -> Image.Image:
    w, h = size
    img = Image.new("RGB", (w, h), top)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / max(1, h - 1)
        d.line([(0, y), (w, y)], fill=tuple(int(top[i] + (bottom[i] - top[i]) * t) for i in range(3)))
    return img


def _background(size: tuple[int, int], background=None) -> Image.Image:
    """배경 이미지가 있으면 꽉 차게 자르고 어둡게 깐다(흰 글씨 대비 확보)."""
    w, h = size
    if not background:
        return _gradient(size)
    path = Path(background)
    if not path.exists():
        raise FileNotFoundError(f"배경 이미지가 없습니다: {background}")
    src = Image.open(path).convert("RGB")
    scale = max(w / src.width, h / src.height)
    src = src.resize((max(1, int(src.width * scale + 0.5)), max(1, int(src.height * scale + 0.5))),
                     Image.LANCZOS)
    left = (src.width - w) // 2
    top = (src.height - h) // 2
    src = src.crop((left, top, left + w, top + h))
    # 어둡게: 검정 55% + 살짝 남색 톤. 사진 위에서도 흰·노랑 글씨가 살아남게.
    shade = Image.new("RGB", (w, h), (6, 9, 18))
    return Image.blend(src, shade, 0.55)


def line_colors(n: int, top_color=WHITE, bottom_color=YELLOW) -> list[tuple[int, int, int]]:
    """첫 줄 흰색, 나머지 노랑 — 2줄이면 흰색/노랑, 3줄이면 흰색/노랑/노랑."""
    if n <= 0:
        return []
    if n == 1:
        return [top_color]
    return [top_color] + [bottom_color] * (n - 1)


def _measure(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.FreeTypeFont, stroke: int) -> tuple[int, int]:
    box = draw.textbbox((0, 0), text, font=font, stroke_width=stroke)
    return box[2] - box[0], box[3] - box[1]


def fit_block(draw: ImageDraw.ImageDraw, lines: list[str], font_path: str, max_w: int, max_h: int,
              max_size: int = 210, min_size: int = 28, line_gap: float = 0.16) -> tuple[ImageFont.FreeTypeFont, int, list[int]]:
    """모든 줄이 max_w 안에, 블록 전체가 max_h 안에 들어가는 가장 큰 글자 크기를 찾는다."""
    size = max_size
    while size >= min_size:
        font = ImageFont.truetype(font_path, size)
        stroke = max(4, int(size * 0.085))
        widths, heights = [], []
        for ln in lines:
            tw, th = _measure(draw, ln, font, stroke)
            widths.append(tw)
            heights.append(th)
        block_h = sum(heights) + int(size * line_gap) * (len(lines) - 1)
        if max(widths or [0]) <= max_w and block_h <= max_h:
            return font, stroke, heights
        size -= 4
    font = ImageFont.truetype(font_path, min_size)
    stroke = max(4, int(min_size * 0.085))
    return font, stroke, [_measure(draw, ln, font, stroke)[1] for ln in lines]


def draw_copy(img: Image.Image, lines: list[str], font_path: str, *, box=None,
              top_color=WHITE, bottom_color=YELLOW, max_size: int = 210, min_size: int = 28,
              align: str = "center", shadow: bool = True, outline: bool = True,
              outline_width: float = 0.085) -> Image.Image:
    """이미지 위에 초대형 카피(검정 외곽선 + 그림자)를 얹어 새 이미지를 돌려준다.

    box=(x0, y0, x1, y1) 로 글자가 놓일 영역을 정한다(기본: 가운데 86% 폭 · 70% 높이).
    """
    img = _rgba(img)
    W, H = img.size
    if box is None:
        box = (int(W * 0.07), int(H * 0.15), int(W * 0.93), int(H * 0.82))
    x0, y0, x1, y1 = box
    lines = [str(x).strip() for x in (lines or []) if str(x).strip()]
    if not lines:
        return img
    probe = ImageDraw.Draw(img)
    font, stroke, heights = fit_block(probe, lines, font_path, x1 - x0, y1 - y0,
                                      max_size=max_size, min_size=min_size)
    size = font.size
    gap = int(size * 0.16)
    block_h = sum(heights) + gap * (len(lines) - 1)
    y = y0 + ((y1 - y0) - block_h) // 2
    colors = line_colors(len(lines), top_color, bottom_color)
    stroke = max(4, int(size * outline_width)) if outline else 0

    # 1) 그림자 — 글자 실루엣을 살짝 아래·오른쪽에 깔고 흐리게 만든다.
    if shadow:
        layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
        ld = ImageDraw.Draw(layer)
        yy = y
        for ln, th in zip(lines, heights):
            tw = _measure(ld, ln, font, stroke)[0]
            xx = x0 + ((x1 - x0) - tw) // 2 if align == "center" else x0
            ld.text((xx + int(size * 0.03), yy + int(size * 0.05)), ln, font=font, fill=(0, 0, 0, 190),
                    stroke_width=stroke, stroke_fill=(0, 0, 0, 190))
            yy += th + gap
        layer = layer.filter(ImageFilter.GaussianBlur(radius=max(2, int(size * 0.09))))
        img = Image.alpha_composite(img, layer)

    # 2) 글자 — 검정 외곽선을 두껍게 두르고 흰색/노랑으로 채운다.
    d = ImageDraw.Draw(img)
    yy = y
    for ln, color, th in zip(lines, colors, heights):
        tw = _measure(d, ln, font, stroke)[0]
        xx = x0 + ((x1 - x0) - tw) // 2 if align == "center" else x0
        if stroke:
            d.text((xx, yy), ln, font=font, fill=color, stroke_width=stroke, stroke_fill=BLACK)
        else:
            d.text((xx, yy), ln, font=font, fill=color)
        yy += th + gap
    return img


def _label(draw: ImageDraw.ImageDraw, xy, text: str, size: int, font_path: str, fill) -> None:
    if not text:
        return
    f = ImageFont.truetype(font_path, size)
    draw.text(xy, text, font=f, fill=fill, stroke_width=max(2, int(size * 0.08)), stroke_fill=(0, 0, 0))


def render_cover(lines, out_path, *, ratio: str = "16:9", size: tuple[int, int] | None = None,
                 background=None, font_path: str | None = None, brand: str = "", domain: str = "",
                 accent_bar: bool = True, quality: int = 90) -> str:
    """대표 썸네일 한 장을 만들어 경로를 돌려준다.

    ratio: "16:9" | "1.91:1" | "9:16" | "1:1" (또는 size=(w, h) 직접)
    """
    wh = size or SIZES.get(ratio, SIZES["16:9"])
    fp = find_font(font_path)
    if not fp:
        raise RuntimeError("굵은 한글 글꼴을 찾지 못했습니다 — font_path 로 지정하세요")
    img = _background(wh, background)
    if accent_bar:
        d0 = ImageDraw.Draw(img)
        bar = max(6, wh[1] // 90)
        d0.rectangle([0, 0, wh[0], bar], fill=ACCENT)
    # 9:16 은 세로로 길어 카피 블록을 위쪽 2/3 에 둔다(쇼츠 UI 가 아래를 가린다).
    box = None
    if wh[1] > wh[0] * 1.2:
        box = (int(wh[0] * 0.08), int(wh[1] * 0.20), int(wh[0] * 0.92), int(wh[1] * 0.62))
        max_size = 200
    else:
        max_size = 200
    img = draw_copy(img, lines, fp, box=box, max_size=max_size)
    d = ImageDraw.Draw(img)
    small = max(18, min(wh) // 30)
    _label(d, (int(wh[0] * 0.045), int(wh[1] * 0.055)), brand.upper() if brand else "", small, fp,
           (147, 197, 253))
    if domain:
        f = ImageFont.truetype(fp, small)
        tw = d.textlength(domain, font=f)
        _label(d, (wh[0] - tw - int(wh[0] * 0.045), wh[1] - small - int(wh[1] * 0.045)), domain, small, fp,
               (200, 210, 225))
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    rgb = img.convert("RGB")
    if out.suffix.lower() in (".jpg", ".jpeg"):
        rgb.save(out, "JPEG", quality=quality, optimize=True)
    else:
        rgb.save(out)
    return str(out)


def render_blog(lines, out_path, **kw) -> str:
    """16:9 블로그 대표 이미지(1200×675)."""
    kw.pop("ratio", None)
    return render_cover(lines, out_path, ratio="16:9", **kw)


def render_shorts(lines, out_path, **kw) -> str:
    """9:16 쇼츠·릴스 썸네일(1080×1920)."""
    kw.pop("ratio", None)
    return render_cover(lines, out_path, ratio="9:16", **kw)


def main() -> int:
    ap = argparse.ArgumentParser(description="노랑+흰색 초대형 카피 썸네일 합성기")
    ap.add_argument("--out", required=True, help="저장 경로(.jpg/.png)")
    ap.add_argument("--line", action="append", default=[], help="카피 한 줄(여러 번 쓸 수 있다). 첫 줄 흰색, 나머지 노랑")
    ap.add_argument("--ratio", default="16:9", choices=list(SIZES))
    ap.add_argument("--bg", default="", help="배경 사진 경로(없으면 짙은 그라데이션)")
    ap.add_argument("--font", default="", help="굵은 한글 글꼴 경로")
    ap.add_argument("--brand", default="")
    ap.add_argument("--domain", default="")
    args = ap.parse_args()
    lines = args.line or ["대표 카피", "노랑 카피"]
    path = render_cover(lines, args.out, ratio=args.ratio, background=args.bg or None,
                        font_path=args.font or None, brand=args.brand, domain=args.domain)
    print(path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
