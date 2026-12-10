"""Shorts для Nerfed Chess из партий выпуска: лучшие концовки → 9:16 → общая очередь (2 слота в день).

harvest  — заново прогоняет серии раундов (детерминированно: те же сиды, что при отборе выпуска)
           и вырезает зрелищные отрезки: похищение короля, лучи по крупным фигурам, гибель пришельца.
script   — DeepSeek одним запросом: зацепка на экран, реплика в начале и в конце, название.
render   — доска из render.py, вертикальная компоновка, субтитры.
upload   — по одному в день: отложенная публикация, ссылка на полный ролик в описании.
"""
from __future__ import annotations

import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import chess
from PIL import Image, ImageDraw

import chess_slop.render as R
from chess_slop.episode import LADDERS, VALUE
from chess_slop.render import (BG, BOARD, BX, BY, CARD_BG, END_REASON, FPS, GREY, MOVE_ANIM, RED, Line, Seg,
                               _ev_after, _ply_anim, _ply_sounds, accent, card_alpha, hero, mix_audio, panel_state,
                               render_left, write_wav)
from chess_slop.script import notable_events, notable_events_bomb, notable_events_villain
from chess_slop.sim import run_series
from chess_slop.sprites import bomb_pawn, font
from chess_slop.voice import SR, ffmpeg_bin, tts

W, H = 1080, 1920
BOARD_PX = 1000
BOARD_X, BOARD_Y = (W - BOARD_PX) // 2, 470
PANEL_Y = BOARD_Y + BOARD_PX + 24
CAP_Y = PANEL_Y + 150
MAX_PLIES = 18
SLOTS_UTC = (14, 17, 22)  # 9:00, 12:00 и 17:00 в Нью-Йорке
MIN_GAP = timedelta(hours=3)
# призыв в конце: голосом + плашка вместо хука (вариант выбирается по id ролика)
CTA_LINES = ["The full series, with every nerf, is on the channel.",
             "Watch the full series on the channel.",
             "Every round, every nerf: full video on the channel."]


# ------------------------------------------------------------------ отбор отрезков

def _clip_from_game(g: dict, rnd: int) -> dict | None:
    plies = g["plies"]
    end = len(plies) - 1
    beams = [i for i, p in enumerate(plies) if p["kind"] in ("beam", "control")]
    if g["result"] == "alien_win" and g["reason"] in ("king_beamed", "king_controlled"):
        start = beams[-2] - 2 if len(beams) >= 2 else end - 10
        kind = "win"
    elif g["result"] == "stockfish_win":
        dead = next((i for i, p in enumerate(plies) if p["note"] == "alien_captured"), None)
        start = (dead - 5) if dead is not None else end - 12
        kind = "loss"
    else:
        return None
    start = max(0, start)
    if end - start + 1 > MAX_PLIES:
        start = end + 1 - MAX_PLIES
    if plies[start]["side"] != "white":  # начинаем с хода пришельца — так понятнее
        start = max(0, start - 1)
    seg = plies[start:end + 1]
    s = sum(2 + VALUE.get(p["captured"] or "", 0) for p in seg if p["kind"] in ("beam", "control"))
    s += 8 if kind == "win" else 4
    s += 3 * sum(1 for p in seg if p["kind"] in ("beam", "control") and p["captured"] == "queen")
    s -= 0.4 * max(0, len(seg) - 12)
    return {"round": rnd, "seed": g["seed"], "start": start, "end": end, "kind": kind, "score": round(s, 1),
            "game": g}


def _clip_from_bomb_game(g: dict, rnd: int) -> dict | None:
    plies = g["plies"]
    end = len(plies) - 1
    blasts = [i for i, p in enumerate(plies) if p.get("blasts")]
    if g["result"] == "alien_win" and g["reason"] in ("king_exploded", "king_exposed"):
        start = blasts[-2] - 2 if len(blasts) >= 2 else end - 10
        kind = "win"
    elif g["result"] == "stockfish_win":
        start = (blasts[-1] - 3) if blasts else end - 12
        kind = "loss"
    else:
        return None
    start = max(0, start)
    if end - start + 1 > MAX_PLIES:
        start = end + 1 - MAX_PLIES
    if plies[start]["side"] != "white":
        start = max(0, start - 1)
    seg = plies[start:end + 1]
    s = 0.0
    for p in seg:
        if p.get("blasts"):
            black = [d for d in p["destroyed"] if d["color"] == "black"]
            s += 2 + sum(VALUE.get(d["piece"], 0) for d in black) + 2 * max(0, len(black) - 2)
    s += 8 if kind == "win" else 4
    s -= 0.4 * max(0, len(seg) - 12)
    return {"round": rnd, "seed": g["seed"], "start": start, "end": end, "kind": kind, "score": round(s, 1),
            "game": g, "variant": "bomb"}


