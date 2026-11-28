"""Выбор раскладки кадра по лицам в исходнике.

- stack:    небольшое лицо стоит на месте весь клип → это вебка стримера поверх игры.
            Вебка — сверху, геймплей (центральный кроп) — снизу. Классика стрим-шортсов.
- facecrop: крупное неподвижное лицо → подкаст / just chatting. Кроп 9:16, центрированный на лице.
- fallback: лиц нет или они бегают (персонажи игры) → LAYOUT из настроек (blur/crop).

Детектор — YuNet из OpenCV Zoo (ONNX ~230 КБ, CPU, ~20-50 мс на кадр 1080p).
"""
from __future__ import annotations

import logging
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from shorts_slop.config import Settings

log = logging.getLogger(__name__)

YUNET_URL = ("https://github.com/opencv/opencv_zoo/raw/main/models/"
             "face_detection_yunet/face_detection_yunet_2023mar.onnx")

STATIC_TOL = 0.04      # допустимый «дрейф» центра лица, доля ширины/высоты кадра
MIN_PRESENCE = 0.45    # лицо должно быть хотя бы на такой доле сэмплов
FACECAM_MAX_W = 0.18   # лицо уже этого (доля ширины кадра) — вебка поверх игры, шире — «лицо во весь кадр»
CENTER_ZONE = (0.3, 0.7)  # центр лица в этой полосе по ширине — это сцена, а не вебка-оверлей


@dataclass
class Layout:
    mode: str                                 # stack | facecrop | blur | crop
    src_w: int = 0
    src_h: int = 0
    face: tuple[int, int, int, int] | None = None   # медианный бокс лица x, y, w, h (px исходника)
    presence: float = 0.0                     # доля сэмплов, где лицо найдено

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _model_path(settings: Settings) -> Path:
    path = settings.data_dir / "models" / "face_detection_yunet_2023mar.onnx"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        log.info("Скачиваю модель детекции лиц YuNet...")
        tmp = path.with_suffix(".tmp")
        urllib.request.urlretrieve(YUNET_URL, tmp)
        if tmp.stat().st_size < 100_000:  # вместо модели пришла HTML-страница / LFS-указатель
            tmp.unlink()
            raise RuntimeError(f"Не удалось скачать YuNet с {YUNET_URL}")
        tmp.replace(path)
    return path


def _sample_faces(video: Path, start: float, end: float, settings: Settings,
                  samples: int) -> tuple[list[list[tuple[float, ...]]], int, int]:
    import cv2

    try:  # безвредное "Targets are not supported by the new graph engine" на каждый детектор
        cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
    except AttributeError:
        pass
    cap = cv2.VideoCapture(str(video))
    if not cap.isOpened():
        raise RuntimeError(f"OpenCV не открыл {video}")
    w = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    h = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))
    detector = cv2.FaceDetectorYN.create(str(_model_path(settings)), "", (w, h), 0.75, 0.3, 50)
    per_frame: list[list[tuple[float, ...]]] = []
    dur = max(end - start, 0.1)
    for i in range(samples):
        t = start + dur * (i + 0.5) / samples
        cap.set(cv2.CAP_PROP_POS_MSEC, t * 1000)
        ok, frame = cap.read()
        if not ok or frame is None:
            continue
        if frame.shape[1] != w or frame.shape[0] != h:
            h, w = frame.shape[:2]
            detector.setInputSize((w, h))
        _, faces = detector.detect(frame)
        dets = []
        for f in (faces if faces is not None else []):
            x, y, fw, fh, score = float(f[0]), float(f[1]), float(f[2]), float(f[3]), float(f[-1])
            dets.append((x + fw / 2, y + fh / 2, fw, fh, score))
        per_frame.append(dets)
    cap.release()
    return per_frame, w, h


