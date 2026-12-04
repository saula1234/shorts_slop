"""Usage: python scripts/make_chess_branding.py data/chess/branding
Аватар (800x800) и шапка (2560x1440, безопасная зона 1546x423) для канала Nerfed Chess.
Символ канала — белый король с красной стрелкой «нерф» вниз; без привязки к конкретной фигуре-герою."""
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)

BG1, BG2 = (14, 15, 24), (30, 33, 52)
RED = (236, 64, 58)
WHITE = (246, 244, 238)
LIGHT_SQ, DARK_SQ = (238, 216, 182), (176, 132, 98)
FONTS = "C:/Windows/Fonts/"


def font(name, size):
    return ImageFont.truetype(FONTS + name, size)


def gradient(w, h):
    img = Image.new("RGB", (w, h), BG1)
    d = ImageDraw.Draw(img)
    for y in range(h):
        t = y / h
        d.line([(0, y), (w, y)], fill=tuple(int(BG1[i] + (BG2[i] - BG1[i]) * t) for i in range(3)))
    return img.convert("RGBA")


def board_pattern(w, h, sq, alpha):
    """Блёклая шахматная доска на фоне, к краям растворяется."""
    layer = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    for y in range(0, h, sq):
        for x in range(0, w, sq):
            if (x // sq + y // sq) % 2 == 0:
                d.rectangle((x, y, x + sq - 1, y + sq - 1), fill=(255, 255, 255, alpha))
    mask = Image.new("L", (w, h), 0)
    ImageDraw.Draw(mask).ellipse((-w * 0.1, -h * 0.25, w * 1.1, h * 1.25), fill=255)
    mask = mask.filter(ImageFilter.GaussianBlur(min(w, h) // 6))
    a = Image.composite(layer.getchannel("A"), Image.new("L", (w, h), 0), mask)
    layer.putalpha(a)
    return layer


def king(size):
    """Белый король (глиф Segoe UI Symbol) с тёмной обводкой и тенью; рисуем в 3x."""
    k = 3
    S = size * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    f = font("seguisym.ttf", int(S * 0.86))
    g = "\u265A"
    l, t, r, b = d.textbbox((0, 0), g, font=f, stroke_width=6 * k)
    x, y = (S - (r - l)) / 2 - l, (S - (b - t)) / 2 - t
    sh = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(sh).text((x + 6 * k, y + 8 * k), g, font=f, fill=(0, 0, 0, 150))
    img.alpha_composite(sh.filter(ImageFilter.GaussianBlur(6 * k)))
    d.text((x, y), g, font=f, fill=WHITE, stroke_width=6 * k, stroke_fill=(20, 20, 26))
    return img.resize((size, size), Image.LANCZOS)


def nerf_arrow(size):
    """Красная стрелка вниз в круглом значке с белой обводкой."""
    k = 4
    S = size * k
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.ellipse((0, 0, S - 1, S - 1), fill=WHITE)
    m = S * 0.07
    d.ellipse((m, m, S - m, S - m), fill=RED)
    cx = S / 2
    sw, hw = S * 0.13, S * 0.30          # полуширина древка и головки
    top, neck, tip = S * 0.20, S * 0.52, S * 0.82
    d.polygon([(cx - sw, top), (cx + sw, top), (cx + sw, neck), (cx + hw, neck),
               (cx, tip), (cx - hw, neck), (cx - sw, neck)], fill=WHITE)
    return img.resize((size, size), Image.LANCZOS)


def red_glow(size, radius):
    g = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    ImageDraw.Draw(g).ellipse((size * 0.2, size * 0.2, size * 0.8, size * 0.8), fill=RED + (120,))
    return g.filter(ImageFilter.GaussianBlur(radius))


# ---------- аватар 800x800 (YouTube обрежет кругом) ----------
A = 800
av = gradient(A, A)
av.alpha_composite(board_pattern(A, A, 100, 14))
av.alpha_composite(red_glow(A, 90))
kg = king(560)
av.alpha_composite(kg, ((A - 560) // 2 - 40, (A - 560) // 2 + 10))
ar = nerf_arrow(230)
av.alpha_composite(ar, (A - 230 - 125, A - 230 - 140))
av.convert("RGB").save(OUT / "avatar.png", optimize=True)

# ---------- шапка 2560x1440 ----------
W, H = 2560, 1440
bn = gradient(W, H)
bn.alpha_composite(board_pattern(W, H, 120, 10))
d = ImageDraw.Draw(bn)
cx, cy = W // 2, H // 2
safe_w, safe_h = 1546, 423

title_f = font("impact.ttf", 190)
p1, p2 = "NERFED ", "CHESS"
w1, w2 = d.textlength(p1, font=title_f), d.textlength(p2, font=title_f)
ks = 230
gap = 30
total = ks * 0.8 + gap + w1 + w2
assert total < safe_w - 60, total
x0 = cx - total / 2
bb = d.textbbox((0, 0), "N", font=title_f)
cap_h = bb[3] - bb[1]
y_title = cy - 150
k_img = king(ks)
k_xy = (int(x0 - ks * 0.1), int(y_title + bb[1] + cap_h / 2 - ks / 2))
bn.alpha_composite(k_img, k_xy)
small_arrow = nerf_arrow(92)
bn.alpha_composite(small_arrow, (k_xy[0] + ks - 92 + 4, k_xy[1] + ks - 92 - 6))
tx = x0 + ks * 0.8 + gap
d.text((tx, y_title), p1, font=title_f, fill=WHITE, stroke_width=4, stroke_fill=(0, 0, 0))
d.text((tx + w1, y_title), p2, font=title_f, fill=RED, stroke_width=4, stroke_fill=(0, 0, 0))
tag_f = font("segoeuib.ttf", 50)
tag = "overpowered pieces vs Stockfish  ·  every win gets nerfed"
tw = d.textlength(tag, font=tag_f)
d.text((cx - tw / 2, cy + 105), tag, font=tag_f, fill=(196, 200, 218))
bn.convert("RGB").save(OUT / "banner.png", optimize=True)

prev = bn.crop((cx - safe_w // 2, cy - safe_h // 2, cx + safe_w // 2, cy + safe_h // 2)).convert("RGB")
prev.save(OUT / "banner_safe_preview.png")
print("ok", OUT)
