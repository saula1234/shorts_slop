"""Рендер ролика 1920×1080: таймлайн (карточки → полуходы → итоги) → кадры Pillow → ffmpeg.

Слева доска 8×8, справа панель: раунд и счёт, параметры луча с зарядом, «уверенность Stockfish»,
остаток чёрной армии и субтитры с подсветкой текущего слова (тайминги слов из edge-tts).
Под озвучку доска встаёт на паузу: реплика звучит сразу после «своего» полухода.
"""
from __future__ import annotations

import math
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import chess
import numpy as np
from PIL import Image, ImageDraw

from chess_slop import sfx
from chess_slop.sprites import ALIEN_GREEN, alien, font, sprite
from chess_slop.voice import SR, ffmpeg_bin, tts

W, H, FPS = 1920, 1080, 30
SQ = 116
BOARD = SQ * 8
BX, BY = 70, (H - BOARD) // 2
PX = BX + BOARD + 60
PW = W - PX - 56
LIGHT, DARK = (238, 216, 182), (176, 132, 98)
BG = (17, 18, 27)
CARD_BG = (30, 32, 47)
RED = (236, 76, 70)
ORANGE = (255, 170, 60)
GREY = (150, 156, 178)
MOVE_ANIM, QUIET_ANIM, BEAM_ANIM = 0.42, 0.30, 1.25
LINE_GAP = 0.22
MATE_SHOW = 3000


@dataclass
class Seg:
    kind: str                      # card | ply | end
    start: float
    rnd: int
    fen: str                       # позиция до полухода / показываемая
    dur: float = 0.0
    ply: dict | None = None
    idx: int = -1
    anim: float = 0.0
    title: str = ""
    subtitle: str = ""
    accent: tuple = (255, 255, 255)
    card_for: float | None = None  # сколько секунд показывать карточку (None — весь сегмент)
    score: tuple = (0, 0)
    eval_before: int = 0
    charge_before: int = 0
    white_moves_before: int = 0
    last_move: tuple | None = None  # (from, to, is_beam)


@dataclass
class Line:
    start: float
    audio: np.ndarray
    words: list[dict]
    text: str
    pages: list[list[int]] = field(default_factory=list)

    @property
    def dur(self) -> float:
        return len(self.audio) / SR


# ------------------------------------------------------------------ таймлайн

