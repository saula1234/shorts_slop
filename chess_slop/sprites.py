"""Спрайты: фигуры (глифы Segoe UI Symbol) и инопланетянин (рисуем сами)."""
from __future__ import annotations

import math
from functools import lru_cache

import chess
from PIL import Image, ImageDraw, ImageFilter, ImageFont

FONTS = "C:/Windows/Fonts/"
GLYPH = {chess.KING: "\u265A", chess.QUEEN: "\u265B", chess.ROOK: "\u265C",
         chess.BISHOP: "\u265D", chess.KNIGHT: "\u265E", chess.PAWN: "\u265F"}
ALIEN_GREEN = (118, 236, 92)


@lru_cache(maxsize=32)
def font(name: str, size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(FONTS + name, size)


@lru_cache(maxsize=32)
def piece(color: bool, ptype: int, size: int = 120) -> Image.Image:
    """Фигура как RGBA size×size. Белые — светлая заливка с тёмной обводкой, чёрные — наоборот."""
    k = 3  # рисуем крупнее и уменьшаем — ровнее края
    S = size * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f = font("seguisym.ttf", int(S * 0.80))
    g = GLYPH[ptype]
    fill, stroke = ((250, 248, 240), (25, 25, 25)) if color == chess.WHITE else ((32, 32, 36), (235, 235, 235))
    l, t, r, b = d.textbbox((0, 0), g, font=f, stroke_width=4 * k)
    x, y = (S - (r - l)) / 2 - l, (S - (b - t)) / 2 - t
    # тень
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).text((x + 4 * k, y + 5 * k), g, font=f, fill=(0, 0, 0, 110))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(3 * k)))
    d.text((x, y), g, font=f, fill=fill, stroke_width=(4 if color == chess.WHITE else 3) * k, stroke_fill=stroke)
    return img.resize((size, size), Image.LANCZOS)


def _egg(cx: float, cy: float, rx: float, ry: float, n: int = 120) -> list[tuple[float, float]]:
    """Голова: широкий купол сверху, узкий подбородок снизу."""
    pts = []
    for i in range(n):
        u = 2 * math.pi * i / n
        y = -math.cos(u)
        w = 0.74 - 0.27 * y
        pts.append((cx + rx * math.sin(u) * w, cy + ry * y))
    return pts


def _eye(w: int, h: int, angle: float) -> Image.Image:
    e = Image.new("RGBA", (w * 2, w * 2), (0, 0, 0, 0))
    d = ImageDraw.Draw(e)
    d.ellipse((w - w // 2, w - h // 2, w + w // 2, w + h // 2), fill=(10, 14, 12, 255))
    d.ellipse((w - w // 5, w - h // 3, w - w // 5 + w // 6, w - h // 3 + w // 6), fill=(230, 255, 230, 230))
    return e.rotate(angle, resample=Image.BICUBIC)


@lru_cache(maxsize=8)
def alien(size: int = 120, glow: bool = True) -> Image.Image:
    k = 4
    S = size * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    cx, cy, rx, ry = S / 2, S * 0.50, S * 0.40, S * 0.40
    head = _egg(cx, cy, rx, ry)
    if glow:
        gl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        ImageDraw.Draw(gl).polygon(_egg(cx, cy, rx * 1.08, ry * 1.08), fill=ALIEN_GREEN + (170,))
        img.alpha_composite(gl.filter(ImageFilter.GaussianBlur(7 * k)))
    d = ImageDraw.Draw(img)
    d.polygon(head, fill=ALIEN_GREEN, outline=(28, 80, 30))
    d.line(head + [head[0]], fill=(28, 80, 30), width=3 * k, joint="curve")
    # блик на макушке
    d.ellipse((cx - rx * 0.35, cy - ry * 0.88, cx + rx * 0.05, cy - ry * 0.62), fill=(190, 255, 170, 200))
    ew, eh = int(rx * 0.62), int(ry * 0.36)
    for sgn in (-1, 1):
        eye = _eye(ew, eh, -28 * sgn)
        ex, ey = cx + sgn * rx * 0.36, cy + ry * 0.12
        img.alpha_composite(eye, (int(ex - eye.width / 2), int(ey - eye.height / 2)))
    d.arc((cx - rx * 0.12, cy + ry * 0.52, cx + rx * 0.12, cy + ry * 0.66), 20, 160, fill=(28, 80, 30), width=2 * k)
    return img.resize((size, size), Image.LANCZOS)


BOMB_RED = (232, 62, 48)


@lru_cache(maxsize=8)
def bomb_pawn(size: int = 120) -> Image.Image:
    """Пешка-бомба: красная пешка с тёмной обводкой и горящим фитилём на макушке."""
    k = 3
    S = size * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f = font("seguisym.ttf", int(S * 0.80))
    g = GLYPH[chess.PAWN]
    l, t, r, b = d.textbbox((0, 0), g, font=f, stroke_width=4 * k)
    x, y = (S - (r - l)) / 2 - l, (S - (b - t)) / 2 - t + S * 0.04
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).text((x + 4 * k, y + 5 * k), g, font=f, fill=(0, 0, 0, 110))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(3 * k)))
    d.text((x, y), g, font=f, fill=BOMB_RED, stroke_width=4 * k, stroke_fill=(40, 10, 8))
    # фитиль и искра над головой пешки
    top = y + t + S * 0.02
    cx = S / 2
    d.line([(cx, top + S * 0.06), (cx + S * 0.05, top - S * 0.02), (cx + S * 0.11, top - S * 0.05)],
           fill=(60, 40, 30), width=4 * k, joint="curve")
    sx, sy = cx + S * 0.12, top - S * 0.07
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((sx - S * 0.08, sy - S * 0.08, sx + S * 0.08, sy + S * 0.08), fill=(255, 200, 60, 200))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(4 * k)))
    d.ellipse((sx - S * 0.035, sy - S * 0.035, sx + S * 0.035, sy + S * 0.035), fill=(255, 245, 190))
    return img.resize((size, size), Image.LANCZOS)


