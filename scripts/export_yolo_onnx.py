#!/usr/bin/env python3
"""Export an Ultralytics YOLO checkpoint to ONNX and write a model manifest.

This helper intentionally imports ultralytics lazily. The team must review the
Ultralytics license before any commercial redistribution.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--weights", required=True, help="YOLO .pt checkpoint")
    parser.add_argument("--output", default="weights/shelf.onnx")
    parser.add_argument("--manifest", default="weights/shelf-model.json")
    parser.add_argument("--model-version", required=True)
    parser.add_argument("--license", default="to-be-reviewed")
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--opset", type=int, default=12)
    parser.add_argument("--simplify", action="store_true")
    parser.add_argument("--dynamic", action="store_true")
    parser.add_argument("--dataset", default="")
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    try:
        from ultralytics import YOLO
    except ImportError as exc:
        raise SystemExit(
            "ultralytics is not installed; install the team-approved version and review its license"
        ) from exc

    weights = Path(args.weights).resolve()
    if not weights.is_file():
        raise SystemExit(f"weights not found: {weights}")
    model = YOLO(str(weights))
    exported = Path(
        model.export(
            format="onnx",
            imgsz=args.imgsz,
            opset=args.opset,
            simplify=args.simplify,
            dynamic=args.dynamic,
        )
    ).resolve()
    output = Path(args.output).resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if exported != output:
        shutil.copy2(exported, output)

    names = model.names
    if isinstance(names, dict):
        class_names = [str(names[index]) for index in sorted(names)]
    else:
        class_names = [str(name) for name in names]
    manifest = {
        "model_version": args.model_version,
        "format": "onnx",
        "class_names": class_names,
        "input_shape": [1, 3, args.imgsz, args.imgsz],
        "sha256": sha256_file(output),
        "license": args.license,
        "quantization": "fp32",
        "training_dataset": args.dataset,
        "calibration_dataset": "",
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "source_weights": weights.name,
        "opset": args.opset,
        "dynamic": bool(args.dynamic),
        "simplify": bool(args.simplify),
    }
    manifest_path = Path(args.manifest).resolve()
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"onnx: {output}")
    print(f"manifest: {manifest_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
