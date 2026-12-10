"""Timeline and video renderer for the ENDGAME multiverse episode."""

from __future__ import annotations

import bisect
import json
import math
import random
import re
import subprocess
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import chess
from PIL import Image, ImageDraw

from chess_slop.multiverse_script import write_script
from chess_slop.render import FPS, H, W, Line, caption_state, mix_audio, write_wav
from chess_slop.sprites import font, piece, villain
from chess_slop.voice import SR, ffmpeg_bin, tts

INK = (14, 14, 27)
TEXT = (244, 241, 252)
MUTED = (171, 168, 198)
PURPLE = (203, 146, 255)
TEAL = (111, 240, 218)
RED = (255, 119, 124)
PALETTES = [
    ((227, 181, 139), (128, 57, 48), (255, 154, 101)),
    ((175, 221, 239), (66, 116, 150), (142, 223, 255)),
    ((196, 163, 232), (86, 51, 135), (210, 149, 255)),
    ((218, 222, 209), (100, 113, 114), (221, 241, 215)),
    ((184, 227, 212), (65, 123, 108), TEAL),
]
GRID = [(72, 152), (519, 152), (72, 570), (519, 570)]
CAPTION_SIZES = ((42, 765), (51, 917))


def _caption_words(text: str, words: list[dict]) -> list[dict]:
    tokens = text.split()
    if len(tokens) == len(words) and all(
        re.sub(r"\W", "", token).casefold() == re.sub(r"\W", "", word["text"]).casefold()
        for token, word in zip(tokens, words)
    ):
        return [dict(word, text=token) for token, word in zip(tokens, words)]
    return words


def _caption_pages(words: list[dict]) -> list[list[list[int]]]:
    fonts = [(font("segoeui.ttf", size), width) for size, width in CAPTION_SIZES]
    rows: list[list[int]] = [[]]
    line_width = 0.0
    for i, word in enumerate(words):
        width = max(f.getlength(word["text"] + " ") / limit for f, limit in fonts)
        if rows[-1] and line_width + width > 1:
            rows.append([])
            line_width = 0.0
        rows[-1].append(i)
        line_width += width
    if len(rows) > 1 and len(rows[-1]) == 1 and len(rows[-2]) > 2:
        last_two = " ".join(words[i]["text"] for i in [rows[-2][-1], rows[-1][0]])
        if all(f.getlength(last_two) <= width for f, width in fonts):
            rows[-1].insert(0, rows[-2].pop())
    return [rows[i:i+2] for i in range(0, len(rows), 2)]



@dataclass
class Scene:
    start: float
    duration: float
    kind: str
    positions: tuple[int, ...]
    moves: dict[int, int]
    focus: int | None
    fallen: tuple[int, ...]
    impact: int | None
    received: int
    title: str
    sub: str
    name: str


def _text(draw, xy, text, size, color=TEXT, bold=False, anchor="lt"):
    draw.text(xy, text, font=font("bahnschrift.ttf" if bold else "segoeui.ttf", size),
              fill=color, anchor=anchor)


def _wrap(draw, xy, text, size, width, color=MUTED, bold=False):
    x, y = xy
    f = font("bahnschrift.ttf" if bold else "segoeui.ttf", size)
    line = []
    for word in text.split():
        trial = " ".join(line + [word])
        if line and draw.textlength(trial, font=f) > width:
            _text(draw, (x, y), " ".join(line), size, color, bold)
            y += int(size * 1.24)
            line = []
        line.append(word)
    if line:
        _text(draw, (x, y), " ".join(line), size, color, bold)


def _center(square: int, size: int) -> tuple[float, float]:
    step = size / 8
    return (chess.square_file(square) + .5) * step, (7.5 - chess.square_rank(square)) * step


def _disk(draw, x, y, radius, color, width=0):
    box = (x - radius, y - radius, x + radius, y + radius)
    if width:
        draw.ellipse(box, outline=color, width=width)
    else:
        draw.ellipse(box, fill=color)


def _orb(draw, x, y, rad, t, color=PURPLE):
    glow = max(0.10, min(1.0, math.sin(math.pi * min(t, .98)) * 1.1))
    for k in range(4, 0, -1):
        radius = rad * (0.32 + k * .20) * (0.55 + glow * .45)
        rgb = tuple(int(c * (.38 + .13 * (5-k))) for c in color)
        _disk(draw, x, y, radius, rgb, max(1, round(rad / 18)))
    _disk(draw, x, y, rad * .25 * glow, color)


