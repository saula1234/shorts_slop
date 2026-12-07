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


# ------------------------------------------------------------------ вариант «бомбы»

def notable_events_bomb(game: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    fen_before = game["start_fen"]
    bombs_before = set(game["start_bombs"])
    for i, p in enumerate(game["plies"]):
        frm, to = p["uci"][:2], p["uci"][2:4]
        mover = _piece_at(fen_before, frm)
        desc = None
        if p.get("blasts"):
            gone = ", ".join(f"{d['color']} {d['piece']}" for d in p["destroyed"])
            desc = f"Black {mover} takes the BOMB pawn on {to} — BOOM, destroyed: {gone}"
            if p["note"] == "king_exploded":
                desc += " — THE BLACK KING IS BLOWN UP, BOMBS WIN"
            elif p["note"] == "self_destruct":
                desc += " — the WHITE king was in the blast, BOMBS LOSE"
            elif p["note"] == "king_exposed":
                desc += " — the blast left the black king exposed to a pawn, BOMBS WIN"
        elif p["note"] == "checkmate":
            desc = f"{p['side'].title()} {mover} {frm}-{to}: CHECKMATE"
        elif p["side"] == "black" and p["captured"]:
            desc = f"Black {mover} captures a normal (non-bomb) pawn on {to}" if to not in bombs_before \
                else f"Black {mover} captures on {to}"
        elif p["side"] == "black" and p["note"] == "check":
            desc = f"Black {mover} {frm}-{to} checks the white king"
        elif p["side"] == "white" and p["captured"]:
            desc = f"White {'bomb ' if frm in bombs_before else ''}pawn captures the black {p['captured']} on {to}" \
                if mover == "pawn" else f"White king captures the black {p['captured']} on {to}"
        elif p["side"] == "white" and mover == "pawn" and frm in bombs_before and i < 8:
            desc = f"White pushes a bomb pawn {frm}-{to} (Stockfish thinks it's a normal pawn)"
        if i == 0:
            desc = desc or f"First move: white {mover} {frm}-{to}"
        if desc:
            out.append({"ply": i, "side": p["side"], "event": desc, "bombs_left": len(p["bombs"])})
        fen_before = p["fen_after"]
        bombs_before = set(p["bombs"])
    return out


SYSTEM_BOMB = """You write narration for a YouTube video in the "Chess, but..." genre (think Chesslitics / ChessBattle style).
Premise: White has only a king and 8 pawns. Some of those pawns are secretly BOMBS (viewers see them red with a lit fuse).
Stockfish (playing Black with the full army) thinks they are ordinary pawns and has no idea. When a black piece captures a
bomb pawn, it EXPLODES: every non-pawn piece in the blast zone around it is destroyed — including the piece that took it,
and including KINGS. Blowing up the black king = instant win for the bombs. Our own king caught in a blast = loss.
Pawns survive blasts, so there are no chain reactions. Stockfish keeps eating "free pawns" and keeps getting blown up.
Hook of the series: EVERY TIME THE BOMBS WIN, THEY GET NERFED (fewer bombs, then a smaller blast). Last round they lose.

Voice: energetic, witty YouTube narrator, short punchy sentences, personify Stockfish ("Stockfish is 96% sure it's winning.
It has no idea."). Spoken English only: no emojis, no hashtags, no stage directions, no algebraic notation like "Qxd4" —
squares like "f6" are fine but use sparingly. Every line is read by TTS separately.
Answer strictly in json."""

USER_TMPL_BOMB = """The video opens with a cold open: a flash-forward to the biggest explosion of the episode:
{teaser}
Then the intro and five rounds. Rounds with the key moments of the chosen game (ply = index of half-move in the game;
comments must use only these ply numbers, and the narration plays right after that half-move happens while the board
pauses; for explosions it plays right after the blast):

{rounds}

Write json in exactly this format:
{{
  "title": "YouTube title, <= 70 chars, curiosity + stakes, e.g. 'Every Time My Bomb Pawns Win, I Nerf Them (vs Stockfish)'",
  "description": "2-3 sentence YouTube description",
  "tags": ["10-15 tags"],
  "cold_open": ["1-2 lines, max 18 words total, played over that explosion. Pure hook/reaction, no rules yet"],
  "intro": ["3-4 lines: explain the setup, the secret bombs and the nerf rule fast. ~40-60 words total"],
  "rounds": [
    {{"no": 1,
      "intro": ["1 line: round number, what got nerfed (round 1: just the starting stats)"],
      "comments": [{{"ply": 0, "text": "one line, 6-20 words"}}],
      "outro": ["1 line reacting to the result"]}}
  ],
  "outro": ["2 lines: wrap-up and a reason to subscribe / tease the next challenge"]
}}
Rules:
- Pacing is everything: the video must stay under 6 minutes. Total narration 450-600 words.
- 2-5 comments per round (round 1: 2-3). ALWAYS comment the final ply of each game and the biggest explosions.
  Don't narrate every move like a list — react, joke, build tension, give Stockfish an inner voice, use the
  confidence % ("Stockfish: ninety-four percent sure"), count what got vaporized.
- Round outros are punchy reactions (a joke or a cliffhanger about the next nerf), NOT summaries; never start
  them with "Round N:".
- Use the test-series win rates to raise stakes ("in testing they won only eleven out of thirty-six").
- Vary the jokes, don't repeat phrases or sentence shapes between rounds (avoid saying "boom" more than twice).
- The viewer SEES the board, so never just describe the move ("A pawn takes a bomb and destroys a knight").
  React instead: jokes, Stockfish's inner monologue, fake-confident commentary, running gags (Stockfish calling
  them "free pawns", a body count, the narrator's fake regret about nerfing). At least half the comments should be
  funny, not informative.
- The cold open must be a punchy reaction a stranger instantly gets, NOT a move description. Good shape:
  "Stockfish just lost its king... to a pawn." / "This pawn is about to delete five pieces at once."
- Round intros must be short (max 20 words) and must not just repeat the test numbers every time."""


def round_brief_bomb(r: dict[str, Any]) -> str:
    g, rules = r["game"], r["rules"]
    n = 2 * rules["radius"] + 1
    lines = [f"ROUND {r['no']} — rules: {rules['bombs']} bomb pawns, blast zone {n}x{n} ({r['nerf']}). "
             f"In our test series the bombs won {r['series']['alien_wins']}/{r['series']['games']} games.",
             f"Shown game: {g['result'].replace('alien_win', 'bombs_win')} by {g['reason']} after {g['white_moves']} "
             f"white moves, {g['beams']} explosions. Last ply index: {len(g['plies']) - 1}.",
             "Key moments:"]
    for e in notable_events_bomb(g):
        lines.append(f"  ply {e['ply']}: {e['event']} (bombs left: {e['bombs_left']})")
    return "\n".join(lines)


def teaser_brief(episode: dict[str, Any]) -> str:
    from chess_slop.render import pick_teaser
    tz = pick_teaser(episode)
    if not tz:
        return "(none)"
    ri, j = tz
    p = episode["rounds"][ri]["game"]["plies"][j]
    if p["kind"] == "control":
        return f"Round {ri + 1}: the villain mind-controls the black {p['captured']}" + \
            (" — Stockfish's own king switches sides, villain wins" if p["note"] == "king_controlled" else "")
    gone = ", ".join(f"{d['color']} {d['piece']}" for d in p["destroyed"])
    return f"Round {ri + 1}: black takes a bomb pawn, the blast destroys {gone}" + \
        (" — the black king is blown up" if p["note"] == "king_exploded" else "")


# ------------------------------------------------------------------ вариант «король-суперзлодей»

def notable_events_villain(game: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    fen_before = game["start_fen"]
    minions_before: set[str] = set()
    for i, p in enumerate(game["plies"]):
        frm, to = p["uci"][:2], p["uci"][2:4]
        mover = _piece_at(fen_before, frm)
        desc = None
        if p["kind"] == "control":
            desc = f"MIND CONTROL: the villain king turns the black {p['captured']} on {to} into his minion"
            if p["note"] == "king_controlled":
                desc += " — THE BLACK KING IS MIND-CONTROLLED, VILLAIN WINS"
        elif p["note"] == "checkmate":
            who = "Villain's minion" if p["side"] == "white" and frm in minions_before else p["side"].title()
            desc = f"{who} {mover} {frm}-{to}: CHECKMATE"
        elif p["side"] == "black" and p["captured"] and to in minions_before:
            desc = f"Black {mover} captures the villain's minion {p['captured']} on {to}"
        elif p["side"] == "white" and p["captured"]:
            who = f"minion {mover}" if frm in minions_before else "villain king"
            desc = f"The {who} captures the black {p['captured']} on {to}"
        elif p["side"] == "black" and p["note"] == "check":
            desc = f"Black {mover} {frm}-{to} checks the villain king"
        if i == 0:
            desc = desc or f"First move: villain king {frm}-{to}"
        if desc:
            out.append({"ply": i, "side": p["side"], "event": desc, "minions": len(p["minions"]),
                        "stockfish_eval_cp": p["eval_white"] if abs(p["eval_white"]) < 90_000 else None})
        fen_before = p["fen_after"]
        minions_before = set(p["minions"])
    return out


SYSTEM_VILLAIN = """You write narration for a YouTube video in the "Chess, but..." genre (think Chesslitics / ChessBattle style).
Premise: White has ONLY a king — but the king is a SUPERVILLAIN named ENDGAME (viewers see an iron prison mask under a green hood, glowing purple eyes).
Stockfish (playing Black with the full army of 16) thinks it is an ordinary lonely king. Secret power: MIND CONTROL —
when charged, instead of moving, the villain takes over any black piece within N squares: it turns white and fights
for him as a "minion" (purple aura). Mind-controlling the black KING = instant win. After each use it recharges for
M moves. So Stockfish's army slowly betrays it.
Hook of the series: EVERY TIME THE VILLAIN WINS, HE GETS NERFED (smaller range, longer recharge). Last round he loses.
It's an original villain — never mention any movie, comic, studio or existing character names.

Voice: energetic, witty YouTube narrator, short punchy sentences, give the villain a dramatic evil persona and Stockfish
an inner voice ("Stockfish is 96% sure it's winning. Its own queen disagrees."). Spoken English only: no emojis,
no hashtags, no stage directions, no algebraic notation like "Qxd4" — squares like "f6" are fine but use sparingly.
Every line is read by TTS separately. Answer strictly in json."""

USER_TMPL_VILLAIN = """The video opens with a cold open: a flash-forward to the most dramatic mind control of the episode:
{teaser}
Then the intro and five rounds. Rounds with the key moments of the chosen game (ply = index of half-move in the game;
comments must use only these ply numbers, and the narration plays right after that half-move happens while the board
pauses):

{rounds}

Write json in exactly this format:
{{
  "title": "YouTube title, <= 70 chars, curiosity + stakes, e.g. 'My King Is a Supervillain — Every Win, I Nerf Him (vs Stockfish)'",
  "description": "2-3 sentence YouTube description",
  "tags": ["10-15 tags"],
  "cold_open": ["1-2 lines, max 18 words total, played over that moment. Pure hook/reaction, no rules yet"],
  "intro": ["3-4 lines: explain the setup, the secret mind control and the nerf rule fast. ~40-60 words total"],
  "rounds": [
    {{"no": 1,
      "intro": ["1 line: round number, what got nerfed (round 1: just the starting stats)"],
      "comments": [{{"ply": 0, "text": "one line, 6-20 words"}}],
      "outro": ["1 line reacting to the result"]}}
  ],
  "outro": ["2 lines: wrap-up and a reason to subscribe / tease the next challenge"]
}}
Rules:
- Pacing is everything: the video must stay under 6 minutes. Total narration 450-600 words.
- 2-5 comments per round (round 1: 2-3). ALWAYS comment the final ply of each game and the biggest mind controls
  (queen, king). Don't narrate every move like a list — react, joke, build tension.
- The viewer SEES the board, so never just describe the move. React instead: the villain's evil monologue, Stockfish's
  inner voice, betrayal jokes (its own pieces switching sides), a minion count, the narrator's fake regret about
  nerfing. At least half the comments should be funny, not informative.
- The cold open must be a punchy reaction a stranger instantly gets, NOT a move description. Good shape:
  "Stockfish's own king just switched sides." / "Watch Stockfish's queen betray it."
- Round intros must be short (max 20 words) and must not just repeat the test numbers every time.
- Round outros are punchy reactions (a joke or a cliffhanger about the next nerf), NOT summaries; never start
  them with "Round N:".
- Use the test-series win rates to raise stakes at least twice ("in testing he won only two out of thirty-six").
- Vary the jokes, don't repeat phrases or sentence shapes between rounds."""


def round_brief_villain(r: dict[str, Any]) -> str:
    g, rules = r["game"], r["rules"]
    lines = [f"ROUND {r['no']} — rules: mind-control range {rules['control_range']} squares, recharge every "
             f"{rules['charge_every']} moves ({r['nerf']}). In our test series the villain won "
             f"{r['series']['alien_wins']}/{r['series']['games']} games.",
             f"Shown game: {g['result'].replace('alien_win', 'villain_win')} by {g['reason']} after "
             f"{g['white_moves']} villain moves, {g['beams']} mind controls. Last ply index: {len(g['plies']) - 1}.",
             "Key moments:"]
    for e in notable_events_villain(g):
        ev_s = f", Stockfish eval {e['stockfish_eval_cp']:+d} cp from White's view" if e["stockfish_eval_cp"] is not None else ""
        lines.append(f"  ply {e['ply']}: {e['event']} (minions: {e['minions']}{ev_s})")
    return "\n".join(lines)


def write_script(episode: dict[str, Any], out: Path, settings: Settings | None = None) -> dict[str, Any]:
    llm = LLM(settings or Settings.from_env())
    if episode.get("variant") == "villain":
        rounds_txt = "\n\n".join(round_brief_villain(r) for r in episode["rounds"])
        system, user = SYSTEM_VILLAIN, USER_TMPL_VILLAIN.format(rounds=rounds_txt, teaser=teaser_brief(episode))
    elif episode.get("variant") == "bomb":
        rounds_txt = "\n\n".join(round_brief_bomb(r) for r in episode["rounds"])
        system, user = SYSTEM_BOMB, USER_TMPL_BOMB.format(rounds=rounds_txt, teaser=teaser_brief(episode))
    else:
        rounds_txt = "\n\n".join(round_brief(r) for r in episode["rounds"])
        system, user = SYSTEM, USER_TMPL.format(rounds=rounds_txt)
    data = llm.json(system, user, temperature=0.9, max_tokens=12000, thinking=True)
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
    out.mkdir(parents=True, exist_ok=True)
    (out / "script.json").write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")
    print(llm.report().encode("ascii", "replace").decode())
    return data
