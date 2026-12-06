"""Пакетный прогон партий варианта в несколько процессов (у каждого свой Stockfish)."""
from __future__ import annotations

import json
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

from chess_slop.engine import open_engine
from chess_slop.variant import AlienRules, play_game


def _worker(args: tuple[dict, list[int], dict]) -> list[dict[str, Any]]:
    rules_d, seeds, kw = args
    if rules_d.get("variant") == "bomb":
        from chess_slop.bomb import BombRules, play_game as play
        rules = BombRules(**rules_d)
    elif rules_d.get("variant") == "villain":
        from chess_slop.villain import VillainRules, play_game as play
        rules = VillainRules(**rules_d)
    else:
        rules, play = AlienRules(**rules_d), play_game
    eng = open_engine(threads=1)
    try:
        return [play(eng, rules, s, **kw).to_dict() for s in seeds]
    finally:
        eng.quit()


def run_series(rules: AlienRules, n_games: int, workers: int = 4, seed0: int = 1, **kw) -> list[dict[str, Any]]:
    seeds = list(range(seed0, seed0 + n_games))
    chunks = [seeds[i::workers] for i in range(workers)]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        parts = list(ex.map(_worker, [(rules.to_dict(), c, kw) for c in chunks if c]))
    games = [g for p in parts for g in p]
    return sorted(games, key=lambda g: g["seed"])


def summarize(games: list[dict[str, Any]]) -> str:
    wins = sum(g["result"] == "alien_win" for g in games)
    losses = sum(g["result"] == "stockfish_win" for g in games)
    draws = len(games) - wins - losses
    reasons = {}
    for g in games:
        reasons[f"{g['result']}/{g['reason']}"] = reasons.get(f"{g['result']}/{g['reason']}", 0) + 1
    avg = sum(g["white_moves"] for g in games) / max(1, len(games))
    return f"alien {wins} - stockfish {losses} - draws {draws}; avg {avg:.0f} moves; {reasons}"


def save(games: list[dict[str, Any]], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(games, ensure_ascii=False), "utf-8")


if __name__ == "__main__":
    import sys
    import time

    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("data/chess/tune")
    configs = [AlienRules(3, 2, "R3 every 2"), AlienRules(2, 2, "R2 every 2"), AlienRules(2, 3, "R2 every 3"),
               AlienRules(1, 2, "R1 every 2"), AlienRules(1, 3, "R1 every 3")]
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 20
    for r in configs:
        t = time.time()
        games = run_series(r, n, workers=4)
        save(games, out / f"{r.label.replace(' ', '_')}.json")
        print(f"[{r.label}] {summarize(games)}  ({time.time() - t:.0f}s)", flush=True)