def _sprite(im, p: chess.Piece, center, size):
    asset = villain(size) if p.color and p.piece_type == chess.KING else piece(p.color, p.piece_type, size)
    im.paste(asset, (round(center[0] - size / 2), round(center[1] - size / 2)), asset)


@lru_cache(maxsize=32)
def _squares(world: int, size: int) -> Image.Image:
    light, dark, _ = PALETTES[world]
    im = Image.new("RGB", (size, size))
    d = ImageDraw.Draw(im)
    s = size // 8
    for rank in range(8):
        for file in range(8):
            color = (light, dark)[(rank + file) % 2]
            d.rectangle((file*s, rank*s, (file+1)*s-1, (rank+1)*s-1), fill=color)
    for i, f in enumerate("abcdefgh"):
        _text(d, ((i+1)*s-4, size-4), f, max(11, s//6), (light, dark)[(i+8) % 2], anchor="rb")
        _text(d, (4, i*s+4), str(8-i), max(11, s//6), (dark, light)[i % 2])
    return im


@lru_cache(maxsize=300)
def _pieces(fen: str) -> dict:
    return chess.Board(fen).piece_map()


@lru_cache(maxsize=300)
def _static_board(world, size, fen, move=None, check=False, arrival=None):
    im = _squares(world, size).copy()
    d = ImageDraw.Draw(im)
    if move:
        mv = chess.Move.from_uci(move)
        for square in (mv.from_square, mv.to_square):
            x, y = _center(square, size)
            r = size // 16 - 2
            d.rectangle((x-r, y-r, x+r, y+r), outline=PALETTES[world][2], width=max(2, size//180))
    pcs = _pieces(fen)
    for square, p in pcs.items():
        xy = _center(square, size)
        if check and p.piece_type == chess.KING and p.color == chess.Board(fen).turn:
            _disk(d, *xy, size / 18, RED, max(2, size // 200))
        if arrival == square:
            _disk(d, *xy, size / 18, TEAL, max(2, size // 160))
        _sprite(im, p, xy, size // 8)
    return im


def _motion(world, size, before, p, progress):
    if progress >= 1:
        arrival = chess.parse_square(p["arrival"]["square"]) if p["arrival"] else None
        return _static_board(world, size, p["fen_after"], p["uci"], p["check"], arrival)
    mv = chess.Move.from_uci(p["uci"])
    a, b = _center(mv.from_square, size), _center(mv.to_square, size)
    kind = p["kind"]
    if kind == "rift":
        movement = float(progress > .46)
    else:
        movement = min(1, progress * (2 if p["attacker"] or p["arrival"] else 1.15))
        movement = movement * movement * (3 - 2 * movement)
    im = _squares(world, size).copy()
    d = ImageDraw.Draw(im)
    if kind == "rift":
        _orb(d, *a, size * .10, progress, PURPLE)
        _orb(d, *b, size * .13, progress, PURPLE)
    elif p["attacker"] and progress > .42:
        wk = next(s for s, pc in _pieces(before).items() if pc.color and pc.piece_type == chess.KING)
        _orb(d, *_center(wk, size), size * .16, (progress-.42)/.58, (250, 189, 111))
    for square, pc in _pieces(before).items():
        if square == mv.from_square or square == mv.to_square and movement > .75:
            continue
        if p["attacker"] and chess.square_name(square) == p["attacker"]["square"] and progress > .62:
            continue
        _sprite(im, pc, _center(square, size), size//8)
    mover = _pieces(before)[mv.from_square]
    pos = tuple(v + (w - v) * movement for v, w in zip(a, b))
    if not (p["attacker"] and p["attacker"]["square"] == chess.square_name(mv.to_square) and progress > .62):
        _sprite(im, mover, pos, size//8)
    if p["arrival"] and progress > .58:
        square = chess.parse_square(p["arrival"]["square"])
        landing = _center(square, size)
        _orb(d, *landing, size * .12, (progress-.58)/.42, TEAL)
        if progress > .75:
            _sprite(im, chess.Piece(p["arrival"]["type"], chess.BLACK), landing, size//8)
    return im


@lru_cache(maxsize=1)
def _background() -> Image.Image:
    im = Image.new("RGB", (W, H), INK)
    d = ImageDraw.Draw(im)
    for y in range(H):
        f = 1 - y / H
        d.line((0, y, W, y), fill=(14 + int(f*11), 14 + int(f*4), 27 + int(f*18)))
    rng = random.Random(217)
    for _ in range(260):
        x, y = rng.randrange(W), rng.randrange(H)
        r = rng.choice((1, 1, 1, 2))
        d.ellipse((x, y, x+r, y+r), fill=rng.choice(((68, 58, 103), (95, 78, 123), (77, 97, 122))))
    d.line((72, 108, 1848, 108), fill=(78, 64, 106), width=2)
    _text(d, (72, 48), "NERFED CHESS", 32, TEXT, True)
    _text(d, (1848, 52), "ENDGAME  /  THE MULTIVERSE", 28, PURPLE, True, "rt")
    return im


def _shatter(frame, board, x, y, size, elapsed, fen):
    d = ImageDraw.Draw(frame)
    q = min(1, elapsed / 1.65)
    center = (x+size/2, y+size/2)
    if q >= 1:
        d.rectangle((x, y, x+size, y+size), fill=(24, 23, 40), outline=(90, 75, 120), width=3)
        _orb(d, *center, size * .29, .64, TEAL)
        _disk(d, *center, size * .225, INK)
        _text(d, (center[0], center[1]-22), "WORLD LOST", size//14, TEXT, True, "mm")
        survivors = sum(not p.color and p.piece_type != chess.KING for p in _pieces(fen).values())
        _text(d, (center[0], center[1]+42), f"{survivors} SURVIVORS ESCAPED", size//29, TEAL, True, "mm")
    if q <= .65:
        tile = size // 8
        rng = random.Random(41)
        for r in range(8):
            for f in range(8):
                bx, by = f*tile, r*tile
                dx = int((bx+tile/2-size/2) * q * 1.1 + rng.randint(-40, 40)*q)
                dy = int((by+tile/2-size/2) * q * .68 + q*q*120)
                crop = board.crop((bx, by, bx+tile-1, by+tile-1))
                if q > .12:
                    crop = Image.blend(crop, Image.new("RGB", crop.size, INK), min(.96, q*1.25))
                frame.paste(crop, (x+bx+dx, y+by+dy))
    if .16 < q < 1:
        right_edge = 996 if frame.width == W else frame.width
        portal = (min(x + size + 32, right_edge - 78), y + size*.48)
        _orb(d, *portal, 66, (q-.16)/.84, TEAL)
        for i, (square, pc) in enumerate(_pieces(fen).items()):
            if pc.color or pc.piece_type == chess.KING:
                continue
            sx, sy = _center(square, size)
            z = max(0, min(1, (q-.17-i*.018) / .64))
            if 0 < z < 1:
                px = x+sx + (portal[0]-x-sx)*z
                py = y+sy + (portal[1]-y-sy)*z - math.sin(z*math.pi)*95
                _sprite(frame, pc, (px, py), max(20, int(size//10*(1-z*.55))))
    if q < .17:
        for i in range(9):
            angle = i * 2 * math.pi / 9
            reach = size * (.19 + q * 1.8)
            dx, dy = math.cos(angle), math.sin(angle)
            d.line([center, (center[0]+dx*reach*.43+dy*22, center[1]+dy*reach*.43-dx*22),
                    (center[0]+dx*reach, center[1]+dy*reach)], fill=(251, 229, 255), width=4)


class Renderer:
    def __init__(self, episode, script, out):
        self.episode, self.worlds, self.out = episode, episode["worlds"], out
        self.script = script
        self.scenes: list[Scene] = []
        self.lines: list[Line] = []
        self.caption_pages: list[list[list[list[int]]]] = []
        self.sounds: list[tuple[float, str]] = []
        self.time = 0.0
        self.chapters = []
        self._timeline()
        self.starts = [s.start for s in self.scenes]

    def _emit(self, kind, name, positions, title, sub, duration, *, moves=None,
              focus=None, fallen=(), impact=None, received=0):
        start = self.time
        moves = moves or {}
        self.time += duration
        if kind == "collapse":
            self.sounds += [(start + .06, "boom"), (start + .52, "whoosh")]
        elif moves:
            priorities = {"move": 1, "arrival": 2, "shield": 3, "rift": 4}
            kinds = [self.worlds[i]["game"]["plies"][j] for i, j in moves.items()]
            best = max(kinds, key=lambda p: priorities["arrival" if p["arrival"] and p["kind"] == "move" else p["kind"]])
            sound = {"rift": "beam", "shield": "control"}.get(best["kind"])
            sound = sound or ("whoosh" if best["arrival"] else "capture" if best["captured"] else "move")
            self.sounds.append((start + .08, sound))
        if kind in ("intro", "resistance"):
            self.sounds.append((start, "whoosh"))
        for text in self.script["lines"].get(name, []):
            audio, words = tts(text, self.out / "tts")
            if not words or not len(audio):
                raise RuntimeError(f"No narration audio for {name}")
            cue = start + (.85 if moves else .60) if not self.lines or self.lines[-1].start < start else self.time + .06
            words = _caption_words(text, words)
            pages = _caption_pages(words)
            line = Line(cue, audio, words, text, pages=[[i for row in page for i in row] for page in pages])
            self.caption_pages.append(pages)
            self.lines.append(line)
            self.time = max(self.time, line.start + line.dur + .28)
        self.scenes.append(Scene(start, self.time-start, kind, tuple(positions), moves, focus,
                                 tuple(fallen), impact, received, title, sub, name))

    def _timeline(self):
        worlds = self.worlds
        positions = [-1]*len(worlds)
        first = len(worlds[0]["game"]["plies"]) - 1
        cold = positions.copy()
        cold[0] = first - 1
        self.chapters.append((0, "A world falls"))
        self._emit("moves", "opening", cold, "KING IN THE RIFT", "Cinder · a lost universe", 1.12,
                   moves={0: first}, focus=0)
        cold[0] = first
        self._emit("collapse", "cold", cold, "CINDER SHATTERS", "Survivors escape through the portal", 4.3,
                   focus=0, impact=0, received=len(worlds[0]["game"]["survivors"]))
        self.chapters.append((self.time, "Four worlds"))
        self._emit("intro", "intro", positions, "FOUR WORLDS", "ENDGAME vs STOCKFISH", 7.5)
        fallen, received = [], 0
        for ply in range(max(len(w["game"]["plies"]) for w in worlds[:-1])):
            active = {i: ply for i, w in enumerate(worlds[:-1]) if ply < len(w["game"]["plies"])}
            finishing = next((i for i in active if ply == len(worlds[i]["game"]["plies"])-1), None)
            focus = finishing
            title, sub = "THE INVASION", "Four simultaneous games against Stockfish"
            if ply == 0:
                title, sub = "RIFT JUMP", "A safe square anywhere on the board"
            shield = next((i for i in active if worlds[i]["game"]["plies"][ply]["attacker"]), None)
            if shield is not None and finishing is None and (ply == 5 or f"parallel:{ply}" in self.script["lines"]):
                focus = shield
                title, sub = "IRON MASK", "The piece that gave check is destroyed"
            if finishing is not None:
                title, sub = "KING EXPOSED", f"{worlds[finishing]['name']} · Rift Jump ready"
            if f"parallel:{ply}" in self.script["lines"] and finishing is None and ply not in (0, 5):
                promoted = next((i for i in active if "=Q" in worlds[i]["game"]["plies"][ply]["san"]
                                 or worlds[i]["game"]["plies"][ply]["captured"] == chess.QUEEN), None)
                if promoted is not None:
                    action = worlds[promoted]["game"]["plies"][ply]
                    focus = promoted
                    title, sub = ("A NEW QUEEN", "Stockfish promotes a pawn") if "=Q" in action["san"] else (
                        "RIFT JUMP", "The new queen lasts one move")
            self._emit("moves", f"parallel:{ply}", positions, title, sub, .99 if ply % 2 else 1.10,
                       moves=active, focus=focus, fallen=fallen, received=received)
            for i in active:
                positions[i] = ply
            if finishing is not None:
                name = worlds[finishing]["name"]
                added = len(worlds[finishing]["game"]["survivors"])
                received += added
                self.chapters.append((self.time, f"{name} falls"))
                self._emit("collapse", f"collapse:{finishing}", positions, f"{name.upper()} FALLS",
                           f"+{added} to the Resistance", 3.6, focus=finishing, impact=finishing,
                           fallen=fallen, received=received)
                fallen.append(finishing)
        self.chapters.append((self.time, "The Resistance"))
        self._emit("resistance", "resistance", positions, "THE RESISTANCE", "One last Stockfish board",
                   7.2, focus=4, fallen=fallen, received=received)
        final = worlds[4]["game"]["plies"]
        for ply, p in enumerate(final):
            title, sub = "THE RESISTANCE", "Stockfish vs ENDGAME"
            if p["arrival"]:
                ptype = chess.piece_name(p["arrival"]["type"])
                title, sub = "REINFORCEMENT", f"{ptype.title()} enters on {p['arrival']['square']}"
            if p["kind"] == "rift":
                title, sub = "RIFT JUMP", f"ENDGAME lands on {p['uci'][2:]}"
            if p["attacker"]:
                title, sub = "IRON MASK", f"{chess.piece_name(p['attacker']['type']).title()} destroyed"
            if ply == len(final) - 1:
                title, sub = "CHECKMATE", "The Resistance holds"
            self._emit("moves", f"final:{ply}", positions, title, sub, 1.12 if p["side"] == "white" else 1.0,
                       moves={4: ply}, focus=4, fallen=fallen, received=received)
            positions[4] = ply
        self.chapters.append((self.time, "The last king standing"))
        self.sounds.append((self.time + .15, "win"))
        self._emit("outro", "outro", positions, "STOCKFISH WINS", "The last universe survives", 7.2,
                   focus=4, fallen=fallen, received=received)

    def _show_board(self, im, scene, i, xy, size, elapsed):
        x, y = xy
        world = self.worlds[i]
        game = world["game"]
        pos = scene.positions[i]
        before = game["plies"][pos]["fen_after"] if pos >= 0 else game["start_fen"]
        last = game["plies"][pos] if pos >= 0 else None
        d = ImageDraw.Draw(im)
        accent = PALETTES[i][2]
        if i in scene.fallen and i != scene.impact:
            d.rectangle((x, y, x+size, y+size), fill=(27, 24, 42), outline=(59, 52, 74), width=2)
            _text(d, (x+size/2, y+size/2), "WORLD LOST", max(24, size//13), MUTED, True, "mm")
        elif scene.impact == i:
            board = _static_board(i, size, before)
            _shatter(im, board, x, y, size, elapsed, before)
        else:
            d.rectangle((x-3, y-3, x+size+2, y+size+2), outline=accent, width=3)
            if i in scene.moves:
                p = game["plies"][scene.moves[i]]
                duration = .96 if p["kind"] in ("rift", "shield") or p["arrival"] else .47
                board = _motion(i, size, before, p, min(1, elapsed / duration))
            else:
                board = _static_board(i, size, before, last["uci"] if last else None, last["check"] if last else False)
            im.paste(board, (x, y))
        label = f"{world['name'].upper()}"
        if i in scene.moves:
            san = game["plies"][scene.moves[i]]["san"]
            label += f"  /  {san}"
        _text(d, (x, y+size+11), label, 22 if size < 500 else 27, accent, True)

    def _panel(self, im, scene, cap, elapsed):
        d = ImageDraw.Draw(im)
        x, right = 997, 1848
        d.rounded_rectangle((x, 151, right, 1000), radius=27, fill=(26, 24, 45), outline=(76, 63, 107), width=2)
        _text(d, (x+38, 189), ("PARALLEL WORLDS" if scene.focus is None else
                               self.worlds[scene.focus]["name"].upper()), 26, PURPLE, True)
        _wrap(d, (x+38, 244), scene.title, 76, 770, TEXT, True)
        _wrap(d, (x+40, 350), scene.sub, 35, 760)
        d.line((x+38, 413, right-38, 413), fill=(75, 66, 101), width=2)
        current = scene.focus if scene.focus is not None else next(iter(scene.moves), 0)
        pos = scene.positions[current]
        if current in scene.moves and elapsed >= .63:
            pos = scene.moves[current]
        game = self.worlds[current]["game"]
        state = game["plies"][pos] if pos >= 0 else None
        charge = state["charge"] if state else self.episode["recharge"]
        shields = state["shields"] if state else self.episode["shields"]
        _text(d, (x+40, 449), "RIFT", 25, MUTED, True)
        _text(d, (x+397, 449), "IRON MASK", 25, MUTED, True)
        _text(d, (x+40, 487), "READY" if charge == 2 else f"{charge}/2 CHARGED", 35, PURPLE, True)
        _text(d, (x+397, 487), f"{shields}/2 CHARGES", 35, (242, 189, 115), True)
        if scene.focus == 4:
            n = state["reserve"] if state else scene.received
            label = f"{n} STILL IN RESERVE"
        else:
            label = f"{scene.received} SURVIVORS IN RESERVE"
        _text(d, (x+40, 569), label, 31, TEAL, True)
        for i, world in enumerate(self.worlds[:4]):
            px = x+40+i*194
            accent = PALETTES[i][2]
            gone = i in scene.fallen or scene.impact == i
            d.rounded_rectangle((px, 641, px+174, 700), radius=12, fill=(39, 36, 57),
                                outline=(72, 62, 92) if gone else accent)
            _text(d, (px+87, 670), "Lost" if gone else world["name"], 23, MUTED if gone else accent, True, "mm")
        d.line((x+38, 751, right-38, 751), fill=(75, 66, 101), width=2)
        if cap[0] >= 0:
            self._captions(d, cap, x+40, 803, CAPTION_SIZES[0][0])

    def _captions(self, d, cap, left, top, size):
        li, page, selected = cap
        ln = self.lines[li]
        f = font("segoeui.ttf", size)
        baseline = top + f.getmetrics()[0]
        for row in self.caption_pages[li][page]:
            x = left
            for wi in row:
                word = ln.words[wi]["text"]
                # A word's top depends on its glyphs. The baseline is fixed for the whole row.
                d.text((x, baseline), word, font=f, anchor="ls", fill=TEAL if wi == selected else TEXT)
                x += f.getlength(word + " ")
            baseline += round(size * 1.24)

    def frame(self, t, cap=None, vertical=False):
        si = max(0, bisect.bisect_right(self.starts, t) - 1)
        scene = self.scenes[si]
        elapsed = t-scene.start
        if cap is None:
            cap, _ = caption_state(self.lines, t, -1)
        if vertical:
            return self._vertical(scene, cap, elapsed)
        im = _background().copy()
        if scene.focus is None:
            for i, xy in enumerate(GRID):
                self._show_board(im, scene, i, xy, 376, elapsed)
        else:
            self._show_board(im, scene, scene.focus, (111, 155), 776, elapsed)
        self._panel(im, scene, cap, elapsed)
        return im

    def _vertical(self, scene, cap, elapsed):
        im = Image.new("RGB", (1080, 1920), INK)
        if scene.focus is None:
            for i, xy in enumerate(((72, 458), (566, 458), (72, 962), (566, 962))):
                self._show_board(im, scene, i, xy, 440, elapsed)
        else:
            self._show_board(im, scene, scene.focus, (76, 453), 928, elapsed)
        d = ImageDraw.Draw(im)
        d.rectangle((0, 0, 1080, 408), fill=INK)
        d.rectangle((0, 1475, 1080, 1920), fill=INK)
        _text(d, (72, 134), "NERFED CHESS  /  ENDGAME", 33, PURPLE, True)
        _wrap(d, (72, 212), scene.title, 76, 930, TEXT, True)
        _wrap(d, (75, 321), scene.sub, 39, 930)
        if cap[0] >= 0:
            self._captions(d, cap, 74, 1498, CAPTION_SIZES[1][0])
        _text(d, (74, 1712), "Watch the full episode on Nerfed Chess", 38, TEAL, True)
        return im

    def render(self, path: Path, start=0.0, end=None, vertical=False):
        end = self.time if end is None else min(end, self.time)
        if not 0 <= start < end:
            raise ValueError("Invalid render time range")
        signal = mix_audio(self.lines, self.sounds, self.time)
        wav = path.with_suffix(".wav")
        write_wav(wav, signal[round(start*SR):round(end*SR)])
        width, height = (1080, 1920) if vertical else (W, H)
        draft = path.with_name(path.stem + ".tmp.mp4")
        cmd = [ffmpeg_bin(), "-y", "-v", "error", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{width}x{height}",
               "-r", str(FPS), "-i", "-", "-i", str(wav), "-c:v", "libx264", "-preset", "veryfast", "-crf", "19",
               "-pix_fmt", "yuv420p", "-af", "loudnorm=I=-14:TP=-1.5:LRA=11", "-c:a", "aac", "-b:a", "192k",
               "-ar", str(SR), "-movflags", "+faststart", "-shortest", str(draft)]
        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
        last_key, li, buffer, was_moving = None, -1, None, False
        try:
            for n in range(math.ceil((end-start)*FPS)):
                t = start+n/FPS
                si = bisect.bisect_right(self.starts, t)-1
                scene = self.scenes[si]
                cap, li = caption_state(self.lines, t, li)
                elapsed = t-scene.start
                moving = (scene.moves and elapsed < 1.0) or (scene.impact is not None and elapsed < 1.73)
                key = (si, cap)
                if moving or was_moving or key != last_key:
                    buffer = self.frame(t, cap, vertical).tobytes()
                proc.stdin.write(buffer)
                last_key, was_moving = key, moving
                if n % (FPS*30) == 0:
                    print(f"{path.name}: {n/FPS:.0f}/{end-start:.0f}s", flush=True)
        finally:
            proc.stdin.close()
            code = proc.wait()
        if code:
            raise RuntimeError(f"ffmpeg failed for {path.name} ({code})")
        draft.replace(path)
        return path


def _thumbnail(out: Path):
    im = _background().copy()
    d = ImageDraw.Draw(im)
    for i, (x, y) in enumerate(((102, 143), (452, 143), (102, 493), (452, 493))):
        pic = _static_board(i, 322, chess.Board("rnbqkbnr/pppppppp/8/8/8/8/8/4K3 w kq - 0 1").fen())
        im.paste(pic, (x, y))
        d.rectangle((x-2, y-2, x+324, y+324), outline=PALETTES[i][2], width=5)
    art = villain(520)
    im.paste(art, (530, 339), art)
    d.rounded_rectangle((952, 229, 1830, 770), radius=44, fill=(24, 21, 43), outline=PURPLE, width=5)
    _text(d, (1022, 315), "STOCKFISH", 119, TEXT, True)
    _text(d, (1022, 461), "MULTIVERSE", 112, TEAL, True)
    _text(d, (1024, 628), "4 WORLDS. 1 SURVIVOR?", 46, PURPLE, True)
    im.resize((1280, 720), Image.Resampling.LANCZOS).save(out / "thumbnail.jpg", quality=94)


def produce(args):
    out = args.dir
    episode = json.loads((out / "episode.json").read_text("utf-8"))
    script_path = out / "script.json"
    if args.step in ("script", "all") and (args.force or not script_path.exists()):
        write_script(episode, out)
    if args.step == "script":
        print(script_path)
        return
    script = json.loads(script_path.read_text("utf-8")) if script_path.exists() else write_script(episode, out)
    renderer = Renderer(episode, script, out)
    print(f"Timeline: {renderer.time:.1f}s, {len(renderer.scenes)} scenes", flush=True)
    (out / "chapters.json").write_text(json.dumps(renderer.chapters, indent=2), "utf-8")
    if args.step == "stills":
        stills = out / "stills"
        stills.mkdir(exist_ok=True)
        times = [float(t) for t in args.at.split(",")] if args.at else [
            .48, .8+renderer.chapters[1][0], renderer.chapters[-2][0]+2, renderer.chapters[-1][0]+2,
        ]
        for t in times:
            renderer.frame(t).save(stills / f"still_{t:06.1f}.png")
        return
    if args.step == "shorts":
        shorts = out / "shorts"
        shorts.mkdir(exist_ok=True)
        intro = next(s for s in renderer.scenes if s.kind == "intro")
        jump = next(s for s in renderer.scenes if s.name == "parallel:17")
        fall = next(s for s in renderer.scenes if s.name == "collapse:2")
        mate = next(s for s in renderer.scenes if s.kind == "outro")
        cuts = [
            ("s01", 0, intro.start + intro.duration, "This King Erased an Entire Chess World", "ENDGAME opens a Rift and the survivors escape."),
            ("s02", jump.start, fall.start, "Stockfish Promoted a Queen. It Lasted One Move", "A pawn promotes in Neon just as the Rift recharges."),
            ("s03", max(0, mate.start-15), mate.start+mate.duration, "Can Stockfish Stop the Multiverse King?", "The last board fights back after the Iron Mask is spent."),
        ]
        clips = [{"id": name, "variant": "multiverse", "copy": {"title": title, "description": desc}}
                 for name, _, _, title, desc in cuts]
        (shorts / "clips.json").write_text(json.dumps(clips, indent=2), "utf-8")
        for name, start, end, _, _ in cuts:
            if args.only is None or args.only == name:
                renderer.render(shorts / f"{name}.mp4", start, end, vertical=True)
        return
    if not (out / "thumbnail.jpg").exists():
        _thumbnail(out)
    suffix = f"_{args.t0:.0f}-{args.t1 or renderer.time:.0f}" if args.t0 or args.t1 else ""
    print(renderer.render(out / f"video{suffix}.mp4", args.t0, args.t1))
