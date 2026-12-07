"""Рендер ролика 1920×1080: таймлайн (карточки → полуходы → итоги) → кадры Pillow → ffmpeg.

Слева доска 8×8, справа панель: раунд и счёт, параметры луча с зарядом, «уверенность Stockfish»,
остаток чёрной армии и субтитры с подсветкой текущего слова (тайминги слов из edge-tts).
Под озвучку доска встаёт на паузу: реплика звучит сразу после «своего» полухода.
"""
from __future__ import annotations

import math
import re
import subprocess
import wave
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import chess
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from chess_slop import sfx
import random

from chess_slop.sprites import ALIEN_GREEN, VILLAIN_PURPLE, alien, bomb_pawn, font, minion, piece, sprite, villain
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
MOVE_ANIM, QUIET_ANIM, BEAM_ANIM, BLAST_ANIM = 0.42, 0.30, 1.25, 1.35
BOMB_ACC = (255, 186, 64)
VARIANT = "alien"  # выставляет Renderer по episode.json


def accent() -> tuple:
    return {"bomb": BOMB_ACC, "villain": VILLAIN_PURPLE}.get(VARIANT, ALIEN_GREEN)


def hero() -> str:
    return {"bomb": "BOMBS", "villain": "ENDGAME"}.get(VARIANT, "ALIEN")


SPECIAL_KINDS = ("beam", "control")


def special(p: dict) -> bool:
    return p["kind"] in SPECIAL_KINDS or bool(p.get("blasts"))


def marks(p: dict) -> tuple:
    """Помеченные клетки после полухода: бомбы (bomb) или миньоны (villain)."""
    return tuple(p.get("bombs", p.get("minions", ())))


def rng_of(rules: dict) -> int:
    return rules.get("beam_range", rules.get("control_range", 0))


END_REASON = {"king_beamed": "king abducted", "king_exploded": "king blown up",
              "king_controlled": "king mind-controlled",
              "self_destruct": "own king caught in the blast", "king_exposed": "blast left the king exposed"}
BIG_NOTES = ("king_beamed", "checkmate", "alien_captured", "king_exploded", "self_destruct", "king_exposed",
             "king_controlled")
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
    bombs: tuple = ()                # бомбы до полухода (имена клеток), вариант bomb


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

def pick_teaser(ep: dict[str, Any]) -> tuple[int, int] | None:
    """Cold open: самый зрелищный взрыв выпуска (взорван король, больше всего уничтоженных). (раунд, полуход)."""
    best, key = None, None
    for ri, r in enumerate(ep["rounds"]):
        for j, p in enumerate(r["game"]["plies"]):
            if not (p.get("blasts") or p["kind"] == "control"):
                continue
            k = (p["note"] in ("king_exploded", "king_controlled"), len(p.get("destroyed", [])), -ri)
            if key is None or k > key:
                best, key = (ri, j), k
    return best


def _ply_anim(p: dict, quiet: bool) -> float:
    if p["kind"] in SPECIAL_KINDS:
        return BEAM_ANIM
    if p.get("blasts"):
        return (MOVE_ANIM if p["kind"] == "move" else 0.0) + BLAST_ANIM
    return QUIET_ANIM if quiet else MOVE_ANIM


def _ply_sounds(sounds: list, t: float, p: dict, anim: float) -> None:
    if p["kind"] in SPECIAL_KINDS:
        sounds.append((t, p["kind"]))
    elif p.get("blasts"):
        mv = MOVE_ANIM if p["kind"] == "move" else 0.0
        if mv:
            sounds.append((t + mv * 0.9, "capture"))
        sounds.append((t + mv, "boom"))
    else:
        sounds.append((t + anim * 0.9, "capture" if p["captured"] else "move"))
    if p["note"] in ("check", "checkmate"):
        sounds.append((t + anim + 0.05, "check"))


def _ev_after(p: dict) -> float:
    if p["note"] in ("king_exploded", "king_exposed"):
        return MATE_SHOW
    if p["note"] == "self_destruct":
        return -MATE_SHOW
    return p["eval_white"]