def build_timeline(ep: dict[str, Any], script: dict[str, Any], cache: Path):
    segs: list[Seg] = []
    lines: list[Line] = []
    sounds: list[tuple[float, str]] = []

    def say(texts: list[str], at: float) -> float:
        cur = at
        for tx in texts:
            a, w = tts(tx, cache)
            ln = Line(cur, a, w, tx)
            ln.pages = paginate(w)
            lines.append(ln)
            cur += ln.dur + LINE_GAP
        return cur

    t = 0.0
    score = [0, 0]
    r0 = ep["rounds"][0]
    g0 = r0["game"]
    intro = Seg("card", t, 0, g0["start_fen"], title="1 ALIEN vs STOCKFISH",
                subtitle="every win = NERF", accent=ALIEN_GREEN, card_for=3.0,
                eval_before=g0["plies"][0]["eval_white"], charge_before=r0["rules"]["charge_every"])
    end = say(script["intro"], t + 0.3)
    intro.dur = end - t + 0.3
    segs.append(intro)
    sounds.append((t, "whoosh"))
    t += intro.dur

    for ri, (r, rs) in enumerate(zip(ep["rounds"], script["rounds"])):
        g, rules = r["game"], r["rules"]
        ev = g["plies"][0]["eval_white"]
        charge = rules["charge_every"]
        card = Seg("card", t, ri, g["start_fen"], title=f"ROUND {r['no']}",
                   subtitle=r["nerf"] if ri else "starting stats", accent=ORANGE if ri else ALIEN_GREEN,
                   score=tuple(score), eval_before=ev, charge_before=charge)
        end = say(rs.get("intro", []), t + 0.5)
        card.dur = max(2.2, end - t + 0.2)
        segs.append(card)
        sounds.append((t, "whoosh"))
        t += card.dur

        comments = {c["ply"]: c["text"] for c in rs.get("comments", [])}
        plies = g["plies"]

        def busy(j: int) -> bool:
            if not 0 <= j < len(plies):
                return False
            q = plies[j]
            return q["kind"] == "beam" or bool(q["captured"]) or bool(q["note"]) or j in comments

        fen, last, wm = g["start_fen"], None, 0
        for i, p in enumerate(plies):
            beam = p["kind"] == "beam"
            quiet = not busy(i) and not busy(i + 1) and i > 1
            anim = BEAM_ANIM if beam else (QUIET_ANIM if quiet else MOVE_ANIM)
            s = Seg("ply", t, ri, fen, ply=p, idx=i, anim=anim, score=tuple(score), eval_before=ev,
                    charge_before=charge, white_moves_before=wm, last_move=last)
            if quiet:
                dur = anim + (0.05 if p["side"] == "white" else 0.12)
            else:
                dur = anim + (0.16 if p["side"] == "white" else 0.30)
            if i in comments:
                end = say([comments[i]], t + anim + 0.15)
                dur = max(dur, end - t + 0.1)
            if p["note"] in ("king_beamed", "checkmate", "alien_captured"):
                dur += 0.5
            s.dur = dur
            segs.append(s)
            if beam:
                sounds.append((t, "beam"))
            else:
                sounds.append((t + anim * 0.9, "capture" if p["captured"] else "move"))
            if p["note"] in ("check", "checkmate"):
                sounds.append((t + anim + 0.05, "check"))
            t += dur
            fen, ev, charge = p["fen_after"], p["eval_white"], p["charge"]
            last = (chess.parse_square(p["uci"][:2]), chess.parse_square(p["uci"][2:4]), beam)
            wm += p["side"] == "white"

        win = g["result"] == "alien_win"
        if win:
            score[0] += 1
        elif g["result"] == "stockfish_win":
            score[1] += 1
        final = ri == len(ep["rounds"]) - 1
        title = "ALIEN WINS" if win else ("STOCKFISH WINS" if g["result"] == "stockfish_win" else "DRAW")
        sub = ("king abducted" if g["reason"] == "king_beamed" else g["reason"].replace("_", " "))
        sub += "  ·  NERF INCOMING" if win and not final else ""
        e = Seg("end", t, ri, fen, title=title, subtitle=sub, accent=ALIEN_GREEN if win else RED,
                score=tuple(score), eval_before=ev, charge_before=charge, white_moves_before=wm, last_move=last)
        end = say(rs.get("outro", []), t + 0.6)
        e.dur = max(2.4, end - t + 0.3)
        segs.append(e)
        sounds.append((t, "win" if win else "lose"))
        t += e.dur

    lr = ep["rounds"][-1]
    out = Seg("card", t, len(ep["rounds"]) - 1, lr["game"]["plies"][-1]["fen_after"], title="FINAL SCORE",
              subtitle=f"ALIEN {score[0]}  –  {score[1]} STOCKFISH", accent=ALIEN_GREEN, score=tuple(score),
              eval_before=lr["game"]["plies"][-1]["eval_white"], charge_before=0)
    end = say(script.get("outro", []), t + 0.5)
    out.dur = end - t + 1.2
    segs.append(out)
    sounds.append((t, "whoosh"))
    return segs, lines, sounds


def paginate(words: list[dict], max_lines: int = 3) -> list[list[int]]:
    f = font("segoeuib.ttf", 50)
    maxw = PW - 70
    pages, cur, lines_n, x = [], [], 1, 0
    for i, w in enumerate(words):
        ww = f.getlength(w["text"] + " ")
        if x + ww > maxw and cur:
            lines_n += 1
            x = 0
            if lines_n > max_lines:
                pages.append(cur)
                cur, lines_n = [], 1
        cur.append(i)
        x += ww
    if cur:
        pages.append(cur)
    return pages


