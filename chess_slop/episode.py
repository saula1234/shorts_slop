"""Эпизод «Every time the Alien wins, it gets NERFED»: лестница раундов → партии → отбор зрелищных.

Результат — episode.json: список раундов с правилами и одной выбранной партией на раунд.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chess_slop.sim import run_series, summarize
from chess_slop.variant import AlienRules

# Каждая победа инопланетянина → нерф. Последний раунд (R1) по прогонам не выигрывается вообще:
# финал «Stockfish наконец ломает пришельца».
LADDER = [
    AlienRules(3, 2, "Round 1"),
    AlienRules(2, 2, "Round 2"),
    AlienRules(2, 3, "Round 3"),
    AlienRules(2, 4, "Round 4"),
    AlienRules(1, 2, "Round 5"),
]
VALUE = {"pawn": 1, "knight": 3, "bishop": 3, "rook": 5, "queen": 9, "king": 0}


def nerf_text(prev: AlienRules | None, cur: AlienRules) -> str:
    if prev is None:
        return f"Beam range {cur.beam_range} · recharge {cur.charge_every} moves"
    parts = []
    if cur.beam_range != prev.beam_range:
        parts.append(f"Beam range {prev.beam_range} → {cur.beam_range}")
    if cur.charge_every != prev.charge_every:
        parts.append(f"Recharge {prev.charge_every} → {cur.charge_every} moves")
    return " · ".join(parts)


def spectacle(g: dict[str, Any], want: str, target_len: int) -> float:
    """Чем зрелищнее партия, тем выше. want — нужный исход (alien_win | stockfish_win)."""
    if g["result"] != want:
        return float("-inf")
    plies = g["plies"]
    beams = [p for p in plies if p["kind"] == "beam"]
    s = 2.0 * min(len(beams), 6) + 0.5 * sum(VALUE.get(p["captured"] or "", 0) for p in beams)
    s += 0.3 * sum(VALUE.get(p["captured"] or "", 0) for p in plies if p["side"] == "white" and p["kind"] == "move")
    s -= 0.7 * max(0, g["white_moves"] - target_len) + 0.3 * max(0, target_len - g["white_moves"])
    checks_on_white = sum(1 for p in plies if p["side"] == "black" and p["note"] == "check")
    s += 0.4 * min(checks_on_white, 5)  # «пришелец под давлением» — драма
    if g["reason"] == "king_beamed":
        s += 6  # финальное похищение короля — лучший финал
    if want == "stockfish_win":
        s += 0.2 * min(g["white_moves"], 40)  # долгое сопротивление интереснее быстрого слива
    return s


def build(out: Path, n_games: int = 24, workers: int = 4) -> dict[str, Any]:
    rounds = []
    prev = None
    for i, rules in enumerate(LADDER):
        final = i == len(LADDER) - 1
        games = run_series(rules, n_games, workers=workers, seed0=1000 * (i + 1))
        print(f"[{rules.label} R{rules.beam_range}/{rules.charge_every}] {summarize(games)}", flush=True)
        want = "stockfish_win" if final else "alien_win"
        target = 6 if i == 0 else 20
        ranked = sorted(games, key=lambda g: spectacle(g, want, target), reverse=True)
        best = ranked[0]
        if best["result"] != want:  # не нашлось нужного исхода — берём что есть
            print(f"  ! нет партии с исходом {want}, беру {best['result']}")
        wins = sum(g["result"] == "alien_win" for g in games)
        rounds.append({
            "no": i + 1,
            "rules": rules.to_dict(),
            "nerf": nerf_text(prev, rules),
            "series": {"games": len(games), "alien_wins": wins},
            "game": best,
        })
        prev = rules
    ep = {"concept": "Every time the Alien wins, it gets NERFED", "rounds": rounds}
    out.mkdir(parents=True, exist_ok=True)
    (out / "episode.json").write_text(json.dumps(ep, ensure_ascii=False), "utf-8")
    return ep