VILLAIN_PURPLE = (178, 102, 255)
HOOD_GREEN = (44, 122, 58)


def _hood_poly(S: float, cx: float, scale: float = 1.0, n: int = 90) -> list[tuple[float, float]]:
    """Капюшон-плащ: острый кончик сверху (чуть завален вправо), голова, расклёшенные плечи снизу."""
    top, bot = S * 0.06, S * 0.95
    pts_r, pts_l = [], []
    for i in range(n + 1):
        u = i / n
        y = top + (bot - top) * u
        if u < 0.42:  # кончик → макушка
            w = S * 0.27 * math.sin(math.pi / 2 * u / 0.42) ** 0.8
        elif u < 0.66:  # голова → шея (лёгкая талия)
            w = S * (0.27 - 0.03 * math.sin(math.pi * (u - 0.42) / 0.24))
        else:  # плечи
            w = S * (0.27 + 0.18 * ((u - 0.66) / 0.34) ** 0.7)
        w *= scale
        tilt = S * 0.07 * (1 - u) ** 3  # кончик завален вправо
        pts_r.append((cx + w + tilt, y))
        pts_l.append((cx - w + tilt, y))
    return pts_r + pts_l[::-1]


@lru_cache(maxsize=8)
def villain(size: int = 120) -> Image.Image:
    """ENDGAME: тюремная железная маска с решёткой и замком-пластиной под острым зелёным капюшоном, железная корона."""
    k = 4
    S = size * k
    cx = S / 2
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    hood = _hood_poly(S, cx)
    gl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(gl).polygon(_hood_poly(S, cx, 1.12), fill=VILLAIN_PURPLE + (190,))
    img.alpha_composite(gl.filter(ImageFilter.GaussianBlur(6 * k)))
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).polygon([(x + 3 * k, y + 4 * k) for x, y in hood], fill=(0, 0, 0, 120))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(3 * k)))
    d = ImageDraw.Draw(img)
    d.polygon(hood, fill=HOOD_GREEN)
    # складки и тень на правой стороне плаща
    shade = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    sd = ImageDraw.Draw(shade)
    sd.polygon(hood, fill=(0, 0, 0, 0))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).polygon(hood, fill=255)
    sd.rectangle((cx + S * 0.06, 0, S, S), fill=(10, 40, 18, 90))
    for fx in (-0.2, -0.08, 0.1, 0.22):
        sd.line([(cx + S * fx * 0.6, S * 0.70), (cx + S * fx, S * 0.95)], fill=(15, 60, 25, 150), width=3 * k)
    img.paste(Image.alpha_composite(img, shade), (0, 0), mask)
    d = ImageDraw.Draw(img)
    d.line(hood + [hood[0]], fill=(14, 42, 20), width=4 * k, joint="curve")
    # проём капюшона (тень)
    fy = S * 0.52
    d.ellipse((cx - S * 0.2, fy - S * 0.24, cx + S * 0.2, fy + S * 0.21), fill=(8, 14, 10))
    # тюремная маска: тёмное железо, решётка на глазах, навесной замок на подбородке
    mx0, my0, mx1, my1 = cx - S * 0.155, fy - S * 0.19, cx + S * 0.155, fy + S * 0.18
    grad = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    gd = ImageDraw.Draw(grad)
    for yy in range(int(my0), int(my1)):
        q = (yy - my0) / (my1 - my0)
        c = int(112 - 62 * q)
        gd.line((mx0, yy, mx1, yy), fill=(c + 8, c + 4, c, 255))
    mmask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mmask).ellipse((mx0, my0, mx1, my1), fill=255)
    img.paste(grad, (0, 0), mmask)
    d = ImageDraw.Draw(img)
    d.ellipse((mx0, my0, mx1, my1), outline=(22, 20, 18), width=3 * k)
    d.arc((mx0 + S * 0.015, my0 + S * 0.012, mx1 - S * 0.015, my1 - S * 0.02), 200, 300, fill=(185, 178, 165), width=2 * k)
    # прорезь для глаз со свечением и вертикальными прутьями
    ey = fy - S * 0.03
    sx0, sx1, sy0, sy1 = cx - S * 0.12, cx + S * 0.12, ey - S * 0.04, ey + S * 0.04
    eg = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(eg).rounded_rectangle((sx0 - S * 0.02, sy0 - S * 0.02, sx1 + S * 0.02, sy1 + S * 0.02),
                                         S * 0.04, fill=(255, 110, 255, 200))
    img.alpha_composite(eg.filter(ImageFilter.GaussianBlur(4 * k)))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((sx0, sy0, sx1, sy1), S * 0.03, fill=(20, 6, 30), outline=(22, 20, 18), width=2 * k)
    for sgn in (-1, 1):  # злые раскосые глаза
        ex = cx + sgn * S * 0.055
        d.polygon([(ex - sgn * S * 0.04, ey - S * 0.022), (ex + sgn * S * 0.045, ey + S * 0.002),
                   (ex + sgn * S * 0.04, ey + S * 0.02), (ex - sgn * S * 0.035, ey + S * 0.008)], fill=(255, 225, 255))
    for bx in (cx, cx - S * 0.105, cx + S * 0.105):
        d.line((bx, sy0, bx, sy1), fill=(58, 54, 50), width=3 * k)
    d.line((sx0, sy0, sx1, sy0), fill=(70, 66, 60), width=2 * k)
    d.line((sx0, sy1, sx1, sy1), fill=(70, 66, 60), width=2 * k)
    # замок-пластина на подбородке: железо в цвет маски, тонкий индикатор силы
    lx, ly = cx, my1 - S * 0.045
    d.rounded_rectangle((lx - S * 0.04, ly - S * 0.018, lx + S * 0.04, ly + S * 0.022), S * 0.008,
                        fill=(66, 62, 58), outline=(28, 26, 24), width=2 * k)
    d.line((lx - S * 0.022, ly + S * 0.002, lx + S * 0.022, ly + S * 0.002), fill=VILLAIN_PURPLE, width=2 * k)
    # железная корона поверх капюшона
    cy0, cy1 = fy - S * 0.27, fy - S * 0.20
    crown = [(cx - S * 0.12, cy1), (cx - S * 0.13, cy0 - S * 0.02), (cx - S * 0.065, cy0 + S * 0.03),
             (cx, cy0 - S * 0.05), (cx + S * 0.065, cy0 + S * 0.03), (cx + S * 0.13, cy0 - S * 0.02),
             (cx + S * 0.12, cy1)]
    d.polygon(crown, fill=(120, 124, 134), outline=(28, 30, 36))
    d.line(crown, fill=(28, 30, 36), width=3 * k, joint="curve")
    d.ellipse((cx - S * 0.018, cy0 - S * 0.065, cx + S * 0.018, cy0 - S * 0.03), fill=VILLAIN_PURPLE)
    return img.resize((size, size), Image.LANCZOS)


