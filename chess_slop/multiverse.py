"""Simulate ENDGAME's parallel worlds and the Stockfish resistance."""

from __future__ import annotations

import json
import random
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import chess
import chess.engine

from chess_slop.engine import open_engine

WORLDS = ("Cinder", "Frost", "Neon", "Mirror")
RECHARGE = 2
SHIELDS = 2
START = "rnbqkbnr/pppppppp/8/8/8/8/8/4K3 w kq - 0 1"
VALUE = (0, 100, 320, 340, 500, 930, 0)
LONG_TITLE = "I Doomed the Chess Multiverse… Until Stockfish Fought Back"


def _rift(board: chess.Board, origin: int, target: int) -> chess.Board | None:
    victim = board.piece_at(target)
    if victim and (victim.color == chess.WHITE or victim.piece_type == chess.KING
                   and board.attackers(chess.BLACK, target)):
        return None
    after = board.copy(stack=False)
    after.remove_piece_at(origin)
    after.set_piece_at(target, chess.Piece(chess.KING, chess.WHITE))
    if after.is_attacked_by(chess.BLACK, target):
        return None
    after.castling_rights = after.clean_castling_rights()
    after.ep_square = None
    after.halfmove_clock = 0 if victim else after.halfmove_clock + 1
    after.turn = chess.BLACK
    return after


def _landing_score(board: chess.Board, charge: int, shields: int) -> float:
    king = board.king(chess.WHITE)
    rival = board.king(chess.BLACK)
    board.turn = chess.WHITE
    mobility = board.legal_moves.count()
    board.turn = chess.BLACK
    if not board.legal_moves.count():
        return -2000
    material = sum(VALUE[p.piece_type] for p in board.piece_map().values() if not p.color)
    score = -material + 19 * mobility
    score += 12 * (7 - chess.square_distance(king, rival))
    # Prefer keeping an escape route if the Rift is cooling down.
    if charge < RECHARGE and mobility <= 2:
        score -= (3 - mobility) * (65 if shields else 125)
    if charge == RECHARGE:
        score += 55
    return score


def _white_move(board: chess.Board, charge: int, shields: int, rng: random.Random):
    origin = board.king(chess.WHITE)
    choices = []
    for move in board.legal_moves:
        san = board.san(move)
        after = board.copy(stack=False)
        after.push(move)
        choices.append(("move", move, san, after, min(RECHARGE, charge + 1)))
    if charge == RECHARGE:
        for target in chess.SquareSet(~board.occupied_co[chess.WHITE] & chess.BB_ALL):
            after = _rift(board, origin, target)
            if after is None:
                continue
            move = chess.Move(origin, target)
            if after.king(chess.BLACK) is None:
                return "rift", move, f"Rift {chess.square_name(target)}", after, 0
            choices.append(("rift", move, f"Rift {chess.square_name(target)}", after, 0))
    if not choices:
        return None
    return max(choices, key=lambda c: _landing_score(c[3], c[4], shields)
               - 75 * (c[0] == "rift" and not board.piece_at(c[1].to_square))
               + rng.uniform(-35, 35))


def _reinforce(board: chess.Board, reserve: list[int]) -> dict | None:
    if len(board.piece_map()) >= 17 or board.is_check():
        return None
    for i, ptype in enumerate(reserve):
        counts = Counter(p.piece_type for p in board.piece_map().values() if not p.color)
        counts[ptype] += 1
        promotions = sum(max(0, counts[t] - limit) for t, limit in
                         ((chess.KNIGHT, 2), (chess.BISHOP, 2), (chess.ROOK, 2), (chess.QUEEN, 1)))
        if counts[chess.PAWN] + promotions > 8:
            continue
        for rank in (6, 5, 4, 3, 2, 1, 7):
            if ptype == chess.PAWN and rank == 7:
                continue
            for file in (3, 4, 2, 5, 1, 6, 0, 7):
                square = chess.square(file, rank)
                if board.piece_at(square):
                    continue
                board.set_piece_at(square, chess.Piece(ptype, chess.BLACK))
                if board.is_valid() and not board.is_check():
                    reserve.pop(i)
                    return {"square": chess.square_name(square), "type": ptype}
                board.remove_piece_at(square)
    return None


