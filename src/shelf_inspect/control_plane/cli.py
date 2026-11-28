from __future__ import annotations

import argparse
import json
import os
import sys

from shelf_inspect.ops_agent.device_certs import CertificateManagerError, DeviceCertificateManager

from .client import ControlPlaneClient
from .server import ControlPlaneServer
from .store import ControlPlaneStore


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shelf-control-plane")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the control-plane HTTP service")
    serve.add_argument("--db", default="./data/control/control.sqlite3")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8090)
    serve.add_argument("--admin-token-env", default="SHELF_CONTROL_ADMIN_TOKEN")
    serve.add_argument("--release-public-key-env", default="SHELF_CONTROL_RELEASE_PUBLIC_KEY")
    serve.add_argument("--require-signed-releases", action="store_true")

    check = sub.add_parser("check-update", help="send heartbeat and check update assignment")
    check.add_argument("--url", required=True)
    check.add_argument("--token-env", default="SHELF_DEVICE_TOKEN")
    check.add_argument("--current-version", required=True)
    check.add_argument("--health-json", default="{}")

    cert = sub.add_parser("cert", help="manage offline device client certificates")
    cert_sub = cert.add_subparsers(dest="cert_command", required=True)
    init = cert_sub.add_parser("init-ca")
    init.add_argument("--state-dir", default="./data/pki")
    init.add_argument("--common-name", default="Shelf Device CA")
    init.add_argument("--days", type=int, default=3650)
    issue = cert_sub.add_parser("issue")
    issue.add_argument("--state-dir", default="./data/pki")
    issue.add_argument("--device-id", required=True)
    issue.add_argument("--days", type=int, default=365)
    revoke = cert_sub.add_parser("revoke")
    revoke.add_argument("--state-dir", default="./data/pki")
    revoke.add_argument("--device-id", required=True)
    revoke.add_argument("--reason", default="manual")
    status = cert_sub.add_parser("status")
    status.add_argument("--state-dir", default="./data/pki")
    status.add_argument("--device-id", required=True)
    list_parser = cert_sub.add_parser("list")
    list_parser.add_argument("--state-dir", default="./data/pki")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "serve":
        token = os.environ.get(args.admin_token_env, "")
        if not token:
            print(f"error: environment variable {args.admin_token_env} is required", file=sys.stderr)
            return 2
        public_key = os.environ.get(args.release_public_key_env) or None
        store = ControlPlaneStore(args.db)
        server = ControlPlaneServer(
            store=store,
            host=args.host,
            port=args.port,
            admin_token=token,
            release_public_key=public_key,
            require_signed_releases=args.require_signed_releases,
        )
        try:
            server.start()
            print(json.dumps({"control_plane": server.address}, ensure_ascii=False), flush=True)
            while True:
                try:
                    server._thread.join(timeout=1)  # type: ignore[union-attr]
                except KeyboardInterrupt:
                    break
        finally:
            server.stop()
            store.close()
        return 0
    if args.command == "check-update":
        token = os.environ.get(args.token_env, "")
        if not token:
            print(f"error: environment variable {args.token_env} is required", file=sys.stderr)
            return 2
        health = json.loads(args.health_json)
        client = ControlPlaneClient(args.url, token)
        print(
            json.dumps(
                client.check_update(args.current_version, health),
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    if args.command == "cert":
        manager = DeviceCertificateManager(args.state_dir)
        try:
            if args.cert_command == "init-ca":
                path = manager.init_ca(args.common_name, args.days)
                result = {"ok": True, "ca_cert": str(path)}
            elif args.cert_command == "issue":
                certificate = manager.issue(args.device_id, args.days)
                result = {
                    "ok": True,
                    "device_id": certificate.device_id,
                    "serial_number": certificate.serial_number,
                    "cert_path": str(certificate.cert_path),
                    "key_path": str(certificate.key_path),
                    "expires_at": certificate.expires_at,
                }
            elif args.cert_command == "revoke":
                serial = manager.revoke(args.device_id, args.reason)
                result = {
                    "ok": True,
                    "device_id": args.device_id,
                    "serial_number": serial,
                    "crl": str(manager.ca_dir / "crl.pem"),
                }
            elif args.cert_command == "status":
                status = manager.status(args.device_id)
                if status is None:
                    print(f"error: certificate not found: {args.device_id}", file=sys.stderr)
                    return 1
                result = {"ok": True, "certificate": status}
            else:
                result = {"ok": True, "items": manager.list_certificates()}
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        except CertificateManagerError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