# ------------------------------------------------------------------ доска

def sq_xy(sq: int) -> tuple[int, int]:
    return BX + chess.square_file(sq) * SQ, BY + (7 - chess.square_rank(sq)) * SQ


def sq_center(sq: int) -> tuple[float, float]:
    x, y = sq_xy(sq)
    return x + SQ / 2, y + SQ / 2


_BASE: Image.Image | None = None


def base_left() -> Image.Image:
    global _BASE
    if _BASE is None:
        img = Image.new("RGBA", (PX, H), BG + (255,))
        d = ImageDraw.Draw(img)
        d.rounded_rectangle((BX - 14, BY - 14, BX + BOARD + 14, BY + BOARD + 14), 14, fill=(40, 30, 24))
        f = font("segoeuib.ttf", 20)
        for sq in chess.SQUARES:
            x, y = sq_xy(sq)
            light = (chess.square_file(sq) + chess.square_rank(sq)) % 2 == 1
            d.rectangle((x, y, x + SQ - 1, y + SQ - 1), fill=LIGHT if light else DARK)
            c = DARK if light else LIGHT
            if chess.square_rank(sq) == 0:
                d.text((x + SQ - 16, y + SQ - 26), "abcdefgh"[chess.square_file(sq)], font=f, fill=c)
            if chess.square_file(sq) == 0:
                d.text((x + 6, y + 4), str(chess.square_rank(sq) + 1), font=f, fill=c)
        _BASE = img
    return _BASE.copy()


def tint(img: Image.Image, sq: int, color: tuple, alpha: int) -> None:
    x, y = sq_xy(sq)
    ov = Image.new("RGBA", (SQ, SQ), color + (alpha,))
    img.alpha_composite(ov, (x, y))


def range_zone(img: Image.Image, alien_sq: int, rng: int, alpha: float = 1.0) -> None:
    f, r = chess.square_file(alien_sq), chess.square_rank(alien_sq)
    f0, f1, r0, r1 = max(0, f - rng), min(7, f + rng), max(0, r - rng), min(7, r + rng)
    x0, y0 = BX + f0 * SQ, BY + (7 - r1) * SQ
    x1, y1 = BX + (f1 + 1) * SQ, BY + (8 - r0) * SQ
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.rectangle((x0, y0, x1 - 1, y1 - 1), fill=ALIEN_GREEN + (int(48 * alpha),),
                outline=ALIEN_GREEN + (int(220 * alpha),), width=5)
    img.alpha_composite(ov)


def draw_pieces(img: Image.Image, board: chess.Board, skip: set[int] = frozenset()) -> None:
    for sq, pc in board.piece_map().items():
        if sq not in skip:
            img.alpha_composite(sprite(pc.color, pc.piece_type, SQ), sq_xy(sq))


def paste_sprite(img: Image.Image, spr: Image.Image, cx: float, cy: float, scale: float = 1.0,
                 alpha: float = 1.0) -> None:
    if scale <= 0.02 or alpha <= 0.01:
        return
    s = max(2, int(SQ * scale))
    sp = spr.resize((s, s), Image.BILINEAR) if s != spr.width else spr
    if alpha < 1:
        sp = sp.copy()
        a = sp.getchannel("A").point(lambda v: int(v * alpha))
        sp.putalpha(a)
    img.alpha_composite(sp, (int(cx - s / 2), int(cy - s / 2)))


def ease(x: float) -> float:
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def clamp01(x: float) -> float:
    return min(1.0, max(0.0, x))


def alien_sq(board: chess.Board) -> int | None:
    return next(iter(board.pieces(chess.QUEEN, chess.WHITE)), None)