def harvest(out: Path, per_round: int = 24, wins_per_round: int = 2, losses: int = 2,
            variant: str = "alien") -> list[dict]:
    ladder = LADDERS[variant]
    pick = _clip_from_bomb_game if variant == "bomb" else _clip_from_game
    by_round: list[list[dict]] = []
    for i, rules in enumerate(ladder):
        games = run_series(rules, per_round, workers=4, seed0=1000 * (i + 1))
        cands = [c for g in games if (c := pick(g, i))]
        for c in cands:
            c["variant"] = variant
        cands.sort(key=lambda c: c["score"], reverse=True)
        picked = [c for c in cands if c["kind"] == "win"][:wins_per_round]
        picked += [c for c in cands if c["kind"] == "loss"][:losses if i == len(ladder) - 1 else 0]
        by_round.append(picked)
        print(f"  раунд {i + 1}: {len(cands)} кандидатов, взято {len(picked)}", flush=True)
    # порядок публикации: по кругу через раунды — соседние ролики не похожи друг на друга
    clips = []
    while any(by_round):
        for lst in by_round:
            if lst:
                clips.append(lst.pop(0))
    for n, c in enumerate(clips, 1):
        c["id"] = f"s{n:02d}"
    out.mkdir(parents=True, exist_ok=True)
    (out / "clips.json").write_text(json.dumps(clips, ensure_ascii=False), "utf-8")
    return clips


# ------------------------------------------------------------------ сценарий

SYSTEM = """You write YouTube Shorts copy for the channel "Nerfed Chess". Premise: White has only a king and an ALIEN
that moves like a queen — Stockfish (Black, full army) thinks it is a queen. Secret power: an abduction beam that
erases any black piece within N squares; beaming the king wins instantly; after a beam it recharges for M moves.
Each clip is a real game ending. Style: punchy, funny, curiosity first, personify Stockfish. Spoken English for TTS:
no emojis, no hashtags, no chess notation like Qxd4. Answer strictly in json."""

USER_TMPL = """Clips:
{clips}

Return json: {{"shorts": [{{"id": "s01",
  "hook": "on-screen text shown the whole clip, 3-7 words, ALL CAPS, e.g. 'STOCKFISH THINKS THIS IS A QUEEN'",
  "intro": "spoken in the first 3 seconds, 6-14 words, creates tension",
  "outro": "spoken at the very end, 3-10 words, punchline",
  "title": "YouTube title, <= 60 chars, no hashtags",
  "description": "1 sentence"}}]}}
One entry per clip, same ids.
Variety is the most important rule: each short is seen by different strangers in the feed, so each hook must use a
DIFFERENT angle. Angles to rotate: Stockfish's confidence % ("STOCKFISH WAS 94% SURE"), the disguise ("THIS IS NOT
A QUEEN"), the David vs Goliath count ("16 PIECES VS ONE ALIEN"), the rule itself ("CHESS, BUT THE QUEEN HAS A UFO
BEAM"), suspense ("WATCH THE LAST MOVE"), the nerf ("EVEN NERFED IT WON"), the loss ("STOCKFISH FINALLY FIGURED IT
OUT"). Never repeat a phrase across clips — especially not "king abducted, alien wins". Outros are punchlines or
reactions, not result summaries. Titles: curiosity, not a description of the result."""


SYSTEM_BOMB = """You write YouTube Shorts copy for the channel "Nerfed Chess". Premise: White has only a king and pawns;
some pawns are secretly BOMBS (shown red with a lit fuse). Stockfish (Black, full army) thinks they are free pawns.
When a black piece captures a bomb, every non-pawn piece in the blast zone is destroyed — including the capturer and
the black king. Blowing up the king wins instantly. Each clip is a real game ending. Style: punchy, funny, curiosity
first, personify Stockfish. Spoken English for TTS: no emojis, no hashtags, no chess notation. Answer strictly in json."""

