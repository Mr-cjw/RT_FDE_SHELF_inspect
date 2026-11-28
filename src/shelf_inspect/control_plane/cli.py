from __future__ import annotations

import argparse
import json
import logging
import os
import sys

from shelf_inspect.ops_agent.device_certs import CertificateManagerError, DeviceCertificateManager
from shelf_inspect.ops_agent.update_agent import DeviceUpdateAgent, UpdateAgentError

from .agent import UpdateAgentRunner
from .client import ControlPlaneClient
from .server import ControlPlaneServer
from .store import ControlPlaneStore


def _parse_named_identities(
    raw: str,
    role: str,
) -> dict[str, tuple[str, str, str | None]]:
    identities: dict[str, tuple[str, str, str | None]] = {}
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if ":" not in item:
            raise ValueError("named identities must use name[@group]:token format")
        principal, token = item.split(":", 1)
        name, _, group = principal.strip().partition("@")
        name, group, token = name.strip(), group.strip(), token.strip()
        if not name or not token:
            raise ValueError("named identities must use non-empty name[@group]:token values")
        identities[token] = (role, name, group or None)
    return identities


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="shelf-control-plane")
    sub = parser.add_subparsers(dest="command", required=True)

    serve = sub.add_parser("serve", help="run the control-plane HTTP service")
    serve.add_argument("--db", default="./data/control/control.sqlite3")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=8090)
    serve.add_argument("--admin-token-env", default="SHELF_CONTROL_ADMIN_TOKEN")
    serve.add_argument("--operator-token-env", default="SHELF_CONTROL_OPERATOR_TOKEN")
    serve.add_argument("--viewer-token-env", default="SHELF_CONTROL_VIEWER_TOKEN")
    serve.add_argument("--admin-identities-env", default="SHELF_CONTROL_ADMIN_IDENTITIES")
    serve.add_argument(
        "--operator-identities-env", default="SHELF_CONTROL_OPERATOR_IDENTITIES"
    )
    serve.add_argument(
        "--viewer-identities-env", default="SHELF_CONTROL_VIEWER_IDENTITIES"
    )
    serve.add_argument(
        "--required-approvals",
        type=int,
        default=None,
        help="default approvals required for operator-submitted releases",
    )
    serve.add_argument(
        "--approval-group-env", default="SHELF_CONTROL_APPROVAL_GROUP"
    )
    serve.add_argument("--approval-timeout-sec", type=int, default=None)
    serve.add_argument("--session-ttl-sec", type=int, default=None)
    serve.add_argument("--login-max-failures", type=int, default=None)
    serve.add_argument("--login-window-sec", type=int, default=None)
    serve.add_argument("--release-public-key-env", default="SHELF_CONTROL_RELEASE_PUBLIC_KEY")
    serve.add_argument("--require-signed-releases", action="store_true")

    check = sub.add_parser("check-update", help="send heartbeat and check update assignment")
    check.add_argument("--url", required=True)
    check.add_argument("--token-env", default="SHELF_DEVICE_TOKEN")
    check.add_argument("--current-version", required=True)
    check.add_argument("--health-json", default="{}")

    update = sub.add_parser("update-once", help="download, verify and activate one signed update")
    update.add_argument("--url", required=True)
    update.add_argument("--token-env", default="SHELF_DEVICE_TOKEN")
    update.add_argument("--current-version", required=True)
    update.add_argument("--public-key-env", default="SHELF_RELEASE_PUBLIC_KEY")
    update.add_argument("--state-dir", default="./data/updates")
    update.add_argument("--healthcheck-command", default="")
    update.add_argument("--rollback-command", default="")
    update.add_argument("--container-install-dir", default="")
    update.add_argument("--container-health-url", default="http://127.0.0.1:8080/readyz")
    update.add_argument("--download-token-env", default="")
    update.add_argument("--max-download-bytes", type=int, default=512 * 1024 * 1024)
    update.add_argument("--download-concurrency", type=int, default=4)
    update.add_argument(
        "--min-parallel-download-bytes", type=int, default=8 * 1024 * 1024
    )
    update.add_argument("--bandwidth-limit-bps", type=int, default=0)
    update.add_argument("--hook-timeout-sec", type=float, default=120.0)

    agent = sub.add_parser("agent", help="run periodic update checks and apply releases")
    agent.add_argument("--url", required=True)
    agent.add_argument("--token-env", default="SHELF_DEVICE_TOKEN")
    agent.add_argument("--current-version", default="0.0.0")
    agent.add_argument("--public-key-env", default="SHELF_RELEASE_PUBLIC_KEY")
    agent.add_argument("--state-dir", default="./data/updates")
    agent.add_argument("--healthcheck-command", default="")
    agent.add_argument("--rollback-command", default="")
    agent.add_argument("--container-install-dir", default="")
    agent.add_argument("--container-health-url", default="http://127.0.0.1:8080/readyz")
    agent.add_argument("--download-token-env", default="")
    agent.add_argument("--max-download-bytes", type=int, default=512 * 1024 * 1024)
    agent.add_argument("--download-concurrency", type=int, default=4)
    agent.add_argument(
        "--min-parallel-download-bytes", type=int, default=8 * 1024 * 1024
    )
    agent.add_argument("--bandwidth-limit-bps", type=int, default=0)
    agent.add_argument("--hook-timeout-sec", type=float, default=120.0)
    agent.add_argument("--interval-sec", type=float, default=60.0)
    agent.add_argument("--jitter-sec", type=float, default=5.0)
    agent.add_argument("--max-backoff-sec", type=float, default=900.0)
    agent.add_argument("--health-json", default='{"ready": true}')

    user = sub.add_parser("user", help="manage local control-plane users")
    user_sub = user.add_subparsers(dest="user_command", required=True)
    user_add = user_sub.add_parser("add")
    user_add.add_argument("--db", default="./data/control/control.sqlite3")
    user_add.add_argument("--username", required=True)
    user_add.add_argument("--role", choices=["admin", "operator", "viewer"], required=True)
    user_add.add_argument("--group", default=None)
    user_add.add_argument("--password-env", default="SHELF_USER_PASSWORD")
    user_list = user_sub.add_parser("list")
    user_list.add_argument("--db", default="./data/control/control.sqlite3")
    user_disable = user_sub.add_parser("disable")
    user_disable.add_argument("--db", default="./data/control/control.sqlite3")
    user_disable.add_argument("--username", required=True)
    user_reset = user_sub.add_parser("reset-password")
    user_reset.add_argument("--db", default="./data/control/control.sqlite3")
    user_reset.add_argument("--username", required=True)
    user_reset.add_argument("--password-env", default="SHELF_USER_PASSWORD")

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
        operator_token = os.environ.get(args.operator_token_env) or None
        viewer_token = os.environ.get(args.viewer_token_env) or None
        try:
            extra_identities: dict[str, tuple[str, str, str | None]] = {}
            extra_identities.update(
                _parse_named_identities(
                    os.environ.get(args.admin_identities_env, ""), "admin"
                )
            )
            extra_identities.update(
                _parse_named_identities(
                    os.environ.get(args.operator_identities_env, ""), "operator"
                )
            )
            extra_identities.update(
                _parse_named_identities(
                    os.environ.get(args.viewer_identities_env, ""), "viewer"
                )
            )
            required_approvals = args.required_approvals
            if required_approvals is None:
                required_approvals = int(
                    os.environ.get("SHELF_CONTROL_REQUIRED_APPROVALS", "1")
                )
            approval_group = os.environ.get(args.approval_group_env) or None
            approval_timeout_sec = args.approval_timeout_sec
            if approval_timeout_sec is None:
                approval_timeout_sec = int(
                    os.environ.get("SHELF_CONTROL_APPROVAL_TIMEOUT_SEC", "86400")
                )
            session_ttl_sec = args.session_ttl_sec
            if session_ttl_sec is None:
                session_ttl_sec = int(os.environ.get("SHELF_CONTROL_SESSION_TTL_SEC", "28800"))
            login_max_failures = args.login_max_failures
            if login_max_failures is None:
                login_max_failures = int(os.environ.get("SHELF_CONTROL_LOGIN_MAX_FAILURES", "5"))
            login_window_sec = args.login_window_sec
            if login_window_sec is None:
                login_window_sec = int(os.environ.get("SHELF_CONTROL_LOGIN_WINDOW_SEC", "300"))
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        store = ControlPlaneStore(args.db)
        server = ControlPlaneServer(
            store=store,
            host=args.host,
            port=args.port,
            admin_token=token,
            release_public_key=public_key,
            require_signed_releases=args.require_signed_releases,
            operator_token=operator_token,
            viewer_token=viewer_token,
            extra_identities=extra_identities,
            required_approvals_default=required_approvals,
            approval_group_default=approval_group,
            approval_timeout_sec=approval_timeout_sec,
            session_ttl_sec=session_ttl_sec,
            login_max_failures=login_max_failures,
            login_window_sec=login_window_sec,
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
    if args.command == "update-once":
        token = os.environ.get(args.token_env, "")
        public_key = os.environ.get(args.public_key_env, "")
        if not token:
            print(f"error: environment variable {args.token_env} is required", file=sys.stderr)
            return 2
        if not public_key:
            print(
                f"error: environment variable {args.public_key_env} is required",
                file=sys.stderr,
            )
            return 2
        client = ControlPlaneClient(args.url, token)
        try:
            response = client.check_update(args.current_version, {"ready": True})
            update = response.get("update")
            if not update:
                print(json.dumps({"status": "up_to_date", "device": response.get("device")}, ensure_ascii=False, indent=2))
                return 0
            download_token = (
                os.environ.get(args.download_token_env)
                if args.download_token_env
                else None
            )
            agent = DeviceUpdateAgent(
                state_dir=args.state_dir,
                public_key_path=public_key,
                max_download_bytes=args.max_download_bytes,
                download_token=download_token,
                hook_timeout_sec=args.hook_timeout_sec,
                download_concurrency=args.download_concurrency,
                min_parallel_download_bytes=args.min_parallel_download_bytes,
                bandwidth_limit_bytes_per_sec=args.bandwidth_limit_bps or None,
            )
            healthcheck_command: str | list[str] = args.healthcheck_command
            rollback_command: str | list[str] | None = args.rollback_command or None
            if args.container_install_dir:
                healthcheck_command = [
                    sys.executable,
                    "-m",
                    "shelf_inspect.ops_agent.container_hook",
                    "apply",
                    "--install-dir",
                    args.container_install_dir,
                    "--health-url",
                    args.container_health_url,
                    "--timeout-sec",
                    str(args.hook_timeout_sec),
                ]
                rollback_command = [
                    sys.executable,
                    "-m",
                    "shelf_inspect.ops_agent.container_hook",
                    "rollback",
                    "--install-dir",
                    args.container_install_dir,
                    "--health-url",
                    args.container_health_url,
                    "--timeout-sec",
                    str(args.hook_timeout_sec),
                ]
            if not healthcheck_command:
                print(
                    "error: --healthcheck-command or --container-install-dir is required",
                    file=sys.stderr,
                )
                return 2
            outcome = agent.apply(
                update,
                healthcheck_command=healthcheck_command,
                rollback_command=rollback_command,
            )
            client.heartbeat(outcome.version, {"update": "applied", "ready": True})
            print(
                json.dumps(
                    {
                        "status": outcome.status,
                        "version": outcome.version,
                        "previous_version": outcome.previous_version,
                        "release_dir": str(outcome.release_dir),
                    },
                    ensure_ascii=False,
                    indent=2,
                )
            )
            return 0
        except (UpdateAgentError, ValueError) as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    if args.command == "agent":
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
        )
        token = os.environ.get(args.token_env, "")
        public_key = os.environ.get(args.public_key_env, "")
        if not token or not public_key:
            print(
                f"error: environment variables {args.token_env} and "
                f"{args.public_key_env} are required",
                file=sys.stderr,
            )
            return 2
        health = json.loads(args.health_json)
        if not isinstance(health, dict):
            print("error: --health-json must be a JSON object", file=sys.stderr)
            return 2
        client = ControlPlaneClient(args.url, token)
        download_token = (
            os.environ.get(args.download_token_env) if args.download_token_env else None
        )
        updater = DeviceUpdateAgent(
            state_dir=args.state_dir,
            public_key_path=public_key,
            max_download_bytes=args.max_download_bytes,
            download_token=download_token,
            hook_timeout_sec=args.hook_timeout_sec,
            download_concurrency=args.download_concurrency,
            min_parallel_download_bytes=args.min_parallel_download_bytes,
            bandwidth_limit_bytes_per_sec=args.bandwidth_limit_bps or None,
        )
        healthcheck_command: str | list[str] = args.healthcheck_command
        rollback_command: str | list[str] | None = args.rollback_command or None
        if args.container_install_dir:
            healthcheck_command = [
                sys.executable,
                "-m",
                "shelf_inspect.ops_agent.container_hook",
                "apply",
                "--install-dir",
                args.container_install_dir,
                "--health-url",
                args.container_health_url,
                "--timeout-sec",
                str(args.hook_timeout_sec),
            ]
            rollback_command = [
                sys.executable,
                "-m",
                "shelf_inspect.ops_agent.container_hook",
                "rollback",
                "--install-dir",
                args.container_install_dir,
                "--health-url",
                args.container_health_url,
                "--timeout-sec",
                str(args.hook_timeout_sec),
            ]
        if not healthcheck_command:
            print(
                "error: --healthcheck-command or --container-install-dir is required",
                file=sys.stderr,
            )
            return 2
        runner = UpdateAgentRunner(
            client=client,
            updater=updater,
            current_version=args.current_version,
            healthcheck_command=healthcheck_command,
            rollback_command=rollback_command,
            health_provider=lambda: health,
            interval_sec=args.interval_sec,
            jitter_sec=args.jitter_sec,
            max_backoff_sec=args.max_backoff_sec,
        )
        try:
            runner.run_forever()
        except KeyboardInterrupt:
            return 0
        return 0
    if args.command == "user":
        store = ControlPlaneStore(args.db)
        try:
            if args.user_command == "add":
                password = os.environ.get(args.password_env, "")
                if not password:
                    print(
                        f"error: environment variable {args.password_env} is required",
                        file=sys.stderr,
                    )
                    return 2
                user = store.create_user(args.username, password, args.role, args.group)
                store.record_audit(
                    "admin", "local-cli", "user_created", "user", args.username
                )
                print(json.dumps({"ok": True, "user": user}, ensure_ascii=False, indent=2))
                return 0
            if args.user_command == "list":
                print(
                    json.dumps(
                        {"ok": True, "items": store.list_users()},
                        ensure_ascii=False,
                        indent=2,
                    )
                )
                return 0
            if args.user_command == "disable":
                if not store.disable_user(args.username):
                    print(f"error: user not found: {args.username}", file=sys.stderr)
                    return 1
                store.record_audit(
                    "admin", "local-cli", "user_disabled", "user", args.username
                )
                print(json.dumps({"ok": True, "disabled": args.username}))
                return 0
            if args.user_command == "reset-password":
                password = os.environ.get(args.password_env, "")
                if not password:
                    print(
                        f"error: environment variable {args.password_env} is required",
                        file=sys.stderr,
                    )
                    return 2
                if not store.reset_password(args.username, password):
                    print(f"error: user not found: {args.username}", file=sys.stderr)
                    return 1
                store.record_audit(
                    "admin", "local-cli", "user_password_reset", "user", args.username
                )
                print(json.dumps({"ok": True, "username": args.username}))
                return 0
        except ValueError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 2
        finally:
            store.close()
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