def check_glow(img: Image.Image, board: chess.Board) -> None:
    if board.is_check():
        k = board.king(board.turn)
        if k is not None:
            tint(img, k, RED, 150)


def render_left(seg: Seg, tl: float, rules: dict, ep_round: dict) -> Image.Image:
    img = base_left()
    if seg.kind == "ply":
        p = seg.ply
        before, after = chess.Board(seg.fen), chess.Board(p["fen_after"])
        frm, to = chess.parse_square(p["uci"][:2]), chess.parse_square(p["uci"][2:4])
        q = tl / seg.anim if seg.anim else 1.0
        if q >= 1:
            col = ALIEN_GREEN if p["kind"] == "beam" else (246, 235, 114)
            tint(img, frm, col, 110)
            tint(img, to, col, 110)
            check_glow(img, after)
            a = alien_sq(after)
            if a is not None and p["charge"] >= rules["charge_every"]:
                range_zone(img, a, rules["beam_range"])
            draw_pieces(img, after)
            if p["note"] in ("king_beamed", "checkmate", "alien_captured"):
                flash = clamp01(1 - (tl - seg.anim) / 0.6)
                if flash > 0:
                    img.alpha_composite(Image.new("RGBA", img.size, (255, 255, 255, int(120 * flash))))
            return img.convert("RGB")
        if seg.last_move:
            lf, lt, lb = seg.last_move
            col = ALIEN_GREEN if lb else (246, 235, 114)
            fade = 1 - ease(q * 2)
            tint(img, lf, col, int(110 * fade))
            tint(img, lt, col, int(110 * fade))
        if p["kind"] == "beam":
            draw_beam(img, before, frm, to, q, rules)
        else:
            draw_move(img, before, after, chess.Move.from_uci(p["uci"]), q)
        return img.convert("RGB")

    board = chess.Board(seg.fen)
    if seg.last_move:
        lf, lt, lb = seg.last_move
        col = ALIEN_GREEN if lb else (246, 235, 114)
        tint(img, lf, col, 110)
        tint(img, lt, col, 110)
    check_glow(img, board)
    a = alien_sq(board)
    if a is not None and seg.charge_before >= rules["charge_every"] and seg.kind == "card":
        range_zone(img, a, rules["beam_range"])
    draw_pieces(img, board)
    alpha = card_alpha(seg, tl)
    if alpha > 0:
        draw_card(img, seg.title, seg.subtitle, seg.accent, alpha)
    return img.convert("RGB")


def card_alpha(seg: Seg, tl: float) -> float:
    span = seg.card_for if seg.card_for is not None else seg.dur
    return clamp01(tl / 0.25) * clamp01((span - tl) / 0.3)


def draw_move(img: Image.Image, before: chess.Board, after: chess.Board, mv: chess.Move, q: float) -> None:
    movers = [(mv.from_square, mv.to_square, before.piece_at(mv.from_square))]
    if before.is_castling(mv):
        rank = chess.square_rank(mv.from_square)
        if chess.square_file(mv.to_square) == 6:
            movers.append((chess.square(7, rank), chess.square(5, rank), before.piece_at(chess.square(7, rank))))
        else:
            movers.append((chess.square(0, rank), chess.square(3, rank), before.piece_at(chess.square(0, rank))))
    from_sqs = {m[0] for m in movers}
    captured = [sq for sq, pc in before.piece_map().items()
                if sq not in from_sqs and after.piece_at(sq) != pc]
    draw_pieces(img, before, skip=from_sqs | set(captured))
    e = ease(q)
    for sq in captured:
        pc = before.piece_at(sq)
        cx, cy = sq_center(sq)
        paste_sprite(img, sprite(pc.color, pc.piece_type, SQ), cx, cy, 1.0, 1 - clamp01((q - 0.7) / 0.3))
    for f, t_, pc in movers:
        (x0, y0), (x1, y1) = sq_center(f), sq_center(t_)
        lift = 1 + 0.08 * math.sin(math.pi * e)
        paste_sprite(img, sprite(pc.color, pc.piece_type, SQ), x0 + (x1 - x0) * e, y0 + (y1 - y0) * e, lift)


