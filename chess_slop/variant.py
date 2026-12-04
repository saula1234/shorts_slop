"""Вариант «1 ALIEN vs the ENTIRE BLACK ARMY».

У белых — король и инопланетянин (для Stockfish это обычный ферзь: правил он не знает).
Способность: «луч похищения» — когда заряжен, вместо хода стирает любую чёрную фигуру
в радиусе `beam_range` клеток (по Чебышёву, сквозь фигуры). Луч по королю — мгновенная победа.
Заряд: после выстрела нужно сделать `charge_every` обычных ходов.

Ходы белых выбирает наш код: перебор обычных ходов и выстрелов, каждая позиция
оценивается Stockfish (он же играет за чёрных). Первые ходы — с небольшой случайностью,
чтобы партии не повторялись.
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from typing import Any

import chess
import chess.engine

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/8/3QK3 w - - 0 1"
MATE = 100_000
PIECE_NAMES = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
               chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}


@dataclass
class AlienRules:
    beam_range: int = 3
    charge_every: int = 2
    label: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Ply:
    side: str                 # white | black
    kind: str                 # move | beam
    uci: str                  # для луча: клетка инопланетянина + цель, напр. "d4f6"
    san: str
    captured: str | None      # что взято/стёрто: pawn, knight, ...
    fen_after: str
    eval_white: int           # оценка после полухода, сантипешки с точки зрения белых (мат = ±100000)
    charge: int               # ходов накоплено к заряду луча после полухода
    alien_sq: int | None      # где инопланетянин после полухода (None — съеден)
    note: str = ""            # check | checkmate | king_beamed | alien_captured | stalemate


@dataclass
class Game:
    rules: AlienRules
    seed: int
    start_fen: str
    plies: list[Ply] = field(default_factory=list)
    result: str = ""          # alien_win | stockfish_win | draw
    reason: str = ""          # checkmate | king_beamed | move_limit | stalemate

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["white_moves"] = sum(1 for p in self.plies if p.side == "white")
        d["beams"] = sum(1 for p in self.plies if p.kind == "beam")
        return d


def _score(info_score: chess.engine.PovScore | None) -> int:
    if info_score is None:
        return 0
    return info_score.white().score(mate_score=MATE)


def alien_square(board: chess.Board) -> int | None:
    return next(iter(board.pieces(chess.QUEEN, chess.WHITE)), None)


def beam_targets(board: chess.Board, alien: int, rng: int) -> list[int]:
    return [sq for sq in chess.SQUARES
            if (p := board.piece_at(sq)) and p.color == chess.BLACK
            and chess.square_distance(alien, sq) <= rng]


def _alien_bonus(nb: chess.Board, rules: AlienRules, charge_after: int) -> int:
    """Поправка к оценке Stockfish за то, чего он не знает: инопланетянин — наше единственное оружие
    (не подставлять, даже «равным» разменом на ферзя), а заряженный луч бьёт короля издалека."""
    a = alien_square(nb)
    if a is None:
        return -3000
    bonus = 0
    if nb.is_attacked_by(chess.BLACK, a):
        bonus -= 1500
    bk = nb.king(chess.BLACK)
    if bk is not None and rules.charge_every - charge_after <= 1:
        bonus += 40 * max(0, 7 - chess.square_distance(a, bk))
    return bonus


def _apply_beam(board: chess.Board, target: int) -> chess.Board | None:
    """Стереть фигуру и передать ход чёрным. None — если наш король остаётся под шахом."""
    b = board.copy(stack=False)
    b.remove_piece_at(target)
    wk = b.king(chess.WHITE)
    if wk is not None and b.is_attacked_by(chess.BLACK, wk):
        return None
    b.turn = chess.BLACK
    b.ep_square = None
    return b


def play_game(engine: chess.engine.SimpleEngine, rules: AlienRules, seed: int,
              eval_depth: int = 7, black_depth: int = 11, max_white_moves: int = 70,
              random_opening: int = 3) -> Game:
    rnd = random.Random(seed)
    board = chess.Board(START_FEN)
    game = Game(rules=rules, seed=seed, start_fen=START_FEN)
    charge = rules.charge_every  # стартуем заряженными: первый выстрел — сразу зрелище
    white_moves = 0

    while True:
        # ---------------- ход белых (наш) ----------------
        alien = alien_square(board)
        candidates: list[tuple[int, str, Any, chess.Board, str | None, str]] = []
        if alien is not None and charge >= rules.charge_every:
            for t in beam_targets(board, alien, rules.beam_range):
                victim = board.piece_at(t)
                if victim.piece_type == chess.KING:
                    gone = board.copy(stack=False)
                    gone.remove_piece_at(t)
                    gone.turn = chess.BLACK
                    game.plies.append(Ply("white", "beam", chess.square_name(alien) + chess.square_name(t),
                                          f"Beam x{chess.square_name(t)}", "king", gone.fen(), MATE, 0, alien,
                                          "king_beamed"))
                    game.result, game.reason = "alien_win", "king_beamed"
                    return game
                nb = _apply_beam(board, t)
                if nb is not None:
                    candidates.append((0, "beam", t, nb, PIECE_NAMES[victim.piece_type],
                                       f"Beam x{chess.square_name(t)}"))
        for mv in board.legal_moves:
            nb = board.copy(stack=False)
            cap = nb.piece_at(mv.to_square)
            san = board.san(mv)
            nb.push(mv)
            candidates.append((0, "move", mv, nb, PIECE_NAMES[cap.piece_type] if cap else None, san))

        if not candidates:
            in_check = board.is_check()
            game.result = "stockfish_win" if in_check else "draw"
            game.reason = "checkmate" if in_check else "stalemate"
            if game.plies:
                game.plies[-1].note = game.reason
            return game

        scored = []
        for _, kind, mv, nb, cap, san in candidates:
            if nb.is_checkmate():
                s = sel = MATE
            elif nb.is_stalemate():
                s = sel = -50  # пат — ничья, хуже почти любого перевеса
            else:
                s = _score(engine.analyse(nb, chess.engine.Limit(depth=eval_depth))["score"])
                charge_after = 0 if kind == "beam" else min(charge + 1, rules.charge_every)
                sel = s + _alien_bonus(nb, rules, charge_after)
            scored.append((sel, s, kind, mv, nb, cap, san))
        scored.sort(key=lambda x: x[0], reverse=True)
        best = scored[0][0]
        pool = [c for c in scored if c[0] >= best - 40] if white_moves < random_opening and best < MATE // 2 else [scored[0]]
        _, s, kind, mv, nb, cap, san = rnd.choice(pool)

        if kind == "beam":
            uci = chess.square_name(alien) + chess.square_name(mv)
            charge = 0
        else:
            uci = mv.uci()
            charge = min(charge + 1, rules.charge_every)
        board = nb
        white_moves += 1
        note = "checkmate" if board.is_checkmate() else ("check" if board.is_check() else "")
        game.plies.append(Ply("white", kind, uci, san, cap, board.fen(), s, charge, alien_square(board), note))
        if board.is_checkmate():
            game.result, game.reason = "alien_win", "checkmate"
            return game
        if board.is_stalemate():
            game.result, game.reason = "draw", "stalemate"
            return game
        if white_moves >= max_white_moves:
            game.result, game.reason = "draw", "move_limit"
            return game

        # ---------------- ход чёрных (Stockfish) ----------------
        if white_moves <= 2:  # немного разнообразия в дебюте: один из 3 лучших ходов
            infos = engine.analyse(board, chess.engine.Limit(depth=black_depth), multipv=3)
            pick = rnd.choice([i for i in infos if "pv" in i])
            bmv, bscore = pick["pv"][0], pick.get("score")
        else:
            res = engine.play(board, chess.engine.Limit(depth=black_depth), info=chess.engine.INFO_SCORE)
            bmv, bscore = res.move, res.info.get("score")
        alien_before = alien_square(board)
        cap = board.piece_at(bmv.to_square)
        bsan = board.san(bmv)
        board.push(bmv)
        note = ""
        if alien_before is not None and bmv.to_square == alien_before:
            note = "alien_captured"
        if board.is_checkmate():
            note = "checkmate"
        elif board.is_check() and not note:
            note = "check"
        game.plies.append(Ply("black", "move", bmv.uci(), bsan, PIECE_NAMES[cap.piece_type] if cap else None,
                              board.fen(), _score(bscore), charge, alien_square(board), note))
        # мат/пат белым проверим на следующей итерации (там учитывается и спасение лучом)
