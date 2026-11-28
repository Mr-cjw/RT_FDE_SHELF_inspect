#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import signal
import sys
from typing import Any

try:
    import gi

    gi.require_version("Gst", "1.0")
    gi.require_version("GstRtspServer", "1.0")
    from gi.repository import GLib, Gst, GstRtspServer
except (ImportError, ValueError) as exc:
    print(
        "error: GStreamer RTSP server bindings are unavailable; install "
        "gir1.2-gst-rtsp-server-1.0",
        file=sys.stderr,
    )
    print(f"detail: {exc}", file=sys.stderr)
    raise SystemExit(2) from exc


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a local synthetic VP8 RTSP source for software-in-the-loop tests."
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8554)
    parser.add_argument("--path", default="/shelf")
    parser.add_argument("--width", type=int, default=640)
    parser.add_argument("--height", type=int, default=480)
    parser.add_argument("--fps", type=int, default=5)
    parser.add_argument("--pattern", default="smpte")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    mount_path = "/" + args.path.strip("/")
    Gst.init(None)
    server = GstRtspServer.RTSPServer()
    server.set_address(args.host)
    server.set_service(str(args.port))
    factory = GstRtspServer.RTSPMediaFactory()
    factory.set_shared(True)
    launch = (
        "( videotestsrc is-live=true pattern="
        f"{args.pattern} ! video/x-raw,width={args.width},height={args.height},"
        f"framerate={args.fps}/1 ! vp8enc deadline=1 keyframe-max-dist=10 "
        "! rtpvp8pay name=pay0 pt=96 )"
    )
    factory.set_launch(launch)
    server.get_mount_points().add_factory(mount_path, factory)
    server.attach(None)

    loop = GLib.MainLoop()

    def stop(*_: Any) -> bool:
        loop.quit()
        return False

    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, stop)
    GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, stop)
    print(
        json.dumps(
            {
                "status": "ready",
                "url": f"rtsp://{args.host}:{args.port}{mount_path}",
                "width": args.width,
                "height": args.height,
                "fps": args.fps,
                "codec": "vp8",
            },
            ensure_ascii=False,
        ),
        flush=True,
    )
    try:
        loop.run()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