def play(eng, seed: int, start_square: str = "e1", reinforcements: tuple[int, ...] = ()) -> dict:
    rng = random.Random(seed)
    board = chess.Board(START)
    board.remove_piece_at(chess.E1)
    board.set_piece_at(chess.parse_square(start_square), chess.Piece(chess.KING, chess.WHITE))
    reserve = list(reinforcements)
    game = {"seed": seed, "start_fen": board.fen(), "plies": [], "reinforcements": reserve.copy()}
    plies = game["plies"]
    charge, shields = RECHARGE, SHIELDS

    def record(side, kind, move, san, captured=None, attacker=None, arrival=None):
        plies.append({"side": side, "kind": kind, "uci": move.uci(), "san": san,
                      "captured": captured, "attacker": attacker, "arrival": arrival,
                      "fen_after": board.fen(), "charge": charge, "shields": shields,
                      "reserve": len(reserve), "check": bool(board.king(board.turn) is not None
                                                            and board.is_check())})

    result = "draw"
    reason = "move_limit"
    for turn in range(32):
        action = _white_move(board, charge, shields, rng)
        if action is None:
            reason = "checkmate" if board.is_check() else "stalemate"
            result = "stockfish_win" if board.is_check() else "draw"
            break
        kind, move, san, after, charge = action
        victim = board.piece_at(move.to_square)
        board = after
        record("white", kind, move, san, victim.piece_type if victim else None)
        if board.king(chess.BLACK) is None:
            result, reason = "endgame_win", "king_rifted"
            break
        if not board.legal_moves.count():
            result, reason = ("endgame_win", "checkmate") if board.is_check() else ("draw", "stalemate")
            break

        if turn < 3:
            lines = eng.analyse(board, chess.engine.Limit(depth=8), multipv=4)
            move = rng.choice([line["pv"][0] for line in lines if line.get("pv")])
        else:
            move = eng.play(board, chess.engine.Limit(depth=9)).move
        san = board.san(move)
        board.push(move)
        attackers = list(board.checkers())
        attacker = None
        if shields and len(attackers) == 1:
            square = attackers[0]
            threat = board.piece_at(square)
            if threat.piece_type != chess.KING:
                board.remove_piece_at(square)
                board.castling_rights = board.clean_castling_rights()
                board.ep_square = None
                board.halfmove_clock = 0
                shields -= 1
                attacker = {"square": chess.square_name(square), "type": threat.piece_type}
        arrival = _reinforce(board, reserve) if reserve else None
        record("black", "shield" if attacker else "move", move, san, attacker=attacker, arrival=arrival)
    final = chess.Board(board.fen())
    survivors = [p.piece_type for p in final.piece_map().values() if not p.color and p.piece_type != chess.KING]
    game.update(result=result, reason=reason, survivors=survivors)
    return game


def _sample(job: tuple[str, int, int, tuple[int, ...]]) -> list[dict]:
    square, start, count, reserve = job
    with open_engine() as engine:
        return [play(engine, seed, square, reserve) for seed in range(start, start + count)]


def _quality(game: dict, target: int) -> float:
    plies = game["plies"]
    checks = sum(p["check"] for p in plies if p["side"] == "black")
    shields = sum(bool(p["attacker"]) for p in plies)
    jumps = [p for p in plies if p["kind"] == "rift"]
    captures = sum(VALUE[p["captured"] or 0] for p in jumps)
    arrivals = sum(bool(p["arrival"]) for p in plies)
    return (3 * min(shields, 2) + min(checks, 4) + min(captures, 1800) / 300 + min(arrivals, 10)
            - 0.8 * abs(len(plies) - target))


def build(out: Path, games: int = 24) -> dict:
    jobs = [(square, 1000 * (i + 1), games, ())
            for i, square in enumerate(("e1", "c2", "f2", "h2"))]
    with ProcessPoolExecutor(max_workers=4) as executor:
        pools = list(executor.map(_sample, jobs))
        worlds = []
        preceding = 0
        for i, (name, pool) in enumerate(zip(WORLDS, pools)):
            wins = [g for g in pool if g["result"] == "endgame_win" and len(g["plies"]) > preceding]
            if not wins:
                raise RuntimeError(f"No suitable ENDGAME win in {name}. Increase --games.")
            target = max(preceding + 3, (11, 17, 23, 29)[i])
            pick = max(wins, key=lambda g: _quality(g, target))
            preceding = len(pick["plies"])
            worlds.append({"name": name, "game": pick, "samples": dict(Counter(g["result"] for g in pool))})
            print(name, worlds[-1]["samples"], "selected plies", preceding, flush=True)

        reinforcements = tuple(sorted((p for w in worlds for p in w["game"]["survivors"]),
                                      key=lambda p: VALUE[p], reverse=True))
        jobs = [("e1", 5000 + i * games, games, reinforcements) for i in range(4)]
        candidates = [g for pool in executor.map(_sample, jobs) for g in pool]
    losses = [g for g in candidates if g["result"] == "stockfish_win"]
    if not losses:
        raise RuntimeError("No Stockfish win in the Resistance. Increase --games.")
    final = max(losses, key=lambda g: _quality(g, 35))
    worlds.append({"name": "Resistance", "game": final, "samples": dict(Counter(g["result"] for g in candidates))})
    print("Resistance", worlds[-1]["samples"], "selected plies", len(final["plies"]), flush=True)
    episode = {"variant": "multiverse", "title": LONG_TITLE, "recharge": RECHARGE,
               "shields": SHIELDS, "worlds": worlds}
    out.mkdir(parents=True, exist_ok=True)
    (out / "episode.json").write_text(json.dumps(episode, indent=1), "utf-8")
    return episode