USER_TMPL_BOMB = """Clips:
{clips}

Return json: {{"shorts": [{{"id": "s01",
  "hook": "on-screen text shown the whole clip, 3-7 words, ALL CAPS, e.g. 'STOCKFISH ATE THE WRONG PAWN'",
  "intro": "spoken in the first 3 seconds, 6-14 words, creates tension",
  "outro": "spoken at the very end, 3-10 words, punchline",
  "title": "YouTube title, <= 60 chars, no hashtags",
  "description": "1 sentence"}}]}}
One entry per clip, same ids.
Variety is the most important rule: each short is seen by different strangers in the feed, so each hook must use a
DIFFERENT angle. Angles to rotate: the trap ("THESE PAWNS ARE BOMBS"), Stockfish's greed ("STOCKFISH LOVES FREE
PAWNS"), confidence % ("STOCKFISH WAS 95% SURE"), body count ("ONE PAWN, FIVE PIECES GONE"), the king ("WATCH THE
KING"), the nerf ("ONLY TWO BOMBS LEFT"), the loss ("STOCKFISH FINALLY LEARNED"). Never repeat a phrase across clips.
Outros are punchlines or reactions, not result summaries. Titles: curiosity, not a description of the result."""


def _clip_brief(c: dict) -> str:
    from chess_slop.render import confidence

    if c.get("variant") == "bomb":
        return _clip_brief_bomb(c)
    if c.get("variant") == "villain":
        return _clip_brief_villain(c)
    r = LADDERS["alien"][c["round"]]
    plies = c["game"]["plies"]
    ev = [e for e in notable_events(c["game"]) if c["start"] <= e["ply"] <= c["end"]]
    fen0 = plies[c["start"] - 1]["fen_after"] if c["start"] else c["game"]["start_fen"]
    black0 = sum(1 for pc in chess.Board(fen0).piece_map().values() if pc.color == chess.BLACK)
    conf = confidence(max(-3000, min(3000, plies[c["end"] - 1]["eval_white"])))
    lines = [f'{c["id"]}: round {c["round"] + 1}, beam range {r.beam_range}, recharge {r.charge_every} moves; '
             f'Black has {black0}/16 pieces at clip start; Stockfish confidence right before the final move: {conf}%; '
             f'ends with {"ALIEN WINS (king abducted)" if c["kind"] == "win" else "STOCKFISH WINS (alien captured, checkmate)"}']
    lines += [f"   - {e['event']}" for e in ev]
    return "\n".join(lines)


SYSTEM_VILLAIN = """You write YouTube Shorts copy for the channel "Nerfed Chess". Premise: White has ONLY a king, but he is
a SUPERVILLAIN named ENDGAME (iron prison mask, green hood, glowing purple eyes). Stockfish (Black, full army) thinks it's a lonely ordinary king. Secret
power: MIND CONTROL — when charged, he turns a nearby black piece white and it fights for him (purple aura).
Mind-controlling the black king wins instantly. Each clip is a real game ending. Original villain — never mention any
movie, comic, studio or existing character. Style: punchy, funny, curiosity first, betrayal jokes, personify Stockfish.
Spoken English for TTS: no emojis, no hashtags, no chess notation. Answer strictly in json."""

USER_TMPL_VILLAIN = USER_TMPL_BOMB.replace("'STOCKFISH ATE THE WRONG PAWN'", "'STOCKFISH'S QUEEN SWITCHED SIDES'").replace(
    """Angles to rotate: the trap ("THESE PAWNS ARE BOMBS"), Stockfish's greed ("STOCKFISH LOVES FREE
PAWNS"), confidence % ("STOCKFISH WAS 95% SURE"), body count ("ONE PAWN, FIVE PIECES GONE"), the king ("WATCH THE
KING"), the nerf ("ONLY TWO BOMBS LEFT"), the loss ("STOCKFISH FINALLY LEARNED").""",
    """Angles to rotate: betrayal ("HIS OWN QUEEN BETRAYED HIM"), the disguise ("THIS IS NOT A NORMAL
KING"), confidence % ("STOCKFISH WAS 95% SURE"), 1 vs 16 ("ONE KING VS SIXTEEN PIECES"), the final control ("WATCH
THE BLACK KING"), the nerf ("EVEN NERFED HE WON"), the loss ("THE MIND CONTROL BROKE").""")


