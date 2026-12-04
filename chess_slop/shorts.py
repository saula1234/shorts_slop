"""Shorts для Nerfed Chess из партий выпуска: лучшие концовки → 9:16 → очередь «один в день».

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

from chess_slop.episode import LADDER, VALUE
from chess_slop.render import (ALIEN_GREEN, BEAM_ANIM, BG, BOARD, BX, BY, CARD_BG, FPS, GREY, MOVE_ANIM, RED, Line,
                               Seg, card_alpha, mix_audio, panel_state, render_left, write_wav)
from chess_slop.script import notable_events
from chess_slop.sim import run_series
from chess_slop.sprites import font
from chess_slop.voice import SR, ffmpeg_bin, tts

W, H = 1080, 1920
BOARD_PX = 1000
BOARD_X, BOARD_Y = (W - BOARD_PX) // 2, 470
PANEL_Y = BOARD_Y + BOARD_PX + 24
CAP_Y = PANEL_Y + 150
MAX_PLIES = 18
PUBLISH_HOUR_UTC = 17  # 12:00 в Нью-Йорке — вечер в Европе


# ------------------------------------------------------------------ отбор отрезков

def _clip_from_game(g: dict, rnd: int) -> dict | None:
    plies = g["plies"]
    end = len(plies) - 1
    beams = [i for i, p in enumerate(plies) if p["kind"] == "beam"]
    if g["result"] == "alien_win" and g["reason"] == "king_beamed":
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
    s = sum(2 + VALUE.get(p["captured"] or "", 0) for p in seg if p["kind"] == "beam")
    s += 8 if kind == "win" else 4
    s += 3 * sum(1 for p in seg if p["kind"] == "beam" and p["captured"] == "queen")
    s -= 0.4 * max(0, len(seg) - 12)
    return {"round": rnd, "seed": g["seed"], "start": start, "end": end, "kind": kind, "score": round(s, 1),
            "game": g}


def harvest(out: Path, per_round: int = 24, wins_per_round: int = 2, losses: int = 2) -> list[dict]:
    by_round: list[list[dict]] = []
    for i, rules in enumerate(LADDER):
        games = run_series(rules, per_round, workers=4, seed0=1000 * (i + 1))
        cands = [c for g in games if (c := _clip_from_game(g, i))]
        cands.sort(key=lambda c: c["score"], reverse=True)
        picked = [c for c in cands if c["kind"] == "win"][:wins_per_round]
        picked += [c for c in cands if c["kind"] == "loss"][:losses if i == len(LADDER) - 1 else 0]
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


def _clip_brief(c: dict) -> str:
    from chess_slop.render import confidence

    r = LADDER[c["round"]]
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


def write_copy(out: Path) -> list[dict]:
    from shorts_slop.config import Settings
    from shorts_slop.llm import LLM

    clips = json.loads((out / "clips.json").read_text("utf-8"))
    llm = LLM(Settings.from_env())
    data = llm.json(SYSTEM, USER_TMPL.format(clips="\n".join(_clip_brief(c) for c in clips)),
                    temperature=1.0, max_tokens=12000, thinking=True)
    by_id = {s["id"]: s for s in data.get("shorts", [])}
    for c in clips:
        c["copy"] = by_id.get(c["id"])
    clips = [c for c in clips if c.get("copy")]
    (out / "clips.json").write_text(json.dumps(clips, ensure_ascii=False), "utf-8")
    print(llm.report())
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
        rules = LADDER[clip["round"]]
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
        charge = plies[s0 - 1]["charge"] if s0 > 0 else rules.charge_every
        wm = sum(1 for p in plies[:s0] if p["side"] == "white")

        def say(text: str, at: float) -> float:
            a, w = tts(text, cache)
            ln = Line(at, a, w, text)
            self.lines.append(ln)
            return at + ln.dur

        t = 0.0
        self.segs.append(Seg("card", t, 0, fen, dur=0.7, card_for=0.0, eval_before=ev, charge_before=charge,
                             white_moves_before=wm))
        intro_end = say(cp["intro"], 0.15)
        t = 0.7
        last = None
        for i in range(s0, clip["end"] + 1):
            p = plies[i]
            beam = p["kind"] == "beam"
            anim = BEAM_ANIM if beam else MOVE_ANIM * 0.9
            dur = anim + (0.2 if beam else 0.14)
            if i == clip["end"]:
                dur += 0.7
            self.segs.append(Seg("ply", t, 0, fen, dur=dur, ply=p, idx=i, anim=anim, eval_before=ev,
                                 charge_before=charge, white_moves_before=wm, last_move=last))
            self.sounds.append((t, "beam") if beam else (t + anim * 0.9, "capture" if p["captured"] else "move"))
            if p["note"] in ("check", "checkmate"):
                self.sounds.append((t + anim + 0.05, "check"))
            t += dur
            fen, ev, charge = p["fen_after"], p["eval_white"], p["charge"]
            last = (chess.parse_square(p["uci"][:2]), chess.parse_square(p["uci"][2:4]), beam)
            wm += p["side"] == "white"
        t = max(t, intro_end + 0.3)
        win = clip["kind"] == "win"
        end = Seg("end", t, 0, fen, title="ALIEN WINS" if win else "STOCKFISH WINS",
                  subtitle="king abducted" if win else "the alien has fallen",
                  accent=ALIEN_GREEN if win else RED, eval_before=ev, charge_before=charge,
                  white_moves_before=wm, last_move=last)
        self.sounds.append((t, "win" if win else "lose"))
        out_end = say(cp["outro"], t + 0.35)
        end.dur = max(1.8, out_end - t + 0.6)
        self.segs.append(end)
        self.total = t + end.dur

    # --- кадр
    def _board(self, s: Seg, tl: float) -> Image.Image:
        img = render_left(s, tl, self.rules, None)
        crop = img.crop((BX - 14, BY - 14, BX + BOARD + 14, BY + BOARD + 14))
        return crop.resize((BOARD_PX, BOARD_PX), Image.BILINEAR)

    def _top(self) -> Image.Image:
        img = Image.new("RGB", (W, BOARD_Y), BG)
        d = ImageDraw.Draw(img)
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
            d.text((W / 2, y + i * lh), row, font=f, fill=(255, 255, 255) if i % 2 == 0 else ALIEN_GREEN,
                   anchor="ma", stroke_width=5, stroke_fill=(0, 0, 0))
        r = LADDER[self.c["round"]]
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
        # заряд луча
        d.text((x0 + 26, 14), "BEAM", font=lab, fill=GREY)
        gap, mw = 8, 300
        segw = (mw - gap * (every - 1)) / every
        for i in range(every):
            sx = x0 + 26 + i * (segw + gap)
            d.rounded_rectangle((sx, 52, sx + segw, 84), 8, fill=ALIEN_GREEN if 0 <= i < charge else (55, 58, 78))
        status = "ALIEN LOST" if charge < 0 else ("READY!" if charge >= every else f"{charge}/{every}")
        d.text((x0 + 26 + mw + 20, 44), status, font=font("impact.ttf", 44),
               fill=RED if charge < 0 else (ALIEN_GREEN if charge >= every else GREY))
        # уверенность Stockfish
        cx = x0 + 560
        d.text((cx, 14), "STOCKFISH CONFIDENCE", font=lab, fill=GREY)
        d.rounded_rectangle((cx, 58, x1 - 120, 84), 10, fill=(55, 58, 78))
        fw = (x1 - 120 - cx) * conf / 100
        if fw > 6:
            d.rounded_rectangle((cx, 58, cx + fw, 84), 10, fill=RED)
        d.text((x1 - 22, 40), f"{conf}%", font=font("impact.ttf", 50), fill=RED if conf >= 50 else ALIEN_GREEN,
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
                    d.text((xx, y), words[i], font=f, fill=ALIEN_GREEN if i == wi else (255, 255, 255),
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
        si = max(i for i, s in enumerate(self.segs) if s.start <= t)
        s = self.segs[si]
        img = Image.new("RGB", (W, H), BG)
        img.paste(self._top(), (0, 0))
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
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        frame = Image.new("RGB", (W, H), BG)
        frame.paste(self._top(), (0, 0))
        si, bkey, pkey, buf = 0, None, None, b""
        for n in range(int(self.total * FPS)):
            t = n / FPS
            while si + 1 < len(self.segs) and self.segs[si + 1].start <= t:
                si += 1
            s = self.segs[si]
            tl = t - s.start
            k = (si, "static") if s.kind == "ply" and tl >= s.anim + 0.6 else (
                (si, round(card_alpha(s, tl) * 24)) if s.kind != "ply" else None)
            changed = False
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


# ------------------------------------------------------------------ загрузка (по одному в день)

def _next_slot(state: dict) -> datetime:
    now = datetime.now(timezone.utc)
    last = max((datetime.fromisoformat(v["publish_at"]) for v in state.values()), default=None)
    slot = now.replace(hour=PUBLISH_HOUR_UTC, minute=0, second=0, microsecond=0)
    while slot < now + timedelta(minutes=45) or (last and slot < last + timedelta(hours=20)):
        slot += timedelta(days=1)
    return slot


def upload_next(out: Path, n: int = 1) -> int:
    """Загружает до n следующих Shorts из очереди с отложенной публикацией (по одному на день)."""
    from chess_slop.upload import CATEGORY_GAMING, CHANNEL_TITLE, chess_settings
    from shorts_slop.uploader import channel_title, get_credentials, upload_video

    state_p = out / "uploaded.json"
    state = json.loads(state_p.read_text("utf-8")) if state_p.exists() else {}
    clips = [c for c in json.loads((out / "clips.json").read_text("utf-8"))
             if c["id"] not in state and (out / f"{c['id']}.mp4").exists()]
    if not clips:
        print("Очередь шахматных Shorts пуста")
        return 0
    creds = get_credentials(chess_settings())
    if channel_title(creds) != CHANNEL_TITLE:
        raise RuntimeError("Токен не от Nerfed Chess — python -m chess_slop auth")
    full = out.parent / "upload.json"
    full_url = f"https://youtu.be/{json.loads(full.read_text('utf-8'))['video_id']}" if full.exists() else ""
    done = 0
    for c in clips[:n]:
        cp = c["copy"]
        desc = cp["description"]
        if full_url:
            desc += f"\n\nFull video — every round, every nerf: {full_url}"
        desc += "\n\n#chess #stockfish #shorts"
        slot = _next_slot(state)
        vid = upload_video(creds, out / f"{c['id']}.mp4", cp["title"][:95], desc,
                           ["chess", "stockfish", "chess but", "chess variant", "alien chess", "nerfed chess"],
                           CATEGORY_GAMING, privacy="private", publish_at=slot, language="en")
        state[c["id"]] = {"video_id": vid, "publish_at": slot.isoformat(), "title": cp["title"]}
        state_p.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
        print(f"  {c['id']} → https://youtu.be/{vid}, публикация {slot.astimezone():%d.%m %H:%M}")
        done += 1
    left = len(clips) - done
    print(f"В очереди осталось: {left}")
    return done