def draw_beam(img: Image.Image, before: chess.Board, a_sq: int, t_sq: int, q: float, rules: dict) -> None:
    range_zone(img, a_sq, rules["beam_range"], alpha=1 - clamp01((q - 0.75) / 0.25))
    victim = before.piece_at(t_sq)
    draw_pieces(img, before, skip={t_sq})
    (ax, ay), (tx, ty) = sq_center(a_sq), sq_center(t_sq)
    grow = ease(q / 0.18)
    fade = 1 - clamp01((q - 0.8) / 0.2)
    ex, ey = ax + (tx - ax) * grow, ay + (ty - ay) * grow
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    pulse = 1 + 0.15 * math.sin(q * 40)
    for w, al, col in ((60, 40, ALIEN_GREEN), (36, 80, ALIEN_GREEN), (18, 170, (170, 255, 150)), (7, 255, (245, 255, 240))):
        d.line((ax, ay, ex, ey), fill=col + (int(al * fade),), width=int(w * pulse))
    if grow >= 1:
        r = 62 * pulse
        d.ellipse((tx - r, ty - r, tx + r, ty + r), fill=ALIEN_GREEN + (int(70 * fade),))
    img.alpha_composite(ov)
    if victim is not None:
        k = ease((q - 0.2) / 0.6)
        vx, vy = tx + (ax - tx) * k * 0.85, ty + (ay - ty) * k * 0.85
        paste_sprite(img, sprite(victim.color, victim.piece_type, SQ), vx, vy, 1 - 0.9 * k, 1 - 0.5 * k)
    # инопланетянин поверх луча
    paste_sprite(img, alien(SQ), ax, ay, 1 + 0.12 * math.sin(math.pi * clamp01(q / 0.9)))


def draw_card(img: Image.Image, title: str, subtitle: str, accent: tuple, alpha: float) -> None:
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    size = 104
    while size > 60 and d.textlength(title, font=font("impact.ttf", size)) > BOARD - 160:
        size -= 4
    ft, fs = font("impact.ttf", size), font("segoeuib.ttf", 42)
    cx, cy = BX + BOARD / 2, BY + BOARD / 2
    tw = max(d.textlength(title, font=ft), d.textlength(subtitle, font=fs)) + 90
    bw, bh = min(BOARD - 40, max(640, tw)), 270
    d.rounded_rectangle((cx - bw / 2, cy - bh / 2, cx + bw / 2, cy + bh / 2), 26,
                        fill=(12, 13, 20, int(225 * alpha)), outline=accent + (int(255 * alpha),), width=5)
    d.text((cx, cy - 38), title, font=ft, fill=accent + (int(255 * alpha),), anchor="mm")
    d.text((cx, cy + 72), subtitle, font=fs, fill=(240, 240, 245, int(255 * alpha)), anchor="mm")
    img.alpha_composite(ov)


# ------------------------------------------------------------------ панель

def confidence(ev: float) -> int:
    """«Уверенность Stockfish» в победе чёрных: мягкая шкала, чтобы полоска жила (а не 99% всю партию)."""
    return int(round(50 + 50 * math.tanh(-ev / 1200)))


