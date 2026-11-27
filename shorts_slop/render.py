"""Рендер вертикального 1080x1920 клипа с вшитыми субтитрами и нормализацией громкости."""
from __future__ import annotations

import logging
from pathlib import Path

from shorts_slop.config import Settings
from shorts_slop.media import run_ffmpeg

log = logging.getLogger(__name__)

W, H = 1080, 1920

ENCODERS = {
    "libx264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-profile:v", "high"],
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-b:v", "0", "-profile:v", "high"],
}


def build_filter(settings: Settings, ass_name: str | None) -> str:
    if settings.layout == "crop":
        video = f"[0:v]scale={W}:{H}:force_original_aspect_ratio=increase,crop={W}:{H}"
    else:
        # blur: размытая растянутая копия на фоне + чуть увеличенное видео по центру
        fw = int(round(W * settings.fg_zoom / 2)) * 2
        fg = f"scale={fw}:-2" + (f",crop={W}:ih" if fw > W else "")
        video = (
            "[0:v]split=2[bg][fg];"
            f"[bg]scale=270:480:force_original_aspect_ratio=increase,crop=270:480,"
            f"gblur=sigma=12,scale={W}:{H},eq=brightness=-0.12:saturation=1.15[bgb];"
            f"[fg]{fg}[fgs];"
            "[bgb][fgs]overlay=(W-w)/2:(H-h)/2"
        )
    video += ",fps=30,setsar=1"
    if ass_name:
        video += f",subtitles={ass_name}"
    video += ",format=yuv420p[v]"
    audio = "[0:a]loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
    return f"{video};{audio}"


def render_clip(settings: Settings, src: Path, start: float, end: float, ass: Path | None, out: Path) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    enc = ENCODERS.get(settings.video_encoder)
    if enc is None:
        raise ValueError(f"Неизвестный VIDEO_ENCODER={settings.video_encoder}, доступны: {list(ENCODERS)}")
    tmp = out.with_name(out.stem + ".tmp.mp4")
    args = [
        "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src.resolve()),
        "-filter_complex", build_filter(settings, ass.name if ass else None),
        "-map", "[v]", "-map", "[a]",
        *enc,
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(tmp.resolve()),
    ]
    log.info("Рендер %s (%.1f c)", out.parent.name, end - start)
    # cwd = папка с .ass, чтобы передать фильтру subtitles просто имя файла
    # (экранирование Windows-путей вида C:\... внутри filtergraph — боль)
    run_ffmpeg(settings, args, cwd=ass.parent if ass else None)
    tmp.replace(out)
    return out