def _clip_brief_villain(c: dict) -> str:
    from chess_slop.render import confidence

    r = LADDERS["villain"][c["round"]]
    plies = c["game"]["plies"]
    ev = [e for e in notable_events_villain(c["game"]) if c["start"] <= e["ply"] <= c["end"]]
    fen0 = plies[c["start"] - 1]["fen_after"] if c["start"] else c["game"]["start_fen"]
    black0 = sum(1 for pc in chess.Board(fen0).piece_map().values() if pc.color == chess.BLACK)
    conf = confidence(max(-3000, min(3000, plies[c["end"] - 1]["eval_white"])))
    end = "VILLAIN WINS (black king mind-controlled)" if c["kind"] == "win" else "STOCKFISH WINS (checkmate)"
    lines = [f'{c["id"]}: round {c["round"] + 1}, control range {r.control_range}, recharge {r.charge_every} moves; '
             f'Black has {black0}/16 pieces at clip start; Stockfish confidence right before the final move: {conf}%; '
             f'ends with {end}']
    lines += [f"   - {e['event']}" for e in ev]
    return "\n".join(lines)


def _clip_brief_bomb(c: dict) -> str:
    from chess_slop.render import confidence

    r = LADDERS["bomb"][c["round"]]
    plies = c["game"]["plies"]
    ev = [e for e in notable_events_bomb(c["game"]) if c["start"] <= e["ply"] <= c["end"]]
    fen0 = plies[c["start"] - 1]["fen_after"] if c["start"] else c["game"]["start_fen"]
    black0 = sum(1 for pc in chess.Board(fen0).piece_map().values() if pc.color == chess.BLACK)
    conf = confidence(max(-3000, min(3000, plies[c["end"] - 1]["eval_white"])))
    n = 2 * r.radius + 1
    end = "BOMBS WIN (black king blown up)" if c["kind"] == "win" else "STOCKFISH WINS (bombs ran out / checkmate)"
    lines = [f'{c["id"]}: round {c["round"] + 1}, {r.bombs} bombs, blast {n}x{n}; Black has {black0}/16 pieces at '
             f'clip start; Stockfish confidence right before the final move: {conf}%; ends with {end}']
    lines += [f"   - {e['event']}" for e in ev]
    return "\n".join(lines)


def write_copy(out: Path) -> list[dict]:
    from shorts_slop.config import Settings
    from shorts_slop.llm import LLM

    clips = json.loads((out / "clips.json").read_text("utf-8"))
    llm = LLM(Settings.from_env())
    v = clips[0].get("variant", "alien") if clips else "alien"
    system, tmpl = {"bomb": (SYSTEM_BOMB, USER_TMPL_BOMB),
                    "villain": (SYSTEM_VILLAIN, USER_TMPL_VILLAIN)}.get(v, (SYSTEM, USER_TMPL))
    data = llm.json(system, tmpl.format(clips="\n".join(_clip_brief(c) for c in clips)),
                    temperature=1.0, max_tokens=12000, thinking=True)
    by_id = {s["id"]: s for s in data.get("shorts", [])}
    for c in clips:
        c["copy"] = by_id.get(c["id"])
    clips = [c for c in clips if c.get("copy")]
    (out / "clips.json").write_text(json.dumps(clips, ensure_ascii=False), "utf-8")
    print(llm.report().encode("ascii", "replace").decode())
    return clips


# ------------------------------------------------------------------ рендер

def _wrap(d: ImageDraw.ImageDraw, text: str, f, maxw: int) -> list[str]:
    rows, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if d.textlength(t, font=f) > maxw and cur:
            rows.append(cur)
            cur = w
        else:
            cur = t
    return rows + ([cur] if cur else [])


