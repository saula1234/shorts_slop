"""Эпизод «Every time it wins, it gets NERFED»: лестница раундов → партии → отбор зрелищных.

Варианты: alien (пришелец с лучом, variant.py) и bomb (пешки-бомбы, bomb.py).
Результат — episode.json: вариант, раунды с правилами и одной выбранной партией на раунд.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from chess_slop.sim import run_series, summarize
from chess_slop.bomb import BombRules
from chess_slop.variant import AlienRules
from chess_slop.villain import VillainRules

# Каждая победа инопланетянина → нерф. Последний раунд (R1) по прогонам не выигрывается вообще:
# финал «Stockfish наконец ломает пришельца».
LADDER = [
    AlienRules(3, 2, "Round 1"),
    AlienRules(2, 2, "Round 2"),
    AlienRules(2, 3, "Round 3"),
    AlienRules(2, 4, "Round 4"),
    AlienRules(1, 2, "Round 5"),
]
# Пешки-бомбы: бомб 8 → 2, потом взрыв 5x5 → 3x3. Прогоны (36 партий): ~85% → 86% → 67% → 31% → ~5%.
BOMB_LADDER = [
    BombRules(8, 0, 2, "Round 1"),
    BombRules(6, 0, 2, "Round 2"),
    BombRules(4, 0, 2, "Round 3"),
    BombRules(2, 0, 2, "Round 4"),
    BombRules(2, 0, 1, "Round 5"),
]
# Король-суперзлодей с контролем разума. Прогоны (24 партии): 100% → 96% → 83% → 17% → 4%.
VILLAIN_LADDER = [
    VillainRules(3, 2, "Round 1"),
    VillainRules(2, 2, "Round 2"),
    VillainRules(2, 4, "Round 3"),
    VillainRules(1, 2, "Round 4"),
    VillainRules(1, 3, "Round 5"),
]
LADDERS = {"alien": LADDER, "bomb": BOMB_LADDER, "villain": VILLAIN_LADDER}
CONCEPTS = {"alien": "Every time the Alien wins, it gets NERFED",
            "bomb": "Every time the Bomb Pawns win, they get NERFED",
            "villain": "Every time my Supervillain King wins, he gets NERFED"}
VALUE = {"pawn": 1, "knight": 3, "bishop": 3, "rook": 5, "queen": 9, "king": 0}


def nerf_text(prev, cur) -> str:
    if isinstance(cur, BombRules):
        size = lambda r: f"{2 * r + 1}x{2 * r + 1}"  # noqa: E731
        if prev is None:
            return f"{cur.bombs} bombs · blast {size(cur.radius)}"
        parts = []
        if cur.bombs != prev.bombs:
            parts.append(f"Bombs {prev.bombs} → {cur.bombs}")
        if cur.radius != prev.radius:
            parts.append(f"Blast {size(prev.radius)} → {size(cur.radius)}")
        return " · ".join(parts)
    word = "Control range" if isinstance(cur, VillainRules) else "Beam range"
    rng = lambda r: r.control_range if isinstance(r, VillainRules) else r.beam_range  # noqa: E731
    if prev is None:
        return f"{word} {rng(cur)} · recharge {cur.charge_every} moves"
    parts = []
    if rng(cur) != rng(prev):
        parts.append(f"{word} {rng(prev)} → {rng(cur)}")
    if cur.charge_every != prev.charge_every:
        parts.append(f"Recharge {prev.charge_every} → {cur.charge_every} moves")
    return " · ".join(parts)


def spectacle(g: dict[str, Any], want: str, target_len: int, over: float = 0.7) -> float:
    """Чем зрелищнее партия, тем выше. want — нужный исход (alien_win | stockfish_win)."""
    if g["result"] != want:
        return float("-inf")
    plies = g["plies"]
    if "blasts" in plies[0]:
        return _bomb_spectacle(g, want, target_len)
    beams = [p for p in plies if p["kind"] in ("beam", "control")]
    s = 2.0 * min(len(beams), 6) + 0.5 * sum(VALUE.get(p["captured"] or "", 0) for p in beams)
    s += 0.3 * sum(VALUE.get(p["captured"] or "", 0) for p in plies if p["side"] == "white" and p["kind"] == "move")
    s -= over * max(0, g["white_moves"] - target_len) + 0.3 * max(0, target_len - g["white_moves"])
    checks_on_white = sum(1 for p in plies if p["side"] == "black" and p["note"] == "check")
    s += 0.4 * min(checks_on_white, 5)  # «пришелец под давлением» — драма
    if g["reason"] in ("king_beamed", "king_controlled"):
        s += 6  # финальное похищение короля — лучший финал
    if want == "stockfish_win":
        s += 0.2 * min(g["white_moves"], 40)  # долгое сопротивление интереснее быстрого слива
    return s


def _bomb_spectacle(g: dict[str, Any], want: str, target_len: int) -> float:
    plies = g["plies"]
    blasts = [p for p in plies if p["blasts"]]
    killed = [d for p in blasts for d in p["destroyed"] if d["color"] == "black"]
    s = 2.5 * min(len(blasts), 5) + 0.4 * sum(VALUE.get(d["piece"], 0) for d in killed)
    s += 1.5 * max((len([d for d in p["destroyed"] if d["color"] == "black"]) for p in blasts), default=0)
    s -= 0.7 * max(0, g["white_moves"] - target_len) + 0.3 * max(0, target_len - g["white_moves"])
    if g["reason"] == "king_exploded":
        s += 6
    if want == "stockfish_win":
        s += 0.2 * min(g["white_moves"], 40)
    return s


def build(out: Path, n_games: int = 24, workers: int = 4, variant: str = "alien") -> dict[str, Any]:
    ladder = LADDERS[variant]
    rounds = []
    prev = None
    for i, rules in enumerate(ladder):
        final = i == len(ladder) - 1
        games = run_series(rules, n_games, workers=workers, seed0=1000 * (i + 1))
        print(f"[{rules.label} {nerf_text(None, rules)}] {summarize(games)}", flush=True)
        want = "stockfish_win" if final else "alien_win"
        if variant == "villain":  # партии у злодея длинные — жёстче режем длину
            target, over = (10 if i == 0 else 16), 1.5
        else:
            target, over = (6 if i == 0 else 20), 0.7
        ranked = sorted(games, key=lambda g: spectacle(g, want, target, over), reverse=True)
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
    ep = {"variant": variant, "concept": CONCEPTS[variant], "rounds": rounds}
    out.mkdir(parents=True, exist_ok=True)
    (out / "episode.json").write_text(json.dumps(ep, ensure_ascii=False), "utf-8")
    return ep