def build_timeline(ep: dict[str, Any], script: dict[str, Any], cache: Path):
    segs: list[Seg] = []
    lines: list[Line] = []
    sounds: list[tuple[float, str]] = []
    bomb = ep.get("variant") == "bomb"

    def say(texts: list[str], at: float) -> float:
        cur = at
        for tx in texts:
            a, w = tts(tx, cache)
            ln = Line(cur, a, w, tx)
            ln.pages = paginate(w)
            lines.append(ln)
            cur += ln.dur + LINE_GAP
        return cur

    def charge0(rules: dict) -> int:
        return rules.get("charge_every", 0)

    t = 0.0
    score = [0, 0]
    r0 = ep["rounds"][0]
    g0 = r0["game"]

    # cold open: флэшфорвард к лучшему взрыву, поверх — хук
    tz = pick_teaser(ep) if script.get("cold_open") else None
    if tz:
        ri, j = tz
        r = ep["rounds"][ri]
        g = r["game"]
        sc = (sum(x["game"]["result"] == "alien_win" for x in ep["rounds"][:ri]),
              sum(x["game"]["result"] == "stockfish_win" for x in ep["rounds"][:ri]))
        i0 = max(0, j - 3)
        prev = g["plies"][i0 - 1] if i0 else None
        fen = prev["fen_after"] if prev else g["start_fen"]
        bombs = marks(prev) if prev else tuple(g.get("start_bombs", ()))
        ev = prev["eval_white"] if prev else g["plies"][0]["eval_white"]
        voice_end = say(script["cold_open"], t + 0.25)
        last = None
        wm = sum(1 for q in g["plies"][:i0] if q["side"] == "white")
        for i in range(i0, j + 1):
            p = g["plies"][i]
            anim = _ply_anim(p, False)
            s = Seg("ply", t, ri, fen, ply=p, idx=i, anim=anim, score=sc, eval_before=ev, last_move=last,
                    bombs=bombs, charge_before=charge0(r["rules"]), white_moves_before=wm)
            s.dur = anim + (0.12 if p["side"] == "white" else 0.25)
            if i == j:
                s.dur = max(anim + 0.9, voice_end - t + 0.3)
            segs.append(s)
            _ply_sounds(sounds, t, p, anim)
            t += s.dur
            fen, ev, bombs = p["fen_after"], _ev_after(p), marks(p)
            last = (chess.parse_square(p["uci"][:2]), chess.parse_square(p["uci"][2:4]), special(p))
            wm += p["side"] == "white"

    title = f"{r0['rules']['bombs']} BOMBS vs STOCKFISH" if bomb else         f"{hero()} vs STOCKFISH" if VARIANT == "villain" else f"1 {hero()} vs STOCKFISH"
    intro = Seg("card", t, 0, g0["start_fen"], title=title,
                subtitle="every win = NERF", accent=accent(), card_for=3.0,
                eval_before=g0["plies"][0]["eval_white"], charge_before=charge0(r0["rules"]),
                bombs=tuple(g0.get("start_bombs", ())))
    end = say(script["intro"], t + 0.3)
    intro.dur = end - t + 0.3
    segs.append(intro)
    sounds.append((t, "whoosh"))
    t += intro.dur

    for ri, (r, rs) in enumerate(zip(ep["rounds"], script["rounds"])):
        g, rules = r["game"], r["rules"]
        ev = g["plies"][0]["eval_white"]
        charge = charge0(rules)
        bombs = tuple(g.get("start_bombs", ()))
        card = Seg("card", t, ri, g["start_fen"], title=f"ROUND {r['no']}",
                   subtitle=r["nerf"] if ri else "starting stats", accent=ORANGE if ri else accent(),
                   score=tuple(score), eval_before=ev, charge_before=charge, bombs=bombs)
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
            return special(q) or bool(q["captured"]) or bool(q["note"]) \
                or j in comments

        fen, last, wm = g["start_fen"], None, 0
        for i, p in enumerate(plies):
            quiet = not busy(i) and not busy(i + 1) and i > 1
            anim = _ply_anim(p, quiet)
            s = Seg("ply", t, ri, fen, ply=p, idx=i, anim=anim, score=tuple(score), eval_before=ev,
                    charge_before=charge, white_moves_before=wm, last_move=last, bombs=bombs)
            if quiet:
                dur = anim + (0.05 if p["side"] == "white" else 0.12)
            else:
                dur = anim + (0.16 if p["side"] == "white" else 0.30)
            if i in comments:
                end = say([comments[i]], t + anim + 0.15)
                dur = max(dur, end - t + 0.1)
            if p["note"] in BIG_NOTES:
                dur += 0.5
            s.dur = dur
            segs.append(s)
            _ply_sounds(sounds, t, p, anim)
            t += dur
            fen, ev, charge = p["fen_after"], _ev_after(p), p["charge"]
            bombs = marks(p)
            last = (chess.parse_square(p["uci"][:2]), chess.parse_square(p["uci"][2:4]), special(p))
            wm += p["side"] == "white"

        win = g["result"] == "alien_win"
        if win:
            score[0] += 1
        elif g["result"] == "stockfish_win":
            score[1] += 1
        final = ri == len(ep["rounds"]) - 1
        title = f"{hero()} WIN{'' if bomb else 'S'}" if win else \
            ("STOCKFISH WINS" if g["result"] == "stockfish_win" else "DRAW")
        sub = END_REASON.get(g["reason"], g["reason"].replace("_", " "))
        sub += "  ·  NERF INCOMING" if win and not final else ""
        e = Seg("end", t, ri, fen, title=title, subtitle=sub, accent=accent() if win else RED,
                score=tuple(score), eval_before=ev, charge_before=charge, white_moves_before=wm, last_move=last,
                bombs=bombs)
        end = say(rs.get("outro", []), t + 0.6)
        e.dur = max(2.4, end - t + 0.3)
        segs.append(e)
        sounds.append((t, "win" if win else "lose"))
        t += e.dur

    lr = ep["rounds"][-1]
    lp = lr["game"]["plies"][-1]
    out = Seg("card", t, len(ep["rounds"]) - 1, lp["fen_after"], title="FINAL SCORE",
              subtitle=f"{hero()} {score[0]}  –  {score[1]} STOCKFISH", accent=accent(), score=tuple(score),
              eval_before=_ev_after(lp), charge_before=0, bombs=marks(lp),
              white_moves_before=lr["game"]["white_moves"])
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


