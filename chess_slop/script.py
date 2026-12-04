"""Сценарий озвучки: ключевые моменты партий → DeepSeek → реплики, привязанные к полуходам."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import chess

from shorts_slop.config import Settings
from shorts_slop.llm import LLM

SQ = chess.square_name


def _piece_at(fen: str, sq: str) -> str:
    p = chess.Board(fen).piece_at(chess.parse_square(sq))
    return chess.piece_name(p.piece_type) if p else "?"


def notable_events(game: dict[str, Any]) -> list[dict[str, Any]]:
    """Полуходы, к которым имеет смысл привязать комментарий (индекс = номер полухода в plies)."""
    out = []
    plies = game["plies"]
    prev_eval = None
    fen_before = game["start_fen"]
    for i, p in enumerate(plies):
        desc = None
        frm, to = p["uci"][:2], p["uci"][2:4]
        if p["kind"] == "beam":
            desc = f"ALIEN BEAM from {frm} abducts the black {p['captured']} on {to}"
            if p["note"] == "king_beamed":
                desc += " — THE KING IS ABDUCTED, ALIEN WINS"
        elif p["side"] == "white" and p["captured"]:
            desc = f"Alien ({'moving like a queen'}) captures the black {p['captured']} on {to}"
        elif p["side"] == "black" and p["note"] == "alien_captured":
            desc = f"Black {_piece_at(fen_before, frm)} captures THE ALIEN on {to}"
        elif p["note"] == "checkmate":
            desc = f"{'Black' if p['side'] == 'black' else 'White'} {_piece_at(fen_before, frm)} {frm}-{to}: CHECKMATE"
        elif p["side"] == "black" and p["note"] == "check":
            desc = f"Black {_piece_at(fen_before, frm)} {frm}-{to} checks the white king"
        elif p["side"] == "black" and p["captured"]:
            desc = f"Black {_piece_at(fen_before, frm)} captures on {to}"
        elif prev_eval is not None and abs(p["eval_white"] - prev_eval) >= 250 and abs(p["eval_white"]) < 90_000:
            desc = f"{p['side']} {frm}-{to}: Stockfish eval swings {prev_eval:+d} → {p['eval_white']:+d} cp"
        if i == 0:
            desc = desc or f"First move: alien {frm}-{to}"
        if desc:
            out.append({"ply": i, "side": p["side"], "event": desc,
                        "stockfish_eval_cp": p["eval_white"] if abs(p["eval_white"]) < 90_000 else None,
                        "beam_charge": p["charge"]})
        prev_eval = p["eval_white"]
        fen_before = p["fen_after"]
    return out


SYSTEM = """You write narration for a YouTube video in the "Chess, but..." genre (think Chesslitics / ChessBattle style).
Premise: White has only a king and ONE ALIEN. The alien moves like a queen — Stockfish (playing Black with the full army)
literally thinks it IS a queen and has no idea about its secret power: an ABDUCTION BEAM that erases any black piece within
N squares (any direction, through pieces). Beaming the king = instant win. After each beam it needs to recharge for M moves.
Hook of the series: EVERY TIME THE ALIEN WINS, IT GETS NERFED. Last round it finally loses.

Voice: energetic, witty YouTube narrator, short punchy sentences, personify Stockfish ("Stockfish is 96% sure it's winning.
It has no idea."). Spoken English only: no emojis, no hashtags, no stage directions, no algebraic notation like "Qxd4" —
squares like "f6" are fine but use sparingly. Every line is read by TTS separately.
Answer strictly in json."""

USER_TMPL = """Rounds with the key moments of the chosen game (ply = index of half-move in the game; comments must use only
these ply numbers, and the narration plays right after that half-move happens while the board pauses):

{rounds}

Write json in exactly this format:
{{
  "title": "YouTube title, <= 70 chars, curiosity + stakes, e.g. 'Every Time The Alien Wins, I Nerf It (vs Stockfish)'",
  "description": "2-3 sentence YouTube description",
  "tags": ["10-15 tags"],
  "intro": ["3-5 lines: hook in the first sentence, explain the alien, the beam, and the nerf rule. ~45-70 words total"],
  "rounds": [
    {{"no": 1,
      "intro": ["1-2 lines: round number, what got nerfed (round 1: just the starting stats)"],
      "comments": [{{"ply": 0, "text": "one line, 6-22 words"}}],
      "outro": ["1 line reacting to the result"]}}
  ],
  "outro": ["2-3 lines: wrap-up and a reason to subscribe / tease the next challenge"]
}}
Rules:
- The FIRST intro sentence is the hook and must create tension in under 12 words, e.g. "Stockfish has all
  sixteen pieces. I have a king... and this guy." Then explain the beam and the nerf rule quickly.
- 3-6 comments per round (round 1: 2-3), spread across the game. ALWAYS comment the final ply of each game and the
  biggest beams. Don't narrate every move like a list ("The alien beams X. The alien beams Y.") — react, joke,
  build tension, give Stockfish an inner voice, use the confidence % ("Stockfish: ninety-four percent sure").
- Round outros are punchy reactions (a joke or a cliffhanger about the next nerf), NOT summaries; never start
  them with "Round N:". Round intros may start with the round number.
- Use the test-series win rates to raise stakes ("in testing it won only five out of twenty-four").
- Total narration 550-750 words. Vary the jokes, don't repeat phrases or sentence shapes between rounds."""


def round_brief(r: dict[str, Any]) -> str:
    g = r["game"]
    ev = notable_events(g)
    lines = [f"ROUND {r['no']} — rules: beam range {r['rules']['beam_range']} squares, recharge every "
             f"{r['rules']['charge_every']} moves ({r['nerf']}). In our test series the alien won "
             f"{r['series']['alien_wins']}/{r['series']['games']} games.",
             f"Shown game: {g['result']} by {g['reason']} after {g['white_moves']} alien moves, {g['beams']} beams. "
             f"Last ply index: {len(g['plies']) - 1}.",
             "Key moments:"]
    for e in ev:
        ev_s = f" (Stockfish eval {e['stockfish_eval_cp']:+d} cp from White's view)" if e["stockfish_eval_cp"] is not None else ""
        lines.append(f"  ply {e['ply']}: {e['event']}{ev_s}")
    return "\n".join(lines)


def write_script(episode: dict[str, Any], out: Path, settings: Settings | None = None) -> dict[str, Any]:
    llm = LLM(settings or Settings.from_env())
    rounds_txt = "\n\n".join(round_brief(r) for r in episode["rounds"])
    data = llm.json(SYSTEM, USER_TMPL.format(rounds=rounds_txt), temperature=0.9, max_tokens=12000, thinking=True)
    # санитария: комментарии только к существующим полуходам, по возрастанию, без дублей
    for r_s, r in zip(data.get("rounds", []), episode["rounds"]):
        n = len(r["game"]["plies"])
        seen, clean = set(), []
        for c in sorted(r_s.get("comments", []), key=lambda c: int(c.get("ply", -1))):
            ply = int(c.get("ply", -1))
            if 0 <= ply < n and ply not in seen and c.get("text", "").strip():
                seen.add(ply)
                clean.append({"ply": ply, "text": c["text"].strip()})
        r_s["comments"] = clean
    print(llm.report())
    out.mkdir(parents=True, exist_ok=True)
    (out / "script.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    return data
