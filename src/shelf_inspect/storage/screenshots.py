from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from shelf_inspect.models import ImageAsset

Encoder = Callable[[Any, int], bytes]


class ScreenshotError(RuntimeError):
    pass


def _safe_segment(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", raw).strip("._")
    return cleaned[:80] or "unknown"


def _default_jpeg_encoder(image: Any, quality: int) -> bytes:
    try:
        import cv2
    except ImportError as exc:
        raise ScreenshotError("screenshot capture requires opencv-python-headless") from exc
    ok, encoded = cv2.imencode(
        ".jpg",
        image,
        [int(cv2.IMWRITE_JPEG_QUALITY), quality],
    )
    if not ok:
        raise ScreenshotError("OpenCV failed to encode screenshot")
    return encoded.tobytes()


class ScreenshotManager:
    def __init__(
        self,
        data_dir: str | Path,
        jpeg_quality: int = 85,
        encoder: Encoder | None = None,
    ) -> None:
        self.root = (Path(data_dir) / "screenshots").resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.jpeg_quality = jpeg_quality
        self.encoder = encoder or _default_jpeg_encoder

    def capture(
        self,
        image_id: str,
        image: Any,
        camera_id: str,
        roi_id: str,
        timestamp_ms: int,
    ) -> ImageAsset:
        if image is None:
            raise ScreenshotError("frame has no image")
        encoded = self.encoder(image, self.jpeg_quality)
        if not encoded:
            raise ScreenshotError("screenshot encoder returned empty bytes")
        moment = datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc)
        directory = (
            self.root
            / _safe_segment(camera_id)
            / moment.strftime("%Y")
            / moment.strftime("%m")
            / moment.strftime("%d")
        )
        directory.mkdir(parents=True, exist_ok=True)
        safe_roi = _safe_segment(roi_id)
        destination = directory / f"{_safe_segment(image_id)}-{safe_roi}.jpg"
        temporary = destination.with_suffix(".jpg.tmp")
        temporary.write_bytes(encoded)
        os.replace(temporary, destination)
        digest = hashlib.sha256(encoded).hexdigest()
        return ImageAsset(
            id=image_id,
            path=str(destination),
            sha256=digest,
            size_bytes=len(encoded),
            created_at_ms=timestamp_ms,
        )