def range_zone(img: Image.Image, alien_sq: int, rng: int, alpha: float = 1.0, color: tuple | None = None) -> None:
    color = color or accent()
    f, r = chess.square_file(alien_sq), chess.square_rank(alien_sq)
    f0, f1, r0, r1 = max(0, f - rng), min(7, f + rng), max(0, r - rng), min(7, r + rng)
    x0, y0 = BX + f0 * SQ, BY + (7 - r1) * SQ
    x1, y1 = BX + (f1 + 1) * SQ, BY + (8 - r0) * SQ
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    d.rectangle((x0, y0, x1 - 1, y1 - 1), fill=color + (int(48 * alpha),),
                outline=color + (int(220 * alpha),), width=5)
    img.alpha_composite(ov)


def piece_sprite(pc: chess.Piece, sq: int, bombs=()) -> Image.Image:
    if VARIANT == "bomb":
        if pc.color == chess.WHITE and pc.piece_type == chess.PAWN and chess.square_name(sq) in bombs:
            return bomb_pawn(SQ)
        return piece(pc.color, pc.piece_type, SQ)
    if VARIANT == "villain":
        if pc.color == chess.WHITE and chess.square_name(sq) in bombs:
            return minion(pc.piece_type, SQ)
        if pc.color == chess.WHITE and pc.piece_type == chess.KING:
            return villain(SQ)
        return piece(pc.color, pc.piece_type, SQ)
    return sprite(pc.color, pc.piece_type, SQ)


def draw_pieces(img: Image.Image, board: chess.Board, skip: set[int] = frozenset(), bombs=()) -> None:
    for sq, pc in board.piece_map().items():
        if sq not in skip:
            img.alpha_composite(piece_sprite(pc, sq, bombs), sq_xy(sq))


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


def hero_sq(board: chess.Board) -> int | None:
    if VARIANT == "villain":
        return board.king(chess.WHITE)
    return alien_sq(board) if VARIANT == "alien" else None


def check_glow(img: Image.Image, board: chess.Board) -> None:
    if board.is_check():
        k = board.king(board.turn)
        if k is not None:
            tint(img, k, RED, 150)


def last_color(special: bool) -> tuple:
    return accent() if special else (246, 235, 114)


