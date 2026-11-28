from __future__ import annotations

from pathlib import Path

from shelf_inspect.config import BackendConfig
from shelf_inspect.models import Detection, Frame

from .base import BackendUnavailable, BaseInfer
from .manifest import verify_model_manifest
from .yolo_postprocess import postprocess_yolo_output


class RknnBackend(BaseInfer):
    """RK3588 adapter interface.

    The adapter is intentionally lazy so the PC image does not require the
    vendor SDK. It must be exercised on target hardware before being marked
    supported.
    """

    def __init__(self, metadata, config: BackendConfig) -> None:
        super().__init__(metadata)
        self.config = config
        self.runtime = None

    def load_model(self) -> None:
        verify_model_manifest(self.config)
        try:
            from rknnlite.api import RKNNLite
        except ImportError as exc:
            raise BackendUnavailable(
                "RKNN backend requires rknn-toolkit-lite2 on the target device"
            ) from exc
        model_path = Path(self.config.model_path)
        if not model_path.is_file():
            raise FileNotFoundError(f"RKNN model not found: {model_path}")
        runtime = RKNNLite()
        ret = runtime.load_rknn(str(model_path))
        if ret != 0:
            raise RuntimeError(f"RKNN load_rknn failed with code {ret}")
        ret = runtime.init_runtime(core_mask=int(self.config.options.get("npu_core_mask", 0)))
        if ret != 0:
            raise RuntimeError(f"RKNN init_runtime failed with code {ret}")
        self.runtime = runtime

    def infer(self, frame: Frame) -> list[Detection]:
        if self.runtime is None:
            raise RuntimeError("load_model() must be called before infer()")
        if frame.image is None:
            raise ValueError("RKNN backend requires frame.image")
        import cv2
        import numpy as np

        image = frame.image
        original_height, original_width = image.shape[:2]
        target_width = self.config.input.width
        target_height = self.config.input.height
        ratio = min(target_width / original_width, target_height / original_height)
        resized = cv2.resize(
            image,
            (
                max(1, int(round(original_width * ratio))),
                max(1, int(round(original_height * ratio))),
            ),
        )
        pad_x = (target_width - resized.shape[1]) / 2
        pad_y = (target_height - resized.shape[0]) / 2
        canvas = np.full((target_height, target_width, 3), 114, dtype=np.uint8)
        left, top = int(round(pad_x)), int(round(pad_y))
        canvas[top : top + resized.shape[0], left : left + resized.shape[1]] = resized
        if self.config.input.color_order.lower() == "rgb":
            canvas = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        if self.config.input.layout.lower() == "nchw":
            canvas = np.transpose(canvas, (2, 0, 1))
        inputs = np.expand_dims(canvas, axis=0)
        outputs = self.runtime.inference(inputs=[inputs])
        if not outputs:
            return []
        return postprocess_yolo_output(
            outputs[0],
            self.config,
            original_width=original_width,
            original_height=original_height,
            ratio=ratio,
            pad_x=pad_x,
            pad_y=pad_y,
        )

    def release(self) -> None:
        if self.runtime is not None:
            self.runtime.release()
            self.runtime = None
