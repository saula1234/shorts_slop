"""Вариант «BOMB PAWNS vs STOCKFISH».

У белых король и 8 пешек, у чёрных полная армия. Часть пешек — бомбы (на доске красные).
Stockfish видит обычные пешки и правил не знает.
- Чёрные берут бомбу → взрыв: исчезают все фигуры в квадрате (2·radius+1)², включая взявшую фигуру
  и королей. Пешки взрыв не трогает (правило атомных шахмат) — цепных реакций нет.
- Ручной подрыв (если detonate_every > 0): вместо хода белые взрывают свою бомбу; потом перезарядка.
- Взорван чёрный король — победа белых; свой король в зоне взрыва — поражение.

Ходы белых выбирает наш код (перебор + оценка Stockfish + поправка на то, чего он не знает),
за чёрных играет Stockfish.
"""
from __future__ import annotations

import random
from dataclasses import asdict, dataclass, field
from typing import Any

import chess
import chess.engine

START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/4K3 w kq - 0 1"
MATE = 100_000
BOMB_ORDER = [3, 4, 2, 5, 1, 6, 0, 7]  # какие вертикали бомбы: от центра к краям
NAMES = {chess.PAWN: "pawn", chess.KNIGHT: "knight", chess.BISHOP: "bishop",
         chess.ROOK: "rook", chess.QUEEN: "queen", chess.KING: "king"}
VALUE = {chess.PAWN: 100, chess.KNIGHT: 300, chess.BISHOP: 320, chess.ROOK: 500, chess.QUEEN: 900, chess.KING: 0}


@dataclass
class BombRules:
    bombs: int = 8
    detonate_every: int = 0   # 0 — ручного подрыва нет
    radius: int = 1
    label: str = ""
    variant: str = "bomb"

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class BPly:
    side: str
    kind: str                 # move | detonate
    uci: str                  # для подрыва: клетка бомбы дважды, напр. "e4e4"
    san: str
    captured: str | None      # кого взяли обычным взятием
    fen_mid: str              # позиция после хода, до взрыва (для анимации)
    fen_after: str
    eval_white: int
    charge: int               # накоплено к ручному подрыву
    bombs: list[str]          # где бомбы после полухода
    blasts: list[str] = field(default_factory=list)     # центры взрывов по порядку (цепочка)
    destroyed: list[dict] = field(default_factory=list)  # {"sq","piece","color"}
    note: str = ""            # check | checkmate | explosion | king_exploded | self_destruct | king_exposed


@dataclass
class BGame:
    rules: BombRules
    seed: int
    start_fen: str
    start_bombs: list[str]
    plies: list[BPly] = field(default_factory=list)
    result: str = ""          # alien_win (= белые) | stockfish_win | draw — те же ключи, что у пришельца
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["white_moves"] = sum(1 for p in self.plies if p.side == "white")
        d["beams"] = sum(1 for p in self.plies if p.blasts)  # «зрелищные события» — взрывы
        return d


def start_bombs(rules: BombRules) -> set[int]:
    return {chess.square(f, 1) for f in BOMB_ORDER[:rules.bombs]}


def explode(board: chess.Board, bombs: set[int], center: int, radius: int):
    """Взрыв (как в атомных шахматах): гибнет всё в зоне, кроме пешек; центр (бомба или взявшая её фигура)
    гибнет всегда. Пешки взрыв не трогает — поэтому цепных реакций нет.
    Возвращает (доска, бомбы, центры, уничтоженные)."""
    b = board.copy(stack=False)
    bombs = set(bombs)
    bombs.discard(center)
    destroyed = []
    for sq in chess.SQUARES:
        if chess.square_distance(sq, center) > radius:
            continue
        p = b.piece_at(sq)
        if p is None or (p.piece_type == chess.PAWN and sq != center):
            continue
        destroyed.append({"sq": chess.square_name(sq), "piece": NAMES[p.piece_type],
                          "color": "white" if p.color else "black"})
        b.remove_piece_at(sq)
    b.castling_rights = b.clean_castling_rights()
    b.ep_square = None
    return b, bombs, [center], destroyed


def _score(s: chess.engine.PovScore | None) -> int:
    return 0 if s is None else s.white().score(mate_score=MATE)


def _kings(b: chess.Board) -> tuple[bool, bool]:
    return b.king(chess.WHITE) is not None, b.king(chess.BLACK) is not None


def _bomb_bonus(b: chess.Board, bombs: set[int], radius: int) -> int:
    """Чего не знает Stockfish: бомба под боем — ловушка для чёрных; бомба рядом со своим королём — риск."""
    bonus = 0
    wk = b.king(chess.WHITE)
    for sq in bombs:
        near = [s for s in chess.SQUARES if chess.square_distance(s, sq) <= radius and b.piece_at(s)]
        black_val = sum(VALUE[b.piece_at(s).piece_type] for s in near if b.piece_at(s).color == chess.BLACK)
        black_king_near = any(b.piece_at(s).piece_type == chess.KING and b.piece_at(s).color == chess.BLACK
                              for s in near)
        attacked = b.is_attacked_by(chess.BLACK, sq)
        bonus += black_val // 12  # бомба среди чёрных фигур — потенциальный взрыв
        if attacked:
            bonus += black_val // 5 + (400 if black_king_near else 0)
        if wk is not None and chess.square_distance(wk, sq) <= radius:
            bonus -= 2500 if attacked else 350
    return bonus


