from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from shelf_inspect.config import load_config_bundle
from shelf_inspect.infer_backend.onnx import OnnxBackend


def build_constant_yolo_model(path: Path) -> None:
    np = pytest.importorskip("numpy")
    onnx = pytest.importorskip("onnx")
    from onnx import TensorProto, helper

    # One prediction: x=32, y=32, w=32, h=32, product=0.9, empty_slot=0.1.
    values = np.asarray([[32.0], [32.0], [32.0], [32.0], [0.9], [0.1]], dtype=np.float32)
    constant = helper.make_tensor("fixture_values", TensorProto.FLOAT, [1, 6, 1], values.ravel())
    node = helper.make_node("Constant", [], ["output0"], value=constant)
    graph = helper.make_graph(
        [node],
        "constant_yolo_fixture",
        [helper.make_tensor_value_info("images", TensorProto.FLOAT, [1, 3, 64, 64])],
        [helper.make_tensor_value_info("output0", TensorProto.FLOAT, [1, 6, 1])],
    )
    model = helper.make_model(
        graph,
        producer_name="shelf-inspect-contract-test",
        opset_imports=[helper.make_opsetid("", 13)],
    )
    model.ir_version = 9
    onnx.checker.check_model(model)
    onnx.save(model, path)


def test_onnx_backend_contract_with_tiny_model(config_dir: Path, tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    pytest.importorskip("cv2")
    pytest.importorskip("onnxruntime")
    model_path = tmp_path / "fixture.onnx"
    build_constant_yolo_model(model_path)
    bundle = load_config_bundle(config_dir)
    config = replace(
        bundle.backend,
        backend_type="onnx",
        model_path=str(model_path),
        manifest_path="",
        model_version="fixture-1",
        options={},
        input=replace(bundle.backend.input, width=64, height=64),
    )
    from shelf_inspect.infer_backend.base import ModelMetadata

    backend = OnnxBackend(
        ModelMetadata(
            backend="onnx",
            model_path=str(model_path),
            model_version="fixture-1",
            device_id="cpu",
        ),
        config,
    )
    backend.load_model()
    try:
        image = np.zeros((32, 32, 3), dtype=np.uint8)
        from shelf_inspect.models import Frame

        detections = backend.infer(Frame("cam", 0, 0, image=image))
        assert len(detections) == 1
        assert detections[0].class_name == "product"
        assert detections[0].confidence > 0.8
    finally:
        backend.release()