class ShortRenderer:
    def __init__(self, clip: dict, cache: Path):
        self.c = clip
        self.variant = clip.get("variant", "alien")
        R.VARIANT = self.variant
        rules = LADDERS[self.variant][clip["round"]]
        self.rules = rules.to_dict()
        self.ep = {"rounds": [{"no": clip["round"] + 1, "rules": self.rules, "nerf": ""}]}
        self.segs: list[Seg] = []
        self.lines: list[Line] = []
        self.sounds: list[tuple[float, str]] = []
        g, cp = clip["game"], clip["copy"]
        plies = g["plies"]
        s0 = clip["start"]
        fen = plies[s0 - 1]["fen_after"] if s0 > 0 else g["start_fen"]
        ev = plies[s0 - 1]["eval_white"] if s0 > 0 else plies[0]["eval_white"]
        charge = plies[s0 - 1]["charge"] if s0 > 0 else getattr(rules, "charge_every", 0)
        bombs = tuple(R.marks(plies[s0 - 1]) if s0 > 0 else g.get("start_bombs", ()))
        wm = sum(1 for p in plies[:s0] if p["side"] == "white")

        def say(text: str, at: float) -> float:
            a, w = tts(text, cache)
            ln = Line(at, a, w, text)
            self.lines.append(ln)
            return at + ln.dur

        t = 0.0
        self.segs.append(Seg("card", t, 0, fen, dur=0.7, card_for=0.0, eval_before=ev, charge_before=charge,
                             white_moves_before=wm, bombs=bombs))
        intro_end = say(cp["intro"], 0.15)
        t = 0.7
        last = None
        for i in range(s0, clip["end"] + 1):
            p = plies[i]
            special = R.special(p)
            anim = _ply_anim(p, False) if special else MOVE_ANIM * 0.9
            dur = anim + (0.2 if special else 0.14)
            if i == clip["end"]:
                dur += 0.7
            self.segs.append(Seg("ply", t, 0, fen, dur=dur, ply=p, idx=i, anim=anim, eval_before=ev,
                                 charge_before=charge, white_moves_before=wm, last_move=last, bombs=bombs))
            _ply_sounds(self.sounds, t, p, anim)
            t += dur
            fen, ev, charge = p["fen_after"], _ev_after(p), p["charge"]
            bombs = tuple(R.marks(p))
            last = (chess.parse_square(p["uci"][:2]), chess.parse_square(p["uci"][2:4]), special)
            wm += p["side"] == "white"
        t = max(t, intro_end + 0.3)
        win = clip["kind"] == "win"
        bomb = self.variant == "bomb"
        if win:
            title = f"{hero()} WIN{'' if bomb else 'S'}"
            sub = END_REASON.get(g["reason"], g["reason"].replace("_", " "))
        else:
            title = "STOCKFISH WINS"
            sub = {"bomb": "the bombs ran out", "villain": "the mind control broke"}.get(self.variant,
                                                                                      "the alien has fallen")
        end = Seg("end", t, 0, fen, title=title, subtitle=sub,
                  accent=accent() if win else RED, eval_before=ev, charge_before=charge,
                  white_moves_before=wm, last_move=last, bombs=bombs)
        self.sounds.append((t, "win" if win else "lose"))
        out_end = say(cp["outro"], t + 0.35)
        self.cta_t = out_end + 0.15
        cta_end = say(CTA_LINES[sum(map(ord, clip["id"])) % len(CTA_LINES)], self.cta_t)
        end.dur = max(1.8, cta_end - t + 0.5)
        self.segs.append(end)
        self.total = t + end.dur

    # --- кадр
    def _board(self, s: Seg, tl: float) -> Image.Image:
        R.VARIANT = self.variant
        img = render_left(s, tl, self.rules, None)
        crop = img.crop((BX - 14, BY - 14, BX + BOARD + 14, BY + BOARD + 14))
        return crop.resize((BOARD_PX, BOARD_PX), Image.BILINEAR)

    def _top(self, cta: bool = False) -> Image.Image:
        img = Image.new("RGB", (W, BOARD_Y), BG)
        d = ImageDraw.Draw(img)
        if cta:
            f1, f2 = font("impact.ttf", 92), font("impact.ttf", 108)
            d.text((W / 2, 70), "WATCH THE FULL SERIES", font=f1, fill=(255, 255, 255), anchor="ma",
                   stroke_width=5, stroke_fill=(0, 0, 0))
            d.text((W / 2, 190), "ON THE CHANNEL", font=f2, fill=accent(), anchor="ma",
                   stroke_width=5, stroke_fill=(0, 0, 0))
            # стрелка вниз — к иконке канала внизу экрана в ленте Shorts
            cx, y0 = W / 2, 330
            d.polygon([(cx - 46, y0), (cx + 46, y0), (cx, y0 + 52)], fill=accent())
            return img
        hook = self.c["copy"]["hook"].upper()
        size = 104
        while True:
            f = font("impact.ttf", size)
            rows = _wrap(d, hook, f, W - 100)
            if len(rows) <= 3 or size <= 64:
                # выравниваем строки: самая узкая ширина с тем же числом строк — без «висящих» слов
                maxw = W - 100
                while maxw > 300 and len(_wrap(d, hook, f, maxw - 20)) == len(rows):
                    maxw -= 20
                rows = _wrap(d, hook, f, maxw)
                break
            size -= 6
        lh = size * 1.08
        y = (BOARD_Y - 30 - len(rows) * lh) / 2 + 40
        for i, row in enumerate(rows):
            d.text((W / 2, y + i * lh), row, font=f, fill=(255, 255, 255) if i % 2 == 0 else accent(),
                   anchor="ma", stroke_width=5, stroke_fill=(0, 0, 0))
        r = LADDERS[self.variant][self.c["round"]]
        if self.variant == "bomb":
            n = 2 * r.radius + 1
            chip = f"ROUND {self.c['round'] + 1}  ·  {r.bombs} BOMBS  ·  BLAST {n}\u00d7{n}"
        elif self.variant == "villain":
            chip = f"ROUND {self.c['round'] + 1}  ·  CONTROL RANGE {r.control_range}  ·  RECHARGE {r.charge_every}"
        else:
            chip = f"ROUND {self.c['round'] + 1}  ·  BEAM RANGE {r.beam_range}  ·  RECHARGE {r.charge_every}"
        d.text((W / 2, BOARD_Y - 56), chip, font=font("segoeuib.ttf", 34), fill=GREY, anchor="ma")
        return img

    def _bottom(self, st: tuple, cap: tuple) -> Image.Image:
        (_, _, _, _, charge, every, conf, _, _, _, _) = st
        img = Image.new("RGB", (W, H - PANEL_Y), BG)
        d = ImageDraw.Draw(img)
        x0, x1 = BOARD_X, BOARD_X + BOARD_PX
        d.rounded_rectangle((x0, 0, x1, 126), 18, fill=CARD_BG)
        lab = font("segoeui.ttf", 26)
        if self.variant == "bomb":
            # оставшиеся бомбы: иконки, погасшие — прозрачные
            d.text((x0 + 26, 14), "BOMBS LEFT", font=lab, fill=GREY)
            sz = int(min(52, 300 / max(1, every)))
            for i in range(every):
                ic = bomb_pawn(sz)
                if i >= charge:
                    ic = ic.copy()
                    ic.putalpha(ic.getchannel("A").point(lambda v: v // 5))
                img.paste(ic, (int(x0 + 20 + i * sz), 46), ic)
            d.text((x0 + 26 + 300 + 20, 44), "ALL GONE" if charge <= 0 else f"{charge} LEFT",
                   font=font("impact.ttf", 44), fill=RED if charge <= 0 else accent())
        else:
            # заряд луча
            d.text((x0 + 26, 14), "MIND CONTROL" if self.variant == "villain" else "BEAM", font=lab, fill=GREY)
            gap, mw = 8, 300
            segw = (mw - gap * (every - 1)) / every
            for i in range(every):
                sx = x0 + 26 + i * (segw + gap)
                d.rounded_rectangle((sx, 52, sx + segw, 84), 8, fill=accent() if 0 <= i < charge else (55, 58, 78))
            status = "ALIEN LOST" if charge < 0 else ("READY!" if charge >= every else f"{charge}/{every}")
            d.text((x0 + 26 + mw + 20, 44), status, font=font("impact.ttf", 44),
                   fill=RED if charge < 0 else (accent() if charge >= every else GREY))
        # уверенность Stockfish
        cx = x0 + 560
        d.text((cx, 14), "STOCKFISH CONFIDENCE", font=lab, fill=GREY)
        d.rounded_rectangle((cx, 58, x1 - 120, 84), 10, fill=(55, 58, 78))
        fw = (x1 - 120 - cx) * conf / 100
        if fw > 6:
            d.rounded_rectangle((cx, 58, cx + fw, 84), 10, fill=RED)
        d.text((x1 - 22, 40), f"{conf}%", font=font("impact.ttf", 50), fill=RED if conf >= 50 else accent(),
               anchor="ra")
        # субтитры
        li, wi = cap
        if li >= 0:
            ln = self.lines[li]
            f = font("segoeuib.ttf", 58)
            words = [w["text"] for w in ln.words]
            # страница по 6 слов вокруг текущего
            page = max(0, wi) // 6
            idx = list(range(page * 6, min(len(words), page * 6 + 6)))
            rows, cur, x = [], [], 0
            for i in idx:
                ww = f.getlength(words[i] + " ")
                if x + ww > BOARD_PX - 40 and cur:
                    rows.append(cur)
                    cur, x = [], 0
                cur.append(i)
                x += ww
            rows.append(cur)
            y = CAP_Y - PANEL_Y
            for row in rows:
                tw = sum(f.getlength(words[i] + " ") for i in row)
                xx = W / 2 - tw / 2
                for i in row:
                    d.text((xx, y), words[i], font=f, fill=accent() if i == wi else (255, 255, 255),
                           stroke_width=3, stroke_fill=(0, 0, 0))
                    xx += f.getlength(words[i] + " ")
                y += 72
        return img

    def _cap(self, t: float) -> tuple:
        for i, ln in enumerate(self.lines):
            if ln.start <= t <= ln.start + ln.dur + 0.2:
                rel = t - ln.start
                wi = max([k for k, w in enumerate(ln.words) if w["t0"] <= rel], default=-1)
                return (i, wi)
        return (-1, -1)

    def frame(self, t: float) -> Image.Image:
        R.VARIANT = self.variant
        si = max(i for i, s in enumerate(self.segs) if s.start <= t)
        s = self.segs[si]
        img = Image.new("RGB", (W, H), BG)
        img.paste(self._top(t >= self.cta_t), (0, 0))
        img.paste(self._board(s, t - s.start), (BOARD_X, BOARD_Y))
        img.paste(self._bottom(panel_state(s, t - s.start, self.ep), self._cap(t)), (0, PANEL_Y))
        return img

    def render(self, out_mp4: Path, work: Path) -> Path:
        audio = mix_audio(self.lines, self.sounds, self.total)
        wav = work / f"{out_mp4.stem}.wav"
        write_wav(wav, audio)
        cmd = [ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
               "-r", str(FPS), "-i", "-", "-i", str(wav), "-map", "0:v", "-map", "1:a",
               "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p",
               "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "160k", "-ar", str(SR),
               "-movflags", "+faststart", "-shortest", str(out_mp4)]
        R.VARIANT = self.variant
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        frame = Image.new("RGB", (W, H), BG)
        frame.paste(self._top(), (0, 0))
        si, bkey, pkey, buf = 0, None, None, b""
        top_cta = False
        for n in range(int(self.total * FPS)):
            t = n / FPS
            while si + 1 < len(self.segs) and self.segs[si + 1].start <= t:
                si += 1
            s = self.segs[si]
            tl = t - s.start
            k = (si, "static") if s.kind == "ply" and tl >= s.anim + 0.6 else (
                (si, round(card_alpha(s, tl) * 24)) if s.kind != "ply" else None)
            changed = False
            if not top_cta and t >= self.cta_t:
                frame.paste(self._top(True), (0, 0))
                top_cta, changed = True, True
            if k is None or k != bkey:
                frame.paste(self._board(s, tl), (BOARD_X, BOARD_Y))
                bkey, changed = k, True
            st = panel_state(s, tl, self.ep)
            pk = (st, self._cap(t))
            if pk != pkey:
                frame.paste(self._bottom(*pk), (0, PANEL_Y))
                pkey, changed = pk, True
            if changed or not buf:
                buf = frame.tobytes()
            proc.stdin.write(buf)
        proc.stdin.close()
        if proc.wait() != 0:
            raise RuntimeError("ffmpeg завершился с ошибкой")
        wav.unlink(missing_ok=True)
        return out_mp4


def render_all(out: Path, only: str | None = None) -> None:
    clips = json.loads((out / "clips.json").read_text("utf-8"))
    for c in clips:
        if only and c["id"] != only:
            continue
        mp4 = out / f"{c['id']}.mp4"
        if mp4.exists() and not only:
            continue
        r = ShortRenderer(c, out.parent / "tts")
        r.render(mp4, out)
        print(f"  {c['id']}: {r.total:.1f} c, раунд {c['round'] + 1}, {c['kind']} — {c['copy']['title']}", flush=True)


# ------------------------------------------------------------------ загрузка (общая очередь, 2 слота в день)

def _queues(base: Path) -> list[dict]:
    """Все выпуски с готовыми Shorts: состояние, очередь и «не раньше» (публикация полного ролика)."""
    qs = []
    for ep in sorted(base.glob("ep*")):
        out = ep / "shorts"
        if not (out / "clips.json").exists():
            continue
        state_p = out / "uploaded.json"
        state = json.loads(state_p.read_text("utf-8")) if state_p.exists() else {}
        clips = [c for c in json.loads((out / "clips.json").read_text("utf-8"))
                 if c["id"] not in state and (out / f"{c['id']}.mp4").exists()]
        if not (ep / "upload.json").exists():
            continue  # полный ролик ещё не загружен — его шортсы не выпускаем
        full = json.loads((ep / "upload.json").read_text("utf-8"))
        qs.append({"out": out, "state_p": state_p, "state": state, "clips": clips, "full": full,
                   "not_before": datetime.fromisoformat(full["publish_at"]) if full and full.get("publish_at") else None})
    return qs


def _busy_times(qs: list[dict]) -> list[datetime]:
    ts = [datetime.fromisoformat(v["publish_at"]) for q in qs for v in q["state"].values()]
    ts += [q["not_before"] for q in qs if q["not_before"]]  # в момент выхода большого ролика шортс не ставим
    return ts


def _next_slot(busy: list[datetime], not_before: datetime | None) -> datetime:
    now = datetime.now(timezone.utc)
    lo = max(now + timedelta(minutes=45), not_before or now)
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    while True:
        for h in SLOTS_UTC:
            slot = day.replace(hour=h)
            if slot >= lo and all(abs(slot - b) >= MIN_GAP for b in busy):
                return slot
        day += timedelta(days=1)


def upload_next(base: Path, n: int = 2) -> int:
    """Загружает до n следующих Shorts по всем выпускам: очереди чередуются, каждый — в ближайший свободный слот,
    шортсы выпуска — не раньше публикации его полного ролика."""
    from chess_slop.upload import CATEGORY_GAMING, CHANNEL_TITLE, chess_settings
    from shorts_slop.uploader import channel_title, get_credentials, upload_video

    if (base / "clips.json").exists():  # передали папку shorts одного выпуска
        base = base.parent.parent
    qs = [q for q in _queues(base) if q["clips"]]
    if not qs:
        print("Очередь шахматных Shorts пуста")
        return 0
    creds = get_credentials(chess_settings())
    if channel_title(creds) != CHANNEL_TITLE:
        raise RuntimeError("Токен не от Nerfed Chess — python -m chess_slop auth")
    all_qs = _queues(base)
    busy = _busy_times(all_qs)
    done, k = 0, 0
    while done < n and any(q["clips"] for q in qs):
        # заполняем ближайший свободный слот; если он подходит нескольким выпускам — тому, что дольше не выходил
        live = [q for q in qs if q["clips"]]

        def last_pub(q: dict) -> datetime:
            return max((datetime.fromisoformat(v["publish_at"]) for v in q["state"].values()),
                       default=datetime.min.replace(tzinfo=timezone.utc))

        q = min(live, key=lambda q: (_next_slot(busy, q["not_before"]), last_pub(q)))
        c = q["clips"].pop(0)
        cp = c["copy"]
        variant = c.get("variant")
        desc = cp["description"]
        if q["full"]:
            label = "Full episode" if variant == "multiverse" else "Full video — every round, every nerf"
            desc += f"\n\n{label}: https://youtu.be/{q['full']['video_id']}"
        desc += "\n\n#chess #stockfish #shorts"
        tags = ["chess", "stockfish", "chess but", "chess variant", "nerfed chess"]
        tags += {"bomb": ["bomb chess", "atomic chess", "exploding pawns"],
                 "villain": ["supervillain chess", "mind control chess", "villain king"],
                 "multiverse": ["chess multiverse", "endgame"]}.get(variant,
                                                                                         ["alien chess"])
        slot = _next_slot(busy, q["not_before"])
        vid = upload_video(creds, q["out"] / f"{c['id']}.mp4", cp["title"][:95], desc, tags,
                           CATEGORY_GAMING, privacy="private", publish_at=slot, language="en")
        q["state"][c["id"]] = {"video_id": vid, "publish_at": slot.isoformat(), "title": cp["title"]}
        q["state_p"].write_text(json.dumps(q["state"], ensure_ascii=False, indent=1), "utf-8")
        busy.append(slot)
        print(f"  {q['out'].parent.name}/{c['id']} → https://youtu.be/{vid}, публикация {slot.astimezone():%d.%m %H:%M}")
        done += 1
    left = sum(len(q["clips"]) for q in qs)
    print(f"В очереди осталось: {left}")
    return done