def _best_static_face(per_frame: list[list[tuple[float, ...]]], w: int, h: int):
    """Кластеризуем лица по положению; берём кластер, который присутствует на наибольшем числе кадров."""
    clusters: list[dict[str, Any]] = []
    for fi, dets in enumerate(per_frame):
        for cx, cy, fw, fh, _ in dets:
            for c in clusters:
                mx, my = np.mean(c["cx"]), np.mean(c["cy"])
                if abs(cx - mx) < STATIC_TOL * w and abs(cy - my) < STATIC_TOL * h:
                    c["cx"].append(cx); c["cy"].append(cy); c["fw"].append(fw); c["fh"].append(fh)
                    c["frames"].add(fi)
                    break
            else:
                clusters.append({"cx": [cx], "cy": [cy], "fw": [fw], "fh": [fh], "frames": {fi}})
    if not clusters or not per_frame:
        return None, 0.0
    best = max(clusters, key=lambda c: len(c["frames"]))
    presence = len(best["frames"]) / len(per_frame)
    if presence < MIN_PRESENCE:
        return None, presence
    fw, fh = float(np.median(best["fw"])), float(np.median(best["fh"]))
    cx, cy = float(np.median(best["cx"])), float(np.median(best["cy"]))
    return (int(cx - fw / 2), int(cy - fh / 2), int(fw), int(fh)), presence


def choose_layout(settings: Settings, video: Path, start: float, end: float, samples: int = 12) -> Layout:
    fallback = settings.layout if settings.layout in ("blur", "crop") else "blur"
    if settings.layout != "auto":
        return Layout(mode=settings.layout)
    try:
        per_frame, w, h = _sample_faces(video, start, end, settings, samples)
    except Exception as e:
        log.warning("Детекция лиц не удалась (%s) — раскладка %s", e, fallback)
        return Layout(mode=fallback)
    face, presence = _best_static_face(per_frame, w, h)
    if face is None:
        log.info("  раскладка: %s (стабильного лица нет, presence=%.0f%%)", fallback, presence * 100)
        return Layout(mode=fallback, src_w=w, src_h=h, presence=presence)
    # Вебка-оверлей живёт у края кадра (у Спида — слева, у Kai — справа). Небольшое неподвижное лицо
    # в центре — это основная сцена (IRL, видеозвонок): «вебка сверху + игра снизу» показала бы её дважды.
    cx = (face[0] + face[2] / 2) / w
    is_overlay = face[2] < FACECAM_MAX_W * w and not (CENTER_ZONE[0] <= cx <= CENTER_ZONE[1])
    mode = "stack" if is_overlay else "facecrop"
    log.info("  раскладка: %s (лицо %dx%d в (%d,%d), presence=%.0f%%)",
             mode, face[2], face[3], face[0], face[1], presence * 100)
    return Layout(mode=mode, src_w=w, src_h=h, face=face, presence=presence)


# ---------- геометрия кропов ----------

def _even(v: float) -> int:
    return max(2, int(round(v / 2)) * 2)


def _fit_crop(cw: float, ch: float, cx: float, cy: float, w: int, h: int) -> tuple[int, int, int, int]:
    """Кроп cw x ch с центром (cx, cy), ужатый в границы кадра с сохранением пропорций."""
    scale = min(1.0, w / cw, h / ch)
    icw = min(_even(cw * scale), w - w % 2)
    ich = min(_even(ch * scale), h - h % 2)
    x = int(min(max(0.0, cx - icw / 2), w - icw)) // 2 * 2
    y = int(min(max(0.0, cy - ich / 2), h - ich)) // 2 * 2
    return icw, ich, x, y


def facecam_crop(layout: Layout, out_w: int, out_h: int, zoom: float) -> tuple[int, int, int, int]:
    """Кроп вокруг вебки: ширина ≈ zoom × ширина лица, лицо по центру.
    (Сдвиг вниз «под плечи» на реальных стримах цеплял оверлеи под вебкой — счётчики, алерты.)"""
    x, y, fw, fh = layout.face
    aspect = out_w / out_h
    cw = fw * zoom
    ch = cw / aspect
    return _fit_crop(cw, ch, x + fw / 2, y + fh / 2, layout.src_w, layout.src_h)


def center_crop(src_w: int, src_h: int, out_w: int, out_h: int, cx: float | None = None) -> tuple[int, int, int, int]:
    aspect = out_w / out_h
    if src_w / src_h > aspect:
        ch, cw = src_h, src_h * aspect
    else:
        cw, ch = src_w, src_w / aspect
    return _fit_crop(cw, ch, src_w / 2 if cx is None else cx, src_h / 2, src_w, src_h)