def panel_state(seg: Seg, tl: float, ep: dict) -> tuple:
    r = ep["rounds"][seg.rnd]
    rules = r["rules"]
    ev, charge, wm = seg.eval_before, seg.charge_before, seg.white_moves_before
    fen = seg.fen
    if seg.kind == "ply":
        p = seg.ply
        target = max(-MATE_SHOW, min(MATE_SHOW, p["eval_white"]))
        k = ease((tl - seg.anim * 0.6) / 0.6)
        ev = ev + (target - ev) * k
        if tl >= seg.anim:
            charge = p["charge"]
            fen = p["fen_after"]
            wm += p["side"] == "white"
    ev = max(-MATE_SHOW, min(MATE_SHOW, ev))
    bd = chess.Board(fen)
    black = sum(1 for pc in bd.piece_map().values() if pc.color == chess.BLACK)
    if alien_sq(bd) is None:
        charge = -1  # пришельца съели — луча больше нет
    n_rounds = len(ep["rounds"])
    return (r["no"], n_rounds, r["nerf"] if seg.rnd else "starting stats", rules["beam_range"], charge,
            rules["charge_every"], confidence(ev), int(round(ev / 10)), black, seg.score, wm)


def render_panel(st: tuple, cap: tuple, lines: list[Line]) -> Image.Image:
    (rno, nr, nerf, rng, charge, every, conf, ev10, black, score, wm) = st
    img = Image.new("RGBA", (W - PX, H), BG + (255,))
    d = ImageDraw.Draw(img)
    x0, w = 0, PW
    big, lab, val = font("impact.ttf", 70), font("segoeui.ttf", 24), font("segoeuib.ttf", 38)

    # A: раунд и счёт
    y = BY
    d.rounded_rectangle((x0, y, x0 + w, y + 150), 18, fill=CARD_BG)
    d.text((x0 + 26, y + 10), f"ROUND {rno}/{nr}", font=big, fill=(255, 255, 255))
    d.text((x0 + 28, y + 100), nerf.upper(), font=font("segoeuib.ttf", 28), fill=ORANGE if rno > 1 else GREY)
    sx = x0 + w - 26
    d.text((sx, y + 46), f"{score[0]} : {score[1]}", font=big, fill=(255, 255, 255), anchor="ra")
    d.text((sx - 120, y + 16), "ALIEN", font=font("segoeuib.ttf", 22), fill=ALIEN_GREEN, anchor="ra")
    d.text((sx, y + 16), "SF", font=font("segoeuib.ttf", 22), fill=RED, anchor="ra")

    # B: инопланетянин и луч
    y = BY + 170
    d.rounded_rectangle((x0, y, x0 + w, y + 180), 18, fill=CARD_BG)
    img.alpha_composite(alien(112), (x0 + 22, y + 34))
    d.text((x0 + 158, y + 20), "BEAM RANGE", font=lab, fill=GREY)
    d.text((x0 + 158, y + 46), f"{rng} SQUARE{'S' if rng > 1 else ''}", font=val, fill=(255, 255, 255))
    d.text((x0 + 158, y + 98), "RECHARGE", font=lab, fill=GREY)
    d.text((x0 + 158, y + 124), f"EVERY {every} MOVES", font=val, fill=(255, 255, 255))
    mx, mw = x0 + 470, w - 470 - 26
    d.text((mx, y + 20), "BEAM CHARGE", font=lab, fill=GREY)
    gap = 8
    segw = (mw - gap * (every - 1)) / max(1, every)
    ready = charge >= every
    dead = charge < 0
    for i in range(every):
        sx0 = mx + i * (segw + gap)
        fill = ALIEN_GREEN if i < charge else (55, 58, 78)
        d.rounded_rectangle((sx0, y + 58, sx0 + segw, y + 96), 8, fill=fill)
    if dead:
        d.text((mx, y + 112), "ALIEN LOST", font=font("impact.ttf", 46), fill=RED)
    else:
        d.text((mx, y + 112), "READY!" if ready else f"CHARGING {charge}/{every}",
               font=font("impact.ttf", 46) if ready else val, fill=ALIEN_GREEN if ready else GREY)

    # C: уверенность Stockfish
    y = BY + 370
    d.rounded_rectangle((x0, y, x0 + w, y + 150), 18, fill=CARD_BG)
    d.text((x0 + 26, y + 20), "STOCKFISH CONFIDENCE", font=lab, fill=GREY)
    ev_txt = ("eval: mate" if ev10 >= 0 else "eval: mated") if abs(ev10) >= MATE_SHOW // 10 else f"eval {ev10 / 10:+.1f}"
    d.text((x0 + 26, y + 50), ev_txt, font=font("segoeui.ttf", 22), fill=(110, 116, 140))
    d.text((x0 + w - 26, y + 6), f"{conf}%", font=font("impact.ttf", 76), fill=RED if conf >= 50 else ALIEN_GREEN,
           anchor="ra")
    bx0, bx1, by0 = x0 + 26, x0 + w - 26, y + 100
    d.rounded_rectangle((bx0, by0, bx1, by0 + 30), 12, fill=(55, 58, 78))
    fillw = (bx1 - bx0) * conf / 100
    if fillw > 6:
        d.rounded_rectangle((bx0, by0, bx0 + fillw, by0 + 30), 12, fill=RED)

    # D: армия и ход
    y = BY + 540
    d.rounded_rectangle((x0, y, x0 + w, y + 74), 18, fill=CARD_BG)
    d.text((x0 + 26, y + 18), "BLACK ARMY", font=lab, fill=GREY)
    d.text((x0 + 190, y + 10), f"{black}/16", font=val, fill=(255, 255, 255))
    d.text((x0 + w - 26, y + 10), f"MOVE {max(1, wm)}", font=val, fill=(255, 255, 255), anchor="ra")

    # E: субтитры
    y = BY + 634
    d.rounded_rectangle((x0, y, x0 + w, BY + BOARD), 18, fill=(10, 11, 17))
    li, pi, wi = cap
    if li >= 0:
        ln = lines[li]
        page = ln.pages[pi]
        f = font("segoeuib.ttf", 50)
        rows, cur, x = [], [], 0
        for i in page:
            ww = f.getlength(ln.words[i]["text"] + " ")
            if x + ww > w - 70 and cur:
                rows.append(cur)
                cur, x = [], 0
            cur.append(i)
            x += ww
        rows.append(cur)
        box_h = BY + BOARD - y
        yy = y + (box_h - len(rows) * 66) / 2
        for row in rows:
            xx = x0 + 35
            for i in row:
                txt = ln.words[i]["text"]
                col = ALIEN_GREEN if i == wi else (255, 255, 255)
                d.text((xx, yy), txt, font=f, fill=col, stroke_width=2, stroke_fill=(0, 0, 0))
                xx += f.getlength(txt + " ")
            yy += 66
    return img.convert("RGB")