def render_left(seg: Seg, tl: float, rules: dict, ep_round: dict) -> Image.Image:
    img = base_left()
    if seg.kind == "ply":
        p = seg.ply
        before, after = chess.Board(seg.fen), chess.Board(p["fen_after"])
        frm, to = chess.parse_square(p["uci"][:2]), chess.parse_square(p["uci"][2:4])
        blast = bool(p.get("blasts"))
        bombs_after = marks(p)
        q = tl / seg.anim if seg.anim else 1.0
        if q >= 1:
            sp = special(p)
            tint(img, frm, last_color(sp), 110)
            tint(img, to, last_color(sp), 110)
            check_glow(img, after)
            a = hero_sq(after)
            if a is not None and p["charge"] >= rules["charge_every"] and p["note"] not in BIG_NOTES:
                range_zone(img, a, rng_of(rules))
            draw_pieces(img, after, bombs=bombs_after)
            if p["note"] in BIG_NOTES and not blast:
                flash = clamp01(1 - (tl - seg.anim) / 0.6)
                if flash > 0:
                    img.alpha_composite(Image.new("RGBA", img.size, (255, 255, 255, int(120 * flash))))
            return img.convert("RGB")
        mv_t = MOVE_ANIM if blast and p["kind"] == "move" else (0.0 if blast else seg.anim)
        if blast and tl >= mv_t:
            mid = chess.Board(p["fen_mid"])
            center = chess.parse_square(p["blasts"][0])
            b = (tl - mv_t) / BLAST_ANIM
            return draw_blast(img, mid, center, rules.get("radius", 1), p["destroyed"], b, bombs_after)
        qm = tl / mv_t if mv_t else 1.0
        if seg.last_move:
            lf, lt, lb = seg.last_move
            fade = 1 - ease(qm * 2)
            tint(img, lf, last_color(lb), int(110 * fade))
            tint(img, lt, last_color(lb), int(110 * fade))
        if p["kind"] == "beam":
            draw_beam(img, before, frm, to, q, rules)
        elif p["kind"] == "control":
            draw_control(img, before, after, frm, to, q, rules, seg.bombs, bombs_after)
        else:
            target = chess.Board(p["fen_mid"]) if blast else after
            if blast:  # бомба под ударом мигает перед взрывом
                tint(img, to, RED, int(90 + 60 * math.sin(tl * 30)))
            draw_move(img, before, target, chess.Move.from_uci(p["uci"]), qm, seg.bombs)
        return img.convert("RGB")

    board = chess.Board(seg.fen)
    if seg.last_move:
        lf, lt, lb = seg.last_move
        tint(img, lf, last_color(lb), 110)
        tint(img, lt, last_color(lb), 110)
    check_glow(img, board)
    a = hero_sq(board)
    if a is not None and seg.charge_before >= rules["charge_every"] and seg.kind == "card":
        range_zone(img, a, rng_of(rules))
    draw_pieces(img, board, bombs=seg.bombs)
    alpha = card_alpha(seg, tl)
    if alpha > 0:
        draw_card(img, seg.title, seg.subtitle, seg.accent, alpha)
    return img.convert("RGB")


def card_alpha(seg: Seg, tl: float) -> float:
    span = seg.card_for if seg.card_for is not None else seg.dur
    return clamp01(tl / 0.25) * clamp01((span - tl) / 0.3)


def draw_move(img: Image.Image, before: chess.Board, after: chess.Board, mv: chess.Move, q: float,
              bombs=()) -> None:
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
    draw_pieces(img, before, skip=from_sqs | set(captured), bombs=bombs)
    e = ease(q)
    for sq in captured:
        pc = before.piece_at(sq)
        cx, cy = sq_center(sq)
        paste_sprite(img, piece_sprite(pc, sq, bombs), cx, cy, 1.0, 1 - clamp01((q - 0.7) / 0.3))
    for f, t_, pc in movers:
        (x0, y0), (x1, y1) = sq_center(f), sq_center(t_)
        lift = 1 + 0.08 * math.sin(math.pi * e)
        paste_sprite(img, piece_sprite(pc, f, bombs), x0 + (x1 - x0) * e, y0 + (y1 - y0) * e, lift)


