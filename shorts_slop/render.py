"""Рендер вертикального 1080x1920 клипа с вшитыми субтитрами и нормализацией громкости."""
from __future__ import annotations

import logging
from pathlib import Path

from shorts_slop.config import Settings
from shorts_slop.layout import Layout, center_crop, facecam_crop
from shorts_slop.media import run_ffmpeg

log = logging.getLogger(__name__)

W, H = 1080, 1920

# maxrate: шумные сцены (туман, дождь, конфетти) иначе раздувают клип до 50+ МБ
RATE_CAP = ["-maxrate", "6M", "-bufsize", "12M"]
ENCODERS = {
    "libx264": ["-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-profile:v", "high", *RATE_CAP],
    "h264_nvenc": ["-c:v", "h264_nvenc", "-preset", "p5", "-rc", "vbr", "-cq", "21", "-profile:v", "high", *RATE_CAP],
}


def cam_height(settings: Settings) -> int:
    return _even(H * settings.facecam_ratio)


def _even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


def subtitle_margin(settings: Settings, layout: Layout | None) -> int:
    """Для stack субтитры ставим на стык вебки и геймплея — там они не закрывают ни лицо, ни игру."""
    if layout and layout.mode == "stack":
        return H - cam_height(settings) - settings.subtitle_size // 2 - 10
    return settings.subtitle_margin_v


def build_filter(settings: Settings, ass_name: str | None, layout: Layout | None = None,
                 mute: list[tuple[float, float]] | None = None) -> str:
    mode = layout.mode if layout else settings.layout
    if mode == "stack" and layout and layout.face:
        ch = cam_height(settings)
        cw_, chh, cx, cy = facecam_crop(layout, W, ch, settings.facecam_zoom)
        gw, gh, gx, gy = center_crop(layout.src_w, layout.src_h, W, H - ch)
        video = (
            "[0:v]split=2[c][g];"
            f"[c]crop={cw_}:{chh}:{cx}:{cy},scale={W}:{ch},setsar=1[cam];"
            f"[g]crop={gw}:{gh}:{gx}:{gy},scale={W}:{H - ch},setsar=1[game];"
            "[cam][game]vstack=inputs=2"
        )
    elif mode == "facecrop" and layout and layout.face:
        x, _, fw, _ = layout.face
        cw_, chh, cx, cy = center_crop(layout.src_w, layout.src_h, W, H, cx=x + fw / 2)
        video = f"[0:v]crop={cw_}:{chh}:{cx}:{cy},scale={W}:{H}"
    elif mode == "crop":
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
    audio = "[0:a]"
    if mute:
        # время t — от начала клипа (-ss стоит перед -i). Кавычки защищают запятые внутри between()
        cond = "+".join(f"between(t,{s:.2f},{e:.2f})" for s, e in mute)
        audio += f"volume=enable='{cond}':volume=0,"
    audio += "loudnorm=I=-14:TP=-1.5:LRA=11,aresample=48000[a]"
    return f"{video};{audio}"


def render_clip(settings: Settings, src: Path, start: float, end: float, ass: Path | None, out: Path,
                layout: Layout | None = None, mute: list[tuple[float, float]] | None = None) -> Path:
    out.parent.mkdir(parents=True, exist_ok=True)
    enc = ENCODERS.get(settings.video_encoder)
    if enc is None:
        raise ValueError(f"Неизвестный VIDEO_ENCODER={settings.video_encoder}, доступны: {list(ENCODERS)}")
    tmp = out.with_name(out.stem + ".tmp.mp4")
    args = [
        "-ss", f"{start:.3f}", "-t", f"{end - start:.3f}", "-i", str(src.resolve()),
        "-filter_complex", build_filter(settings, ass.name if ass else None, layout, mute),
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