def caption_state(lines: list[Line], t: float, hint: int) -> tuple[tuple, int]:
    i = hint
    while i + 1 < len(lines) and lines[i + 1].start <= t:
        i += 1
    if i < 0 or i >= len(lines):
        return (-1, 0, -1), i
    ln = lines[i]
    if t < ln.start or t > ln.start + ln.dur + 0.25:
        return (-1, 0, -1), i
    rel = t - ln.start
    wi = -1
    for k, w in enumerate(ln.words):
        if w["t0"] <= rel:
            wi = k
    pi = 0
    for k, pg in enumerate(ln.pages):
        if wi >= pg[0]:
            pi = k
    return (i, pi, wi), i


# ------------------------------------------------------------------ звук

def mix_audio(lines: list[Line], sounds: list[tuple[float, str]], total: float) -> np.ndarray:
    n = int(total * SR) + SR
    voice = np.zeros(n, dtype=np.float32)
    for ln in lines:
        s = int(ln.start * SR)
        voice[s:s + len(ln.audio)] += ln.audio[: n - s]
    fx = np.zeros(n, dtype=np.float32)
    gains = {"move": 0.35, "capture": 0.5, "beam": 0.45, "check": 0.4, "win": 0.5, "lose": 0.5, "whoosh": 0.5}
    for t, name in sounds:
        x = sfx.get(name) * gains[name]
        s = int(t * SR)
        fx[s:s + len(x)] += x[: max(0, n - s)]
    music = sfx.pad(total)[:n] * 0.06
    # приглушаем музыку под голосом
    act = np.abs(voice) > 0.01
    win = SR // 4
    env = np.convolve(act.astype(np.float32), np.ones(win, dtype=np.float32) / win, mode="same")
    music *= 1 - 0.5 * np.clip(env * 3, 0, 1)
    out = voice + fx + music
    peak = np.abs(out).max()
    return out / peak * 0.95 if peak > 0.95 else out


