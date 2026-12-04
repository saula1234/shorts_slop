"""Поиск и запуск Stockfish."""
from __future__ import annotations

import glob
import os
import shutil
from pathlib import Path

import chess.engine


def stockfish_path() -> str:
    env = os.getenv("STOCKFISH_PATH")
    if env and Path(env).exists():
        return env
    found = shutil.which("stockfish")
    if found:
        return found
    # winget кладёт бинарник сюда; PATH процесса VS Code обновляется только после перезапуска
    pattern = os.path.expandvars(r"%LOCALAPPDATA%\Microsoft\WinGet\Packages\Stockfish.Stockfish_*\**\stockfish*.exe")
    hits = glob.glob(pattern, recursive=True)
    if hits:
        return hits[0]
    raise RuntimeError("Stockfish не найден: winget install Stockfish.Stockfish или STOCKFISH_PATH в .env")


def open_engine(threads: int = 1, hash_mb: int = 64) -> chess.engine.SimpleEngine:
    eng = chess.engine.SimpleEngine.popen_uci(stockfish_path())
    eng.configure({"Threads": threads, "Hash": hash_mb})
    return eng
