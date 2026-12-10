"""CLI: python -m chess_slop <games|script|stills|render|all|auth|upload|thumb|shorts|shorts-upload> [папка эпизода] [опции]

Шаги кешируются в папке эпизода: episode.json → script.json → tts/ → video.mp4.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def main() -> None:
    ap = argparse.ArgumentParser(prog="chess_slop")
    ap.add_argument("step", choices=["games", "script", "stills", "render", "all", "auth", "upload", "thumb",
                                       "shorts", "shorts-upload"])
    ap.add_argument("dir", type=Path, nargs="?", default=Path("data/chess/ep1"))
    ap.add_argument("--games", type=int, default=24, help="партий на раунд при отборе")
    ap.add_argument("--variant", choices=["alien", "bomb", "villain", "multiverse"], help="games: какая механика")
    ap.add_argument("--from", dest="t0", type=float, default=0.0, help="рендер с секунды")
    ap.add_argument("--to", dest="t1", type=float, default=None, help="рендер до секунды")
    ap.add_argument("--at", type=str, default="", help="секунды для stills через запятую")
    ap.add_argument("--force", action="store_true", help="пересчитать шаг, даже если есть кеш")
    ap.add_argument("--n", type=int, default=2, help="shorts-upload: сколько загрузить за запуск")
    ap.add_argument("--publish", type=str, default=None,
                    help="upload: время публикации ISO, напр. 2026-12-08T17:00Z (иначе через 20 мин)")
    ap.add_argument("--only", type=str, default=None, help="shorts: перерендерить один ролик (s01…)")
    a = ap.parse_args()
    d: Path = a.dir
    episode_path = d / "episode.json"
    if a.step in ("games", "script", "stills", "render", "all", "shorts"):
        variant = a.variant or "alien"
        if episode_path.exists() and not (a.force and a.variant and a.step in ("games", "all")):
            variant = json.loads(episode_path.read_text("utf-8")).get("variant", variant)
        if variant == "multiverse":
            from chess_slop.multiverse import build

            if a.step in ("games", "all") and (a.force or not episode_path.exists()):
                build(d, games=a.games)
            if a.step != "games":
                from chess_slop.multiverse_video import produce

                produce(a)
            return
    if a.step in ("shorts", "shorts-upload"):
        from chess_slop import shorts as sh
        out = d / "shorts"
        if a.step == "shorts-upload":
            # d — папка выпуска или data/chess: очередь общая для всех выпусков
            sh.upload_next(d if (d / "shorts").exists() is False else d.parent, a.n)
            return
        if a.force or not (out / "clips.json").exists():
            ep = json.loads((d / "episode.json").read_text("utf-8"))
            sh.harvest(out, variant=ep.get("variant", "alien"))
        if a.force or not any("copy" in c for c in json.loads((out / "clips.json").read_text("utf-8"))):
            sh.write_copy(out)
        sh.render_all(out, a.only)
        return
    if a.step in ("auth", "upload", "thumb"):
        from chess_slop import upload as up
        if a.step == "auth":
            up.auth()
        elif a.step == "upload":
            from datetime import datetime
            when = datetime.fromisoformat(a.publish.replace("Z", "+00:00")) if a.publish else None
            up.upload(d, publish_at=when)
        else:
            up.set_thumbnail(d)
        return
    d.mkdir(parents=True, exist_ok=True)

    ep_path, sc_path = d / "episode.json", d / "script.json"
    if a.step in ("games", "all") and (a.force or not ep_path.exists()):
        from chess_slop.episode import build
        build(d, n_games=a.games, variant=a.variant or "alien")
    if a.step == "games":
        return
    ep = json.loads(ep_path.read_text("utf-8"))

    if a.step in ("script", "all") and (a.force or not sc_path.exists()):
        from chess_slop.script import write_script
        write_script(ep, d)
    if a.step == "script":
        print(sc_path.read_text("utf-8"))
        return
    script = json.loads(sc_path.read_text("utf-8"))

    from chess_slop.render import Renderer
    r = Renderer(ep, script, d)
    words = sum(len(ln.words) for ln in r.lines)
    print(f"Таймлайн: {r.total / 60:.1f} мин, {len(r.segs)} сегментов, {len(r.lines)} реплик, {words} слов")
    if a.step == "stills":
        times = [float(x) for x in a.at.split(",") if x] or [1, 8, r.segs[2].start + 1]
        for p in r.stills(times, d / "stills"):
            print(p)
        return
    suffix = "" if a.t0 == 0 and a.t1 is None else f"_{a.t0:.0f}-{a.t1 or r.total:.0f}"
    out = r.render(d / f"video{suffix}.mp4", a.t0, a.t1)
    print(f"Готово: {out}")


if __name__ == "__main__":
    sys.exit(main())