def write_wav(path: Path, x: np.ndarray) -> None:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())


# ------------------------------------------------------------------ сборка

class Renderer:
    def __init__(self, ep: dict, script: dict, work: Path):
        self.ep, self.script, self.work = ep, script, work
        self.segs, self.lines, self.sounds = build_timeline(ep, script, work / "tts")
        self.total = self.segs[-1].start + self.segs[-1].dur

    def _seg_at(self, t: float, hint: int) -> int:
        i = hint
        while i + 1 < len(self.segs) and self.segs[i + 1].start <= t:
            i += 1
        return i

    def frame(self, t: float) -> Image.Image:
        si = self._seg_at(t, 0)
        s = self.segs[si]
        tl = t - s.start
        rules = self.ep["rounds"][s.rnd]["rules"]
        frame = Image.new("RGB", (W, H), BG)
        frame.paste(render_left(s, tl, rules, self.ep["rounds"][s.rnd]), (0, 0))
        cap, _ = caption_state(self.lines, t, -1)
        frame.paste(render_panel(panel_state(s, tl, self.ep), cap, self.lines), (PX, 0))
        return frame

    def stills(self, times: list[float], out: Path) -> list[Path]:
        out.mkdir(parents=True, exist_ok=True)
        paths = []
        for t in times:
            p = out / f"still_{t:07.2f}.png"
            self.frame(t).save(p)
            paths.append(p)
        return paths

    def render(self, out_mp4: Path, t0: float = 0.0, t1: float | None = None) -> Path:
        t1 = min(self.total, t1 or self.total)
        audio = mix_audio(self.lines, self.sounds, self.total)
        wav = self.work / "mix.wav"
        write_wav(wav, audio[int(t0 * SR): int(t1 * SR)])
        cmd = [ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
               "-r", str(FPS), "-i", "-", "-i", str(wav), "-map", "0:v", "-map", "1:a",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "19", "-pix_fmt", "yuv420p",
               "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k", "-ar", str(SR),
               "-movflags", "+faststart", "-shortest", str(out_mp4)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        frame = Image.new("RGB", (W, H), BG)
        si, li = 0, -1
        lkey = rkey = None
        buf = b""
        n0, n1 = int(t0 * FPS), int(t1 * FPS)
        for n in range(n0, n1):
            t = n / FPS
            si = self._seg_at(t, si)
            s = self.segs[si]
            tl = t - s.start
            rules = self.ep["rounds"][s.rnd]["rules"]
            if s.kind == "ply":
                k = (si, "static") if tl >= s.anim + 0.6 else None
            else:
                k = (si, round(card_alpha(s, tl) * 24))
            changed = False
            if k is None or k != lkey:
                frame.paste(render_left(s, tl, rules, self.ep["rounds"][s.rnd]), (0, 0))
                lkey, changed = k, True
            cap, li = caption_state(self.lines, t, li)
            st = panel_state(s, tl, self.ep)
            rk = (st, cap)
            if rk != rkey:
                frame.paste(render_panel(st, cap, self.lines), (PX, 0))
                rkey, changed = rk, True
            if changed or not buf:
                buf = frame.tobytes()
            proc.stdin.write(buf)
            if n % (FPS * 30) == 0:
                print(f"  {t:6.1f}/{t1:.0f} s", flush=True)
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("ffmpeg завершился с ошибкой")
        return out_mp4
