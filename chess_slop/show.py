"""Печать партий из JSON: python -m chess_slop.show data/chess/tune/R2_every_3.json [N]"""
import json
import sys


def fmt_eval(ev: int) -> str:
    if abs(ev) >= 90_000:
        return "M+" if ev > 0 else "M-"
    return f"{ev:+d}"


def show(path: str, n: int = 2) -> None:
    games = json.load(open(path, encoding="utf-8"))
    for g in games[:n]:
        print(f"== {g['rules']['label']} seed {g['seed']}: {g['result']} by {g['reason']}, "
              f"{g['white_moves']} white moves, {g['beams']} beams")
        out = []
        for p in g["plies"]:
            cap = f" x{p['captured']}" if p["captured"] else ""
            note = f" [{p['note']}]" if p["note"] else ""
            out.append(f"{'W' if p['side'] == 'white' else 'B'}:{p['san']}{cap}{note}({fmt_eval(p['eval_white'])},c{p['charge']})")
        print(" ".join(out))


if __name__ == "__main__":
    show(sys.argv[1], int(sys.argv[2]) if len(sys.argv) > 2 else 2)