def draw_blast(img: Image.Image, mid: chess.Board, center: int, radius: int, destroyed: list[dict], b: float,
               bombs_after) -> Image.Image:
    """Взрыв бомбы: вспышка, зона (2r+1)², огненный шар, ударная волна, разлёт уничтоженных фигур, тряска."""
    rnd = random.Random(center)
    cx, cy = sq_center(center)
    dsq = {chess.parse_square(d["sq"]) for d in destroyed} | {center}
    # зона поражения
    f, r = chess.square_file(center), chess.square_rank(center)
    f0, f1, r0, r1 = max(0, f - radius), min(7, f + radius), max(0, r - radius), min(7, r + radius)
    zx0, zy0, zx1, zy1 = BX + f0 * SQ, BY + (7 - r1) * SQ, BX + (f1 + 1) * SQ, BY + (8 - r0) * SQ
    zone_a = 1 - ease((b - 0.15) / 0.75)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    if zone_a > 0:
        d.rectangle((zx0, zy0, zx1 - 1, zy1 - 1), fill=(255, 120, 40, int(95 * zone_a)),
                    outline=(255, 70, 40, int(230 * zone_a)), width=6)
    img.alpha_composite(ov)
    draw_pieces(img, mid, skip=dsq, bombs=bombs_after)
    # уничтоженные фигуры разлетаются
    for sq in sorted(dsq):
        pc = mid.piece_at(sq)
        if pc is None:
            continue
        sx, sy = sq_center(sq)
        dx, dy = sx - cx, sy - cy
        n = math.hypot(dx, dy)
        if n < 1:
            ang = rnd.uniform(-2.4, -0.7)
            dx, dy, n = math.cos(ang), math.sin(ang), 1.0
        k = ease((b - 0.04) / 0.6)
        dist = SQ * (0.6 + 1.1 * k)
        spr = piece_sprite(pc, sq, ()).rotate(rnd.choice((-1, 1)) * 300 * k, resample=Image.BILINEAR)
        paste_sprite(img, spr, sx + dx / n * dist * k, sy + dy / n * dist * k - 60 * math.sin(math.pi * k),
                     1 + 0.3 * math.sin(math.pi * min(1, k * 1.5)) - 0.5 * k, 1 - clamp01((b - 0.35) / 0.35))
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    # дым
    if b > 0.25:
        sm = clamp01((b - 0.25) / 0.75)
        for i in range(7):
            a = rnd.uniform(0, 2 * math.pi)
            rr = SQ * (0.4 + 1.2 * sm) * rnd.uniform(0.5, 1.0)
            px, py = cx + math.cos(a) * rr, cy + math.sin(a) * rr * 0.6 - 90 * sm
            pr = SQ * (0.35 + 0.5 * sm)
            d.ellipse((px - pr, py - pr, px + pr, py + pr), fill=(60, 56, 54, int(120 * (1 - sm))))
    img.alpha_composite(ov)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    # огненный шар (мягкие края — размытие по ограничивающему квадрату)
    grow = ease(b / 0.28)
    fire = 1 - clamp01((b - 0.3) / 0.45)
    R = SQ * (radius + 0.7) * grow
    for scale, col, al in ((1.0, (200, 40, 20), 150), (0.8, (255, 110, 30), 190),
                           (0.58, (255, 190, 60), 230), (0.34, (255, 250, 215), 255)):
        rr = R * scale * (1 + 0.04 * math.sin(b * 60 + scale * 9))
        core = fire * (1 - clamp01((b - 0.15) / 0.3)) if scale < 0.4 else fire
        if rr > 2 and core > 0:
            d.ellipse((cx - rr, cy - rr, cx + rr, cy + rr), fill=col + (int(al * core),))
    if R > 2 and fire > 0:
        m = int(R + 30)
        box = (max(0, int(cx) - m), max(0, int(cy) - m), min(img.width, int(cx) + m), min(img.height, int(cy) + m))
        ov.paste(ov.crop(box).filter(ImageFilter.GaussianBlur(14)), box[:2])
    img.alpha_composite(ov)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    # ударная волна
    wq = clamp01(b / 0.5)
    if wq < 1:
        wr = SQ * (radius + 1.6) * ease(wq)
        d.ellipse((cx - wr, cy - wr, cx + wr, cy + wr), outline=(255, 235, 190, int(220 * (1 - wq))),
                  width=max(2, int(14 * (1 - wq))))
    # искры/обломки
    for i in range(22):
        a = rnd.uniform(0, 2 * math.pi)
        sp = rnd.uniform(0.8, 2.4) * SQ * (radius + 0.5) / 2
        k = ease(b / 0.7)
        px, py = cx + math.cos(a) * sp * k, cy + math.sin(a) * sp * k + 120 * k * k
        al = 1 - clamp01((b - 0.3) / 0.5)
        sz = rnd.uniform(4, 10)
        d.ellipse((px - sz, py - sz, px + sz, py + sz),
                  fill=(255, rnd.randint(150, 240), 80, int(255 * al)))
    img.alpha_composite(ov)
    # белая вспышка
    fl = 1 - clamp01(b / 0.12)
    if fl > 0:
        img.alpha_composite(Image.new("RGBA", img.size, (255, 248, 230, int(170 * fl))))
    # тряска
    amp = 16 * (1 - clamp01(b / 0.55))
    out = img.convert("RGB")
    if amp > 0.5:
        dx, dy = int(amp * math.sin(b * 95)), int(amp * math.cos(b * 71))
        shaken = Image.new("RGB", out.size, BG)
        shaken.paste(out, (dx, dy))
        out = shaken
    return out


