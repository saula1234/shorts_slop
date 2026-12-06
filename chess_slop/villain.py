"""Вариант «MY KING IS A SUPERVILLAIN»: контроль разума.

У белых только король-суперзлодей (для Stockfish — обычный король, правил он не знает).
Способность: когда заряжена, вместо хода злодей берёт под контроль чёрную фигуру в радиусе
`control_range` клеток (по Чебышёву, сквозь фигуры) — она становится белой и дальше играет за нас
(«миньон»). Контроль над чёрным королём — мгновенная победа («король преклонил колено»).
Заряд: после контроля нужно сделать `charge_every` обычных ходов.
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from typing import Any

import chess
import chess.engine

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/8/4K3 w kq - 0 1"
MATE = 100_000
NAMES = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
         chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}
VALUE = {chess.PAWN: 100, chess.KNIGHT: 300, chess.BISHOP: 320, chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0}


@dataclass
class VillainRules:
    control_range: int = 3
    charge_every: int = 2
    label: str = ""
    variant: str = "villain"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class VPly:
    side: str                 # white | black
    kind: str                 # move | control
    uci: str                  # для контроля: клетка злодея + цель, напр. "e3d5"
    san: str
    captured: str | None      # что взято; для контроля — кого подчинили
    fen_after: str
    eval_white: int
    charge: int
    minions: list[str]        # клетки подконтрольных фигур после полухода
    note: str = ""            # check | checkmate | king_controlled | stalemate


@dataclass
class VGame:
    rules: VillainRules
    seed: int
    start_fen: str
    plies: list[VPly] = field(default_factory=list)
    result: str = ""          # alien_win (= злодей) | stockfish_win | draw — те же ключи, что у пришельца
    reason: str = ""          # checkmate | king_controlled | move_limit | stalemate

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["white_moves"] = sum(1 for p in self.plies if p.side == "white")
        d["beams"] = sum(1 for p in self.plies if p.kind == "control")
        return d


def _score(s: chess.engine.PovScore | None) -> int:
    return 0 if s is None else s.white().score(mate_score=MATE)


def control_targets(board: chess.Board, villain: int, rng: int) -> list[int]:
    return [sq for sq in chess.SQUARES
            if (p := board.piece_at(sq)) and p.color == chess.BLACK
            and chess.square_distance(villain, sq) <= rng]


def apply_control(board: chess.Board, target: int) -> chess.Board | None:
    """Перекрасить фигуру в белую и передать ход чёрным. None — если наш король остаётся под шахом."""
    b = board.copy(stack=False)
    p = b.piece_at(target)
    b.set_piece_at(target, chess.Piece(p.piece_type, chess.WHITE))
    b.castling_rights = b.clean_castling_rights()
    b.ep_square = None
    wk = b.king(chess.WHITE)
    if wk is not None and b.is_attacked_by(chess.BLACK, wk):
        return None
    b.turn = chess.BLACK
    return b


def _move_minions(minions: set[int], mv: chess.Move, mover_white: bool) -> set[int]:
    m = set(minions)
    if mover_white:
        if mv.from_square in m:
            m.discard(mv.from_square)
            m.add(mv.to_square)
    else:
        m.discard(mv.to_square)  # чёрные съели миньона
    return m


def _villain_bonus(nb: chess.Board, rules: VillainRules, charge_after: int) -> int:
    """Чего не знает Stockfish: заряженный контроль «стоит» фигур в радиусе, а близость к чёрному королю —
    шанс мгновенной победы."""
    wk = nb.king(chess.WHITE)
    if wk is None:
        return -3000
    bonus = 0
    soon = rules.charge_every - charge_after <= 1
    bk = nb.king(chess.BLACK)
    if soon:
        vals = [VALUE[nb.piece_at(s).piece_type] for s in control_targets(nb, wk, rules.control_range)
                if nb.piece_at(s).piece_type != chess.KING]
        bonus += max(vals, default=0) // 3
        if bk is not None:
            bonus += 50 * max(0, 7 - chess.square_distance(wk, bk))
    return bonus


def play_game(engine: chess.engine.SimpleEngine, rules: VillainRules, seed: int, eval_depth: int = 7,
              black_depth: int = 11, max_white_moves: int = 70, random_opening: int = 3) -> VGame:
    rnd = random.Random(seed)
    board = chess.Board(START_FEN)
    game = VGame(rules, seed, START_FEN)
    charge = rules.charge_every
    minions: set[int] = set()
    wm = 0
    names = lambda s: sorted(chess.square_name(x) for x in s)  # noqa: E731

    def finish(result: str, reason: str) -> VGame:
        game.result, game.reason = result, reason
        return game

    while True:
        # ---------------- белые ----------------
        villain = board.king(chess.WHITE)
        cands = []  # (kind, mv|target, board_after, captured, san, minions_after)
        if charge >= rules.charge_every:
            for t in control_targets(board, villain, rules.control_range):
                victim = board.piece_at(t)
                if victim.piece_type == chess.KING:
                    b = board.copy(stack=False)
                    b.set_piece_at(t, chess.Piece(chess.KING, chess.WHITE))  # для картинки: король «наш»
                    b.turn = chess.BLACK
                    game.plies.append(VPly("white", "control", chess.square_name(villain) + chess.square_name(t),
                                           f"Control {chess.square_name(t)}", "king", b.fen(), MATE, 0,
                                           names(minions | {t}), "king_controlled"))
                    return finish("alien_win", "king_controlled")
                nb = apply_control(board, t)
                if nb is not None:
                    cands.append(("control", t, nb, NAMES[victim.piece_type], f"Control {chess.square_name(t)}",
                                  minions | {t}))
        for mv in board.legal_moves:
            nb = board.copy(stack=False)
            cap = nb.piece_at(mv.to_square)
            san = board.san(mv)
            nb.push(mv)
            cands.append(("move", mv, nb, NAMES[cap.piece_type] if cap else None, san,
                          _move_minions(minions, mv, True)))
        if not cands:
            in_check = board.is_check()
            if game.plies:
                game.plies[-1].note = "checkmate" if in_check else "stalemate"
            return finish("stockfish_win" if in_check else "draw", "checkmate" if in_check else "stalemate")

        scored = []
        for c in cands:
            kind, _, nb = c[:3]
            if nb.is_checkmate():
                s = sel = MATE
            elif nb.is_stalemate():
                s = sel = -50
            else:
                s = _score(engine.analyse(nb, chess.engine.Limit(depth=eval_depth))["score"])
                charge_after = 0 if kind == "control" else min(charge + 1, rules.charge_every)
                sel = s + _villain_bonus(nb, rules, charge_after)
            scored.append((sel, s, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        best = scored[0][0]
        pool = [x for x in scored if x[0] >= best - 40] if wm < random_opening and best < MATE // 2 else scored[:1]
        _, s, (kind, mv, nb, cap, san, nmin) = rnd.choice(pool)

        if kind == "control":
            uci = chess.square_name(villain) + chess.square_name(mv)
            charge = 0
        else:
            uci = mv.uci()
            charge = min(charge + 1, rules.charge_every)
        board, minions = nb, nmin
        wm += 1
        note = "checkmate" if board.is_checkmate() else ("check" if board.is_check() else "")
        game.plies.append(VPly("white", kind, uci, san, cap, board.fen(), s, charge, names(minions), note))
        if board.is_checkmate():
            return finish("alien_win", "checkmate")
        if board.is_stalemate():
            return finish("draw", "stalemate")
        if wm >= max_white_moves:
            return finish("draw", "move_limit")

        # ---------------- чёрные (Stockfish) ----------------
        if wm <= 2:
            infos = engine.analyse(board, chess.engine.Limit(depth=black_depth), multipv=3)
            pick = rnd.choice([i for i in infos if "pv" in i])
            bmv, bscore = pick["pv"][0], pick.get("score")
        else:
            res = engine.play(board, chess.engine.Limit(depth=black_depth), info=chess.engine.INFO_SCORE)
            bmv, bscore = res.move, res.info.get("score")
        cap_sq = bmv.to_square
        if board.is_en_passant(bmv):
            cap_sq = chess.square(chess.square_file(bmv.to_square), chess.square_rank(bmv.from_square))
        cap = board.piece_at(cap_sq)
        bsan = board.san(bmv)
        board.push(bmv)
        minions.discard(cap_sq)
        # «мат» с заряженным контролем ещё не мат: злодей может подчинить атакующую фигуру
        mate = board.is_checkmate() and charge < rules.charge_every
        note = "checkmate" if mate else ("check" if board.is_check() else "")
        game.plies.append(VPly("black", "move", bmv.uci(), bsan, NAMES[cap.piece_type] if cap else None,
                               board.fen(), _score(bscore), charge, names(minions), note))
        # мат/пат белым — на следующей итерации (контроль атакующей фигуры может спасти)