@lru_cache(maxsize=16)
def minion(ptype: int, size: int = 120) -> Image.Image:
    """Подконтрольная фигура: белая, с фиолетовой аурой и фиолетовой обводкой."""
    k = 3
    S = size * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    f = font("seguisym.ttf", int(S * 0.80))
    g = GLYPH[ptype]
    d = ImageDraw.Draw(img)
    l, t, r, b = d.textbbox((0, 0), g, font=f, stroke_width=4 * k)
    x, y = (S - (r - l)) / 2 - l, (S - (b - t)) / 2 - t
    gl = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(gl).text((x, y), g, font=f, fill=VILLAIN_PURPLE + (170,), stroke_width=9 * k,
                            stroke_fill=VILLAIN_PURPLE + (170,))
    img.alpha_composite(gl.filter(ImageFilter.GaussianBlur(5 * k)))
    ImageDraw.Draw(img).text((x, y), g, font=f, fill=(246, 238, 255), stroke_width=4 * k, stroke_fill=(88, 30, 140))
    return img.resize((size, size), Image.LANCZOS)


def sprite(color: bool, ptype: int, size: int = 120) -> Image.Image:
    """Белый ферзь = инопланетянин."""
    if color == chess.WHITE and ptype == chess.QUEEN:
        return alien(size)
    return piece(color, ptype, size)