def draw_beam(img: Image.Image, before: chess.Board, a_sq: int, t_sq: int, q: float, rules: dict) -> None:
    range_zone(img, a_sq, rng_of(rules), alpha=1 - clamp01((q - 0.75) / 0.25))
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


def draw_control(img: Image.Image, before: chess.Board, after: chess.Board, v_sq: int, t_sq: int, q: float,
                 rules: dict, marks_before, marks_after) -> None:
    """Контроль разума: фиолетовые волны от злодея к цели, цель перекрашивается в миньона."""
    range_zone(img, v_sq, rng_of(rules), alpha=1 - clamp01((q - 0.75) / 0.25), color=VILLAIN_PURPLE)
    draw_pieces(img, before, skip={t_sq, v_sq}, bombs=marks_before)
    (vx, vy), (tx, ty) = sq_center(v_sq), sq_center(t_sq)
    ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
    d = ImageDraw.Draw(ov)
    fade = 1 - clamp01((q - 0.8) / 0.2)
    # связь злодей → цель
    grow = ease(q / 0.25)
    ex, ey = vx + (tx - vx) * grow, vy + (ty - vy) * grow
    for w, al in ((26, 50), (12, 110), (4, 230)):
        d.line((vx, vy, ex, ey), fill=VILLAIN_PURPLE + (int(al * fade),), width=w)
    # волны бегут к цели
    for k in range(4):
        f = q * 2.0 - k * 0.22
        if 0 < f < 1:
            px, py = vx + (tx - vx) * f, vy + (ty - vy) * f
            r = 22 + 30 * f
            d.ellipse((px - r, py - r, px + r, py + r), outline=(225, 180, 255, int(230 * (1 - f) * fade)), width=6)
    # спираль вокруг цели
    k2 = clamp01((q - 0.25) / 0.6)
    if 0 < k2 < 1:
        for i in range(10):
            a = 2 * math.pi * i / 10 + q * 14
            rr = SQ * (0.75 - 0.45 * k2)
            px, py = tx + math.cos(a) * rr, ty + math.sin(a) * rr
            d.ellipse((px - 7, py - 7, px + 7, py + 7), fill=(235, 200, 255, int(230 * (1 - k2 * 0.5))))
    img.alpha_composite(ov)
    # цель: чёрная → миньон
    old, new = before.piece_at(t_sq), after.piece_at(t_sq)
    flip = ease((q - 0.45) / 0.25)
    pulse = 1 + 0.12 * math.sin(math.pi * clamp01((q - 0.3) / 0.5))
    if old is not None:
        paste_sprite(img, piece_sprite(old, t_sq, marks_before), tx, ty, pulse, 1 - flip)
    if new is not None and flip > 0:
        paste_sprite(img, piece_sprite(new, t_sq, marks_after), tx, ty, pulse, flip)
    fl = 1 - abs(q - 0.55) / 0.12
    if fl > 0:
        ov = Image.new("RGBA", img.size, (0, 0, 0, 0))
        r = SQ * 0.9
        ImageDraw.Draw(ov).ellipse((tx - r, ty - r, tx + r, ty + r), fill=(240, 210, 255, int(170 * fl)))
        img.alpha_composite(ov)
    # злодей поверх
    paste_sprite(img, villain(SQ), vx, vy, 1 + 0.12 * math.sin(math.pi * clamp01(q / 0.9)))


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
    bombs = len(seg.bombs)
    if seg.kind == "ply":
        p = seg.ply
        target = max(-MATE_SHOW, min(MATE_SHOW, p["eval_white"]))
        k = ease((tl - seg.anim * 0.6) / 0.6)
        if p["note"] in ("king_exploded", "king_exposed", "self_destruct"):
            target = MATE_SHOW if p["note"] != "self_destruct" else -MATE_SHOW
            k = ease((tl - seg.anim * 0.75) / 0.5)
        ev = ev + (target - ev) * k
        switch = MOVE_ANIM if p.get("blasts") and p["kind"] == "move" else seg.anim
        if tl >= switch:
            bombs = len(marks(p))
        if tl >= seg.anim:
            charge = p["charge"]
            fen = p["fen_after"]
            wm += p["side"] == "white"
    ev = max(-MATE_SHOW, min(MATE_SHOW, ev))
    bd = chess.Board(fen)
    black = sum(1 for pc in bd.piece_map().values() if pc.color == chess.BLACK)
    n_rounds = len(ep["rounds"])
    if VARIANT == "bomb":
        return (r["no"], n_rounds, r["nerf"] if seg.rnd else "starting stats", rules["radius"], bombs,
                rules["bombs"], confidence(ev), int(round(ev / 10)), black, seg.score, wm)
    if VARIANT == "alien" and alien_sq(bd) is None:
        charge = -1  # пришельца съели — луча больше нет
    if VARIANT == "villain":
        wm = bombs  # в нижней строке вместо номера хода — число миньонов
    return (r["no"], n_rounds, r["nerf"] if seg.rnd else "starting stats", rng_of(rules), charge,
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
    nerf_txt = re.sub(r"(\d)X(\d)", lambda m: m[1] + "×" + m[2], nerf.upper())
    d.text((x0 + 28, y + 100), nerf_txt, font=font("segoeuib.ttf", 28), fill=ORANGE if rno > 1 else GREY)
    sx = x0 + w - 26
    d.text((sx, y + 46), f"{score[0]} : {score[1]}", font=big, fill=(255, 255, 255), anchor="ra")
    d.text((sx - 120, y + 16), hero(), font=font("segoeuib.ttf", 22), fill=accent(), anchor="ra")
    d.text((sx, y + 16), "SF", font=font("segoeuib.ttf", 22), fill=RED, anchor="ra")

    y = BY + 170
    d.rounded_rectangle((x0, y, x0 + w, y + 180), 18, fill=CARD_BG)
    if VARIANT == "bomb":
        _panel_bombs(img, d, x0, y, w, rng, charge, every)
    else:
        _panel_alien(img, d, x0, y, w, rng, charge, every)

    # C: уверенность Stockfish
    y = BY + 370
    d.rounded_rectangle((x0, y, x0 + w, y + 150), 18, fill=CARD_BG)
    d.text((x0 + 26, y + 20), "STOCKFISH CONFIDENCE", font=lab, fill=GREY)
    if abs(ev10) >= MATE_SHOW // 10:
        ev_txt = ("eval: king not found" if VARIANT == "bomb" else "eval: mate") if ev10 >= 0 else "eval: mated"
    else:
        ev_txt = f"eval {ev10 / 10:+.1f}"
    d.text((x0 + 26, y + 50), ev_txt, font=font("segoeui.ttf", 22), fill=(110, 116, 140))
    d.text((x0 + w - 26, y + 6), f"{conf}%", font=font("impact.ttf", 76), fill=RED if conf >= 50 else accent(),
           anchor="ra")
    bx0, bx1, by0 = x0 + 26, x0 + w - 26, y + 100
    d.rounded_rectangle((bx0, by0, bx1, by0 + 30), 12, fill=(55, 58, 78))
    fillw = (bx1 - bx0) * conf / 100
    if fillw > 6:
        d.rounded_rectangle((bx0, by0, bx0 + fillw, by0 + 30), 12, fill=RED)
    return _panel_bottom(img, d, x0, w, black, wm, cap, lines)


def _panel_bombs(img, d, x0, y, w, radius, left, total) -> None:
    lab, val = font("segoeui.ttf", 24), font("segoeuib.ttf", 38)
    img.alpha_composite(bomb_pawn(112), (x0 + 22, y + 34))
    n = 2 * radius + 1
    d.text((x0 + 158, y + 20), "BLAST ZONE", font=lab, fill=GREY)
    d.text((x0 + 158, y + 46), f"{n}×{n} SQUARES", font=val, fill=(255, 255, 255))
    d.text((x0 + 158, y + 98), "STARTING BOMBS", font=lab, fill=GREY)
    d.text((x0 + 158, y + 124), f"{total} PAWN{'S' if total > 1 else ''}", font=val, fill=(255, 255, 255))
    mx, mw = x0 + 470, w - 470 - 26
    d.text((mx, y + 20), "BOMBS LEFT", font=lab, fill=GREY)
    s = int(min(56, mw / max(1, total)))
    for i in range(total):
        ic = bomb_pawn(s)
        if i >= left:
            ic = ic.copy()
            ic.putalpha(ic.getchannel("A").point(lambda v: v // 5))
        img.alpha_composite(ic, (int(mx + i * s), y + 50))
    if left <= 0:
        d.text((mx, y + 112), "ALL GONE", font=font("impact.ttf", 46), fill=RED)
    else:
        d.text((mx, y + 112), f"{left} LEFT", font=font("impact.ttf", 46), fill=BOMB_ACC)


def _panel_alien(img, d, x0, y, w, rng, charge, every) -> None:
    lab, val = font("segoeui.ttf", 24), font("segoeuib.ttf", 38)
    vil = VARIANT == "villain"
    img.alpha_composite(villain(112) if vil else alien(112), (x0 + 22, y + 34))
    d.text((x0 + 158, y + 20), "CONTROL RANGE" if vil else "BEAM RANGE", font=lab, fill=GREY)
    d.text((x0 + 158, y + 46), f"{rng} SQUARE{'S' if rng > 1 else ''}", font=val, fill=(255, 255, 255))
    d.text((x0 + 158, y + 98), "RECHARGE", font=lab, fill=GREY)
    d.text((x0 + 158, y + 124), f"EVERY {every} MOVES", font=val, fill=(255, 255, 255))
    mx, mw = x0 + 470, w - 470 - 26
    d.text((mx, y + 20), "MIND CONTROL" if vil else "BEAM CHARGE", font=lab, fill=GREY)
    gap = 8
    segw = (mw - gap * (every - 1)) / max(1, every)
    ready = charge >= every
    dead = charge < 0
    for i in range(every):
        sx0 = mx + i * (segw + gap)
        fill = accent() if i < charge else (55, 58, 78)
        d.rounded_rectangle((sx0, y + 58, sx0 + segw, y + 96), 8, fill=fill)
    if dead:
        d.text((mx, y + 112), "ALIEN LOST", font=font("impact.ttf", 46), fill=RED)
    else:
        d.text((mx, y + 112), "READY!" if ready else f"CHARGING {charge}/{every}",
               font=font("impact.ttf", 46) if ready else val, fill=accent() if ready else GREY)



def _panel_bottom(img, d, x0, w, black, wm, cap, lines) -> Image.Image:
    lab, val = font("segoeui.ttf", 24), font("segoeuib.ttf", 38)
    # D: армия и ход
    y = BY + 540
    d.rounded_rectangle((x0, y, x0 + w, y + 74), 18, fill=CARD_BG)
    d.text((x0 + 26, y + 18), "BLACK ARMY", font=lab, fill=GREY)
    d.text((x0 + 190, y + 10), f"{black}/16", font=val, fill=(255, 255, 255))
    if VARIANT == "villain":
        d.text((x0 + w - 26, y + 10), f"MINIONS {wm}", font=val, fill=VILLAIN_PURPLE, anchor="ra")
    else:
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
                col = accent() if i == wi else (255, 255, 255)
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
    gains = {"move": 0.35, "capture": 0.5, "beam": 0.45, "check": 0.4, "win": 0.5, "lose": 0.5, "whoosh": 0.5, "boom": 0.85, "control": 0.5}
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
        global VARIANT
        self.ep, self.script, self.work = ep, script, work
        VARIANT = ep.get("variant", "alien")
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
