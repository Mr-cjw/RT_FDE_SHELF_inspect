from __future__ import annotations

import argparse
import json
import logging
import sys
from pathlib import Path

from shelf_inspect.config import ConfigError, load_config_bundle
from shelf_inspect.demo import run_demo
from shelf_inspect.infer_backend.factory import get_engine
from shelf_inspect.ops_agent.release import (
    ReleaseVerificationError,
    build_signed_manifest,
    verify_manifest,
)
from shelf_inspect.runtime import run_service


def _add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", default="config", help="configuration directory")
    parser.add_argument("--profile", default=None, help="hardware profile under config/profiles")
    parser.add_argument("--verbose", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shelf-inspect")
    subparsers = parser.add_subparsers(dest="command", required=True)

    check = subparsers.add_parser("check", help="validate configuration and backend wiring")
    _add_common(check)
    check.add_argument(
        "--load-backend",
        action="store_true",
        help="also load model/runtime; useful for target hardware preflight",
    )

    demo = subparsers.add_parser("demo", help="run deterministic state-machine demo")
    _add_common(demo)
    demo.add_argument("--keep-data", action="store_true")

    serve = subparsers.add_parser("serve", help="run camera, inference and API service")
    _add_common(serve)
    serve.add_argument("--duration-sec", type=float, default=None)

    release = subparsers.add_parser("release", help="sign or verify a release bundle")
    release_sub = release.add_subparsers(dest="release_command", required=True)
    sign = release_sub.add_parser("sign", help="build and sign an Ed25519 manifest")
    sign.add_argument("--bundle-dir", required=True)
    sign.add_argument("--version", required=True)
    sign.add_argument("--private-key", required=True)
    sign.add_argument("--output", default=None)
    verify = release_sub.add_parser("verify", help="verify a signed release manifest")
    verify.add_argument("--bundle-dir", required=True)
    verify.add_argument("--manifest", required=True)
    verify.add_argument("--public-key", required=True)
    return parser


def _load(args: argparse.Namespace):
    return load_config_bundle(Path(args.config), profile=args.profile)


def _check(args: argparse.Namespace) -> int:
    bundle = _load(args)
    engine = get_engine(bundle.backend)
    if args.load_backend:
        engine.load_model()
        try:
            if not engine.health_check():
                raise RuntimeError("backend health check failed")
        finally:
            engine.release()
    print(
        json.dumps(
            {
                "ok": True,
                "site_id": bundle.app.site_id,
                "config_hash": bundle.config_hash,
                "profile": bundle.profile,
                "backend": bundle.backend.backend_type,
                "model_path": bundle.backend.model_path,
                "manifest_path": bundle.backend.manifest_path,
                "strict_manifest": bool(bundle.backend.options.get("strict_manifest", False)),
                "cameras": len(bundle.cameras),
                "rois": sum(len(camera.rois) for camera in bundle.cameras),
                "data_dir": str(bundle.app.data_dir),
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if getattr(args, "verbose", False) else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    try:
        if args.command == "check":
            return _check(args)
        if args.command == "demo":
            result = run_demo(_load(args), keep_data=args.keep_data)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if args.command == "serve":
            return run_service(_load(args), duration_sec=args.duration_sec)
        if args.command == "release":
            if args.release_command == "sign":
                path = build_signed_manifest(
                    bundle_dir=args.bundle_dir,
                    version=args.version,
                    private_key_path=args.private_key,
                    output_path=args.output,
                )
                print(json.dumps({"ok": True, "manifest": str(path)}, ensure_ascii=False))
                return 0
            if args.release_command == "verify":
                verified = verify_manifest(
                    manifest_path=args.manifest,
                    base_dir=args.bundle_dir,
                    require_signature=True,
                    public_key_path=args.public_key,
                )
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "version": verified.version,
                            "signed": verified.signed,
                            "files": len(verified.manifest.get("files", {})),
                        },
                        ensure_ascii=False,
                    )
                )
                return 0
    except (
        ConfigError,
        FileNotFoundError,
        RuntimeError,
        ValueError,
        ReleaseVerificationError,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