def _apply_black_blast(board: chess.Board, bombs: set[int], mv: chess.Move, was_bomb: bool, radius: int):
    if not was_bomb:
        return board, bombs, [], []
    return explode(board, bombs, mv.to_square, radius)


def play_game(engine: chess.engine.SimpleEngine, rules: BombRules, seed: int, eval_depth: int = 7,
              black_depth: int = 11, max_white_moves: int = 70, random_opening: int = 3) -> BGame:
    rnd = random.Random(seed)
    board = chess.Board(START_FEN)
    bombs = start_bombs(rules)
    game = BGame(rules, seed, START_FEN, sorted(chess.square_name(s) for s in bombs))
    charge = rules.detonate_every
    wm = 0
    names = lambda bs: sorted(chess.square_name(s) for s in bs)  # noqa: E731

    def finish(result: str, reason: str) -> BGame:
        game.result, game.reason = result, reason
        return game

    while True:
        # ---------------- белые ----------------
        cands = []  # (kind, mv|sq, board_mid, board_after, bombs_after, blasts, destroyed, captured, san)
        if rules.detonate_every and charge >= rules.detonate_every:
            for sq in bombs:
                nb, nbombs, blasts, destroyed = explode(board, bombs, sq, rules.radius)
                wk, bk = _kings(nb)
                if not wk:
                    continue
                if bk:
                    nb.turn = chess.BLACK
                    if nb.is_attacked_by(chess.BLACK, nb.king(chess.WHITE)):
                        continue  # подрыв открыл линию на нашего короля
                cands.append(("detonate", sq, board, nb, nbombs, blasts, destroyed, None,
                              f"Boom {chess.square_name(sq)}"))
        for mv in board.legal_moves:
            nb = board.copy(stack=False)
            cap = nb.piece_at(mv.to_square)
            san = board.san(mv)
            nb.push(mv)
            nbombs = set(bombs)
            if mv.from_square in nbombs:
                nbombs.discard(mv.from_square)
                if mv.promotion is None:
                    nbombs.add(mv.to_square)
            cands.append(("move", mv, nb, nb, nbombs, [], [], NAMES[cap.piece_type] if cap else None, san))
        if not cands:
            if board.is_check():
                if game.plies:
                    game.plies[-1].note = "checkmate"
                return finish("stockfish_win", "checkmate")
            return finish("draw", "stalemate")

        scored = []
        for c in cands:
            kind, mv, mid, nb, nbombs = c[:5]
            wk, bk = _kings(nb)
            if not bk:
                s = sel = MATE
            elif nb.is_checkmate():
                s = sel = MATE
            elif nb.is_stalemate():
                s = sel = -50
            else:
                s = _score(engine.analyse(nb, chess.engine.Limit(depth=eval_depth))["score"])
                sel = s + _bomb_bonus(nb, nbombs, rules.radius)
            scored.append((sel, s, c))
        scored.sort(key=lambda x: x[0], reverse=True)
        best = scored[0][0]
        pool = [x for x in scored if x[0] >= best - 40] if wm < random_opening and best < MATE // 2 else scored[:1]
        _, s, (kind, mv, mid, nb, nbombs, blasts, destroyed, cap, san) = rnd.choice(pool)

        if kind == "detonate":
            uci = chess.square_name(mv) * 2
            charge = 0
        else:
            uci = mv.uci()
            charge = min(charge + 1, rules.detonate_every) if rules.detonate_every else 0
        board, bombs = nb, nbombs
        wm += 1
        wk, bk = _kings(board)
        note = "king_exploded" if not bk else ("explosion" if blasts else "")
        if bk and board.is_checkmate():
            note = "checkmate"
        elif bk and board.is_check() and not note:
            note = "check"
        game.plies.append(BPly("white", kind, uci, san, cap, mid.fen(), board.fen(), s, charge, names(bombs),
                               [chess.square_name(x) for x in blasts], destroyed, note))
        if not bk:
            return finish("alien_win", "king_exploded")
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
        was_bomb = cap_sq in bombs
        bsan = board.san(bmv)
        board.push(bmv)
        mid = board.copy(stack=False)
        bombs.discard(cap_sq)
        board, bombs, blasts, destroyed = _apply_black_blast(board, bombs, bmv, was_bomb, rules.radius)
        wk, bk = _kings(board)
        ev = _score(bscore)
        if blasts and wk and bk:
            ev = _score(engine.analyse(board, chess.engine.Limit(depth=9))["score"])
        note = ""
        if blasts:
            note = "explosion"
        if not bk and not wk:
            note = "king_exploded"
        elif not bk:
            note = "king_exploded"
        elif not wk:
            note = "self_destruct"
        elif board.is_checkmate():
            note = "checkmate"
        elif board.is_check() and not note:
            note = "check"
        game.plies.append(BPly("black", "move", bmv.uci(), bsan, NAMES[cap.piece_type] if cap else None,
                               mid.fen(), board.fen(), ev, charge, names(bombs),
                               [chess.square_name(x) for x in blasts], destroyed, note))
        if not bk and not wk:
            return finish("draw", "both_kings")
        if not bk:
            return finish("alien_win", "king_exploded")
        if not wk:
            return finish("stockfish_win", "self_destruct")
        if board.is_attacked_by(chess.WHITE, board.king(chess.BLACK)):
            # взрыв убрал заслон и чёрный король под ударом при ходе белых — белые его «берут»
            game.plies[-1].note = "king_exposed"
            return finish("alien_win", "king_exposed")
