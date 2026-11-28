from __future__ import annotations

from shelf_inspect.config import BackendConfig
from shelf_inspect.models import Detection, Frame

from .base import BackendUnavailable, BaseInfer
from .manifest import verify_model_manifest
from .yolo_postprocess import postprocess_yolo_output


class OnnxBackend(BaseInfer):
    def __init__(self, metadata, config: BackendConfig) -> None:
        super().__init__(metadata)
        self.config = config
        self.session = None
        self.input_name: str | None = None

    def load_model(self) -> None:
        verify_model_manifest(self.config)
        try:
            import onnxruntime as ort
        except ImportError as exc:
            raise BackendUnavailable(
                "ONNX backend requires the optional 'onnx' dependencies"
            ) from exc
        from pathlib import Path

        if not self.config.model_path or not Path(self.config.model_path).is_file():
            raise FileNotFoundError(f"ONNX model not found: {self.config.model_path}")
        options = ort.SessionOptions()
        options.intra_op_num_threads = int(self.config.options.get("intra_op_threads", 0))
        session = ort.InferenceSession(
            self.config.model_path,
            sess_options=options,
            providers=self.config.options.get("providers") or ["CPUExecutionProvider"],
        )
        inputs = session.get_inputs()
        if not inputs:
            raise BackendUnavailable("ONNX model has no inputs")
        self.session = session
        self.input_name = inputs[0].name

    def _preprocess(self, image):
        import cv2
        import numpy as np

        height, width = image.shape[:2]
        target_width = self.config.input.width
        target_height = self.config.input.height
        ratio = min(target_width / width, target_height / height)
        resized_width = max(1, int(round(width * ratio)))
        resized_height = max(1, int(round(height * ratio)))
        resized = cv2.resize(image, (resized_width, resized_height))
        pad_x = (target_width - resized_width) / 2
        pad_y = (target_height - resized_height) / 2
        canvas = np.full((target_height, target_width, 3), 114, dtype=np.uint8)
        left = int(round(pad_x))
        top = int(round(pad_y))
        canvas[top : top + resized_height, left : left + resized_width] = resized
        if self.config.input.color_order.lower() == "rgb":
            canvas = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
        tensor = canvas.astype(np.float32) * self.config.input.scale
        mean = np.asarray(self.config.input.mean, dtype=np.float32)
        std = np.asarray(self.config.input.std, dtype=np.float32)
        tensor = (tensor - mean) / std
        if self.config.input.layout.lower() == "nchw":
            tensor = tensor.transpose(2, 0, 1)
        tensor = np.expand_dims(tensor, axis=0)
        return tensor, width, height, ratio, pad_x, pad_y

    def infer(self, frame: Frame) -> list[Detection]:
        if self.session is None or self.input_name is None:
            raise RuntimeError("load_model() must be called before infer()")
        if frame.image is None:
            raise ValueError("ONNX backend requires frame.image")
        tensor, width, height, ratio, pad_x, pad_y = self._preprocess(frame.image)
        outputs = self.session.run(None, {self.input_name: tensor})
        if not outputs:
            return []
        return postprocess_yolo_output(
            outputs[0],
            self.config,
            original_width=width,
            original_height=height,
            ratio=ratio,
            pad_x=pad_x,
            pad_y=pad_y,
        )

    def release(self) -> None:
        self.session = None
        self.input_name = None
