"""Usage: python scripts/make_branding.py data/branding
РђРІР°С‚Р°СЂ (800x800) Рё С€Р°РїРєР° (2560x1440, Р±РµР·РѕРїР°СЃРЅР°СЏ Р·РѕРЅР° 1546x423) РґР»СЏ РєР°РЅР°Р»Р° Clipped Mid-Stream."""
import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(sys.argv[1])
OUT.mkdir(parents=True, exist_ok=True)

BG1, BG2 = (14, 14, 22), (34, 24, 58)   # С‚С‘РјРЅС‹Р№ СЃРёРЅРµ-С„РёРѕР»РµС‚РѕРІС‹Р№ РіСЂР°РґРёРµРЅС‚
YELLOW = (255, 228, 0)                   # РєР°Рє РїРѕРґСЃРІРµС‚РєР° СЃР»РѕРІ РІ РЅР°С€РёС… СЃСѓР±С‚РёС‚СЂР°С…
WHITE = (245, 245, 250)
BLACK_FONT = "C:/Windows/Fonts/ariblk.ttf"
UI_BOLD = "C:/Windows/Fonts/segoeuib.ttf"


def gradient(w, h):
    img = Image.new("RGB", (w, h), BG1)
    px = img.load()
    for y in range(h):
        for x in range(0, w, 1):
            t = (x / w * 0.6 + y / h * 0.4)
            px[x, y] = tuple(int(BG1[i] + (BG2[i] - BG1[i]) * t) for i in range(3))
    return img


def play_with_cut(size, color=YELLOW):
    """РўСЂРµСѓРіРѕР»СЊРЅРёРє В«playВ» СЃ С‚РѕРЅРєРёРј РґРёР°РіРѕРЅР°Р»СЊРЅС‹Рј В«СЃСЂРµР·РѕРјВ» вЂ” В«РІС‹СЂРµР·Р°РЅРЅС‹Р№ РјРѕРјРµРЅС‚В».
    Р РёСЃСѓРµРј РІ 4x Рё СѓРјРµРЅСЊС€Р°РµРј вЂ” РіР»Р°РґРєРёРµ РєСЂР°СЏ."""
    k = 4
    s = size * k
    layer = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(layer)
    # РѕРїС‚РёС‡РµСЃРєРёР№ С†РµРЅС‚СЂ: С‚СЂРµСѓРіРѕР»СЊРЅРёРє С‡СѓС‚СЊ СЃРјРµС‰С‘РЅ РІРїСЂР°РІРѕ, РєР°Рє Сѓ Р»РѕРіРѕС‚РёРїРѕРІ-В«РїР»РµРµРІВ»
    tri = [(s * 0.27, s * 0.18), (s * 0.27, s * 0.82), (s * 0.83, s * 0.50)]
    d.polygon(tri, fill=color)
    # С‚РѕРЅРєРёР№ РґРёР°РіРѕРЅР°Р»СЊРЅС‹Р№ СЂР°Р·СЂРµР· С‡РµСЂРµР· РІРµСЃСЊ С‚СЂРµСѓРіРѕР»СЊРЅРёРє
    d.polygon([(0, s * 0.62), (s, s * 0.40), (s, s * 0.455), (0, s * 0.675)], fill=(0, 0, 0, 0))
    return layer.resize((size, size), Image.LANCZOS)


def glow(img_rgba, radius, color=YELLOW, strength=0.55):
    a = img_rgba.getchannel("A").filter(ImageFilter.GaussianBlur(radius))
    a = a.point(lambda v: int(v * strength))
    g = Image.new("RGBA", img_rgba.size, color + (0,))
    g.putalpha(a)
    return g


# ---------- Р°РІР°С‚Р°СЂ 800x800 (YouTube РѕР±СЂРµР¶РµС‚ РєСЂСѓРіРѕРј) ----------
A = 800
avatar = gradient(A, A).convert("RGBA")
icon = play_with_cut(560)
pos = ((A - 560) // 2, (A - 560) // 2)
glow_layer = Image.new("RGBA", (A, A), (0, 0, 0, 0))
glow_layer.paste(glow(icon, 30), pos, glow(icon, 30))
avatar.alpha_composite(glow_layer)
avatar.alpha_composite(icon, pos)
avatar.convert("RGB").save(OUT / "avatar.png", optimize=True)

# ---------- С€Р°РїРєР° 2560x1440 ----------
W, H = 2560, 1440
banner = gradient(W, H).convert("RGBA")
# Р»С‘РіРєРёРµ РґРёР°РіРѕРЅР°Р»СЊРЅС‹Рµ В«РїРѕР»РѕСЃС‹-РєР°РґСЂС‹В» РЅР° С„РѕРЅРµ вЂ” РѕС‚РґРµР»СЊРЅС‹Рј СЃР»РѕРµРј, С‡С‚РѕР±С‹ РїСЂРѕР·СЂР°С‡РЅРѕСЃС‚СЊ СЃРјРµС€РёРІР°Р»Р°СЃСЊ
stripes = Image.new("RGBA", (W, H), (0, 0, 0, 0))
sd = ImageDraw.Draw(stripes)
for i in range(-H, W, 160):
    sd.line([(i, H), (i + H, 0)], fill=(255, 255, 255, 9), width=36)
banner.alpha_composite(stripes)
d = ImageDraw.Draw(banner)

safe_w, safe_h = 1546, 423
cx, cy = W // 2, H // 2
title_font = ImageFont.truetype(BLACK_FONT, 104)
tag_font = ImageFont.truetype(UI_BOLD, 46)

icon_s = 190
b_icon = play_with_cut(icon_s)
part1, part2 = "CLIPPED ", "MID-STREAM"
w1 = d.textlength(part1, font=title_font)
w2 = d.textlength(part2, font=title_font)
gap = 10
icon_vis = icon_s * 0.62  # РІРёРґРёРјР°СЏ С€РёСЂРёРЅР° С‚СЂРµСѓРіРѕР»СЊРЅРёРєР° РІРЅСѓС‚СЂРё РєРІР°РґСЂР°С‚Р° РёРєРѕРЅРєРё
total = icon_vis + gap + w1 + w2
assert total < safe_w - 60, total
x0 = cx - total / 2
bbox = d.textbbox((0, 0), "C", font=title_font)
cap_h = bbox[3] - bbox[1]
y_title = cy - 70
icon_xy = (int(x0 - icon_s * 0.24), int(y_title + bbox[1] + cap_h / 2 - icon_s / 2))
banner.alpha_composite(glow(b_icon, 16), icon_xy)
banner.alpha_composite(b_icon, icon_xy)
tx = x0 + icon_vis + gap
d.text((tx, y_title), part1, font=title_font, fill=WHITE)
d.text((tx + w1, y_title), part2, font=title_font, fill=YELLOW)
tag = "the best moments from live streams, every day"
tw = d.textlength(tag, font=tag_font)
d.text((cx - tw / 2, cy + 70), tag, font=tag_font, fill=(190, 190, 210))
banner.convert("RGB").save(OUT / "banner.png", optimize=True)

# РїСЂРµРІСЊСЋ Р±РµР·РѕРїР°СЃРЅРѕР№ Р·РѕРЅС‹ (С‡С‚Рѕ СѓРІРёРґСЏС‚ РЅР° С‚РµР»РµС„РѕРЅРµ)
prev = banner.crop((cx - safe_w // 2, cy - safe_h // 2, cx + safe_w // 2, cy + safe_h // 2)).convert("RGB")
prev.save(OUT / "banner_safe_preview.png")
print("ok", OUT)
