from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

CONTROL_SCHEMA_VERSION = 6


def now_ms() -> int:
    return int(time.time() * 1000)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class ControlPlaneStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(
            self.path,
            timeout=10.0,
            isolation_level=None,
            check_same_thread=False,
        )
        self._connection.row_factory = sqlite3.Row
        with self._lock:
            self._connection.execute("PRAGMA journal_mode=WAL")
            self._connection.execute("PRAGMA foreign_keys=ON")
            self._connection.execute("PRAGMA busy_timeout=10000")
            self._migrate()

    def _migrate(self) -> None:
        with self._connection:
            self._connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS control_schema_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS devices (
                    device_id TEXT PRIMARY KEY,
                    site_id TEXT NOT NULL,
                    name TEXT NOT NULL,
                    ring TEXT NOT NULL,
                    token_hash TEXT NOT NULL,
                    state TEXT NOT NULL,
                    current_version TEXT,
                    last_health_json TEXT,
                    last_seen_at_ms INTEGER,
                    created_at_ms INTEGER NOT NULL,
                    revoked_at_ms INTEGER
                );
                CREATE TABLE IF NOT EXISTS releases (
                    version TEXT PRIMARY KEY,
                    manifest_json TEXT NOT NULL,
                    download_url TEXT NOT NULL,
                    signature_verified INTEGER NOT NULL,
                    state TEXT NOT NULL DEFAULT 'approved',
                    submitted_by TEXT,
                    required_approvals INTEGER NOT NULL DEFAULT 1,
                    approval_group TEXT,
                    approval_deadline_ms INTEGER,
                    approved_at_ms INTEGER,
                    approved_by TEXT,
                    approval_note TEXT,
                    published_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS release_approvals (
                    release_version TEXT NOT NULL,
                    approver_id TEXT NOT NULL,
                    approver_group TEXT,
                    note TEXT,
                    approved_at_ms INTEGER NOT NULL,
                    PRIMARY KEY(release_version, approver_id),
                    FOREIGN KEY(release_version) REFERENCES releases(version)
                );
                CREATE TABLE IF NOT EXISTS rollouts (
                    rollout_id TEXT PRIMARY KEY,
                    release_version TEXT NOT NULL,
                    rings_json TEXT NOT NULL,
                    percentage INTEGER NOT NULL DEFAULT 100,
                    state TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL,
                    FOREIGN KEY(release_version) REFERENCES releases(version)
                );
                CREATE TABLE IF NOT EXISTS users (
                    user_id TEXT PRIMARY KEY,
                    username TEXT NOT NULL UNIQUE,
                    password_hash TEXT NOT NULL,
                    password_salt TEXT NOT NULL,
                    password_iterations INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    group_name TEXT,
                    active INTEGER NOT NULL DEFAULT 1,
                    created_at_ms INTEGER NOT NULL,
                    updated_at_ms INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS auth_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    created_at_ms INTEGER NOT NULL,
                    expires_at_ms INTEGER NOT NULL,
                    revoked_at_ms INTEGER,
                    remote_addr TEXT,
                    FOREIGN KEY(user_id) REFERENCES users(user_id)
                );
                CREATE INDEX IF NOT EXISTS idx_sessions_user
                    ON auth_sessions(user_id, expires_at_ms);
                CREATE TABLE IF NOT EXISTS audit_log (
                    audit_id TEXT PRIMARY KEY,
                    occurred_at_ms INTEGER NOT NULL,
                    actor_type TEXT NOT NULL,
                    actor_id TEXT NOT NULL,
                    action TEXT NOT NULL,
                    object_type TEXT NOT NULL,
                    object_id TEXT NOT NULL,
                    remote_addr TEXT,
                    details_json TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_audit_time
                    ON audit_log(occurred_at_ms);
                """
            )
            release_columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(releases)").fetchall()
            }
            release_migrations = {
                "state": "TEXT NOT NULL DEFAULT 'approved'",
                "submitted_by": "TEXT",
                "required_approvals": "INTEGER NOT NULL DEFAULT 1",
                "approval_group": "TEXT",
                "approval_deadline_ms": "INTEGER",
                "approved_at_ms": "INTEGER",
                "approved_by": "TEXT",
                "approval_note": "TEXT",
            }
            for column, definition in release_migrations.items():
                if column not in release_columns:
                    self._connection.execute(
                        f"ALTER TABLE releases ADD COLUMN {column} {definition}"
                    )
            approval_columns = {
                str(row["name"])
                for row in self._connection.execute(
                    "PRAGMA table_info(release_approvals)"
                ).fetchall()
            }
            if "approver_group" not in approval_columns:
                self._connection.execute(
                    "ALTER TABLE release_approvals ADD COLUMN approver_group TEXT"
                )
            rollout_columns = {
                str(row["name"])
                for row in self._connection.execute("PRAGMA table_info(rollouts)").fetchall()
            }
            if "percentage" not in rollout_columns:
                self._connection.execute(
                    "ALTER TABLE rollouts ADD COLUMN percentage INTEGER NOT NULL DEFAULT 100"
                )
            row = self._connection.execute(
                "SELECT value FROM control_schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            if row is None:
                self._connection.execute(
                    "INSERT INTO control_schema_meta(key, value) VALUES ('schema_version', ?)",
                    (str(CONTROL_SCHEMA_VERSION),),
                )
            elif int(row["value"]) > CONTROL_SCHEMA_VERSION:
                raise RuntimeError(
                    f"control-plane schema {row['value']} is newer than supported "
                    f"{CONTROL_SCHEMA_VERSION}"
                )
            else:
                self._connection.execute(
                    "UPDATE control_schema_meta SET value = ? WHERE key = 'schema_version'",
                    (str(CONTROL_SCHEMA_VERSION),),
                )

    def _user_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "user_id": row["user_id"],
            "username": row["username"],
            "role": row["role"],
            "group": row["group_name"],
            "active": bool(row["active"]),
            "created_at_ms": row["created_at_ms"],
            "updated_at_ms": row["updated_at_ms"],
        }

    def create_user(
        self,
        username: str,
        password: str,
        role: str,
        group: str | None = None,
    ) -> dict[str, Any]:
        username = username.strip()
        if not 3 <= len(username) <= 64:
            raise ValueError("username must be between 3 and 64 characters")
        if role not in {"admin", "operator", "viewer"}:
            raise ValueError("user role is invalid")
        if len(password) < 12:
            raise ValueError("password must contain at least 12 characters")
        iterations = 310_000
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
        timestamp = now_ms()
        user_id = str(uuid.uuid4())
        with self._lock, self._connection:
            try:
                self._connection.execute(
                    """
                    INSERT INTO users(
                        user_id, username, password_hash, password_salt,
                        password_iterations, role, group_name, active,
                        created_at_ms, updated_at_ms
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        user_id,
                        username,
                        digest.hex(),
                        salt.hex(),
                        iterations,
                        role,
                        group,
                        timestamp,
                        timestamp,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                raise ValueError(f"username already exists: {username}") from exc
        user = self.get_user(username)
        if user is None:
            raise RuntimeError("failed to create user")
        return user

    def get_user(self, username: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM users WHERE username = ?", (username,)
            ).fetchone()
        return self._user_dict(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM users ORDER BY username ASC"
            ).fetchall()
        return [self._user_dict(row) for row in rows]

    def authenticate_user(self, username: str, password: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM users WHERE username = ? AND active = 1", (username,)
            ).fetchone()
        if row is None:
            return None
        digest = hashlib.pbkdf2_hmac(
            "sha256",
            password.encode(),
            bytes.fromhex(row["password_salt"]),
            int(row["password_iterations"]),
        )
        if not hmac.compare_digest(digest.hex(), row["password_hash"]):
            return None
        return self._user_dict(row)

    def create_session(
        self,
        username: str,
        ttl_sec: int = 8 * 3600,
        remote_addr: str | None = None,
    ) -> tuple[str, dict[str, Any], int]:
        user = self.get_user(username)
        if user is None or not user["active"]:
            raise ValueError("user is not active")
        token = secrets.token_urlsafe(32)
        timestamp = now_ms()
        expires_at_ms = timestamp + ttl_sec * 1000
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO auth_sessions(
                    token_hash, user_id, created_at_ms, expires_at_ms, remote_addr
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (_token_hash(token), user["user_id"], timestamp, expires_at_ms, remote_addr),
            )
        return token, user, expires_at_ms

    def authenticate_session(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT u.*, s.expires_at_ms, s.revoked_at_ms
                FROM auth_sessions s
                JOIN users u ON u.user_id = s.user_id
                WHERE s.token_hash = ? AND u.active = 1
                """,
                (_token_hash(token),),
            ).fetchone()
        if row is None:
            return None
        if row["revoked_at_ms"] is not None or int(row["expires_at_ms"]) <= now_ms():
            return None
        return {
            "role": row["role"],
            "actor_id": row["username"],
            "group": row["group_name"] or "",
            "user_id": row["user_id"],
            "auth_type": "session",
        }

    def revoke_session(self, token: str) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE auth_sessions SET revoked_at_ms = ?
                WHERE token_hash = ? AND revoked_at_ms IS NULL
                """,
                (now_ms(), _token_hash(token)),
            )
            return cursor.rowcount == 1

    def disable_user(self, username: str) -> bool:
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE users SET active = 0, updated_at_ms = ? WHERE username = ?",
                (now_ms(), username),
            )
            if cursor.rowcount != 1:
                return False
            user = self.get_user(username)
            if user is None:
                return False
            self._connection.execute(
                "UPDATE auth_sessions SET revoked_at_ms = ? WHERE user_id = ? AND revoked_at_ms IS NULL",
                (now_ms(), user["user_id"]),
            )
        return True

    def reset_password(self, username: str, password: str) -> bool:
        if len(password) < 12:
            raise ValueError("password must contain at least 12 characters")
        salt = secrets.token_bytes(16)
        iterations = 310_000
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE users
                SET password_hash = ?, password_salt = ?,
                    password_iterations = ?, updated_at_ms = ?
                WHERE username = ?
                """,
                (digest.hex(), salt.hex(), iterations, now_ms(), username),
            )
            if cursor.rowcount != 1:
                return False
            user = self.get_user(username)
            if user is not None:
                self._connection.execute(
                    "UPDATE auth_sessions SET revoked_at_ms = ? WHERE user_id = ? AND revoked_at_ms IS NULL",
                    (now_ms(), user["user_id"]),
                )
        return True

    def prune_sessions(self, now: int | None = None) -> int:
        cutoff = now if now is not None else now_ms()
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "DELETE FROM auth_sessions WHERE expires_at_ms <= ? OR revoked_at_ms IS NOT NULL",
                (cutoff,),
            )
            return int(cursor.rowcount)

    def record_audit(
        self,
        actor_type: str,
        actor_id: str,
        action: str,
        object_type: str,
        object_id: str,
        remote_addr: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> str:
        audit_id = str(uuid.uuid4())
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO audit_log(
                    audit_id, occurred_at_ms, actor_type, actor_id, action,
                    object_type, object_id, remote_addr, details_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audit_id,
                    now_ms(),
                    actor_type,
                    actor_id,
                    action,
                    object_type,
                    object_id,
                    remote_addr,
                    json.dumps(details or {}, ensure_ascii=False),
                ),
            )
        return audit_id

    def register_device(
        self,
        device_id: str,
        site_id: str,
        name: str,
        ring: str,
        remote_addr: str | None = None,
        actor_id: str = "control-plane",
    ) -> tuple[str, dict[str, Any]]:
        if not device_id or not site_id or not ring:
            raise ValueError("device_id, site_id and ring are required")
        token = secrets.token_urlsafe(32)
        timestamp = now_ms()
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO devices(
                    device_id, site_id, name, ring, token_hash, state,
                    current_version, last_health_json, last_seen_at_ms,
                    created_at_ms, revoked_at_ms
                ) VALUES (?, ?, ?, ?, ?, 'active', NULL, NULL, NULL, ?, NULL)
                ON CONFLICT(device_id) DO UPDATE SET
                    site_id = excluded.site_id,
                    name = excluded.name,
                    ring = excluded.ring,
                    token_hash = excluded.token_hash,
                    state = 'active',
                    revoked_at_ms = NULL
                """,
                (device_id, site_id, name, ring, _token_hash(token), timestamp),
            )
            self._insert_audit_locked(
                "admin",
                actor_id,
                "device_registered",
                "device",
                device_id,
                remote_addr,
                {"site_id": site_id, "ring": ring, "token_rotated": True},
            )
        return token, self.get_device(device_id) or {}

    def _insert_audit_locked(
        self,
        actor_type: str,
        actor_id: str,
        action: str,
        object_type: str,
        object_id: str,
        remote_addr: str | None,
        details: dict[str, Any] | None,
    ) -> None:
        self._connection.execute(
            """
            INSERT INTO audit_log(
                audit_id, occurred_at_ms, actor_type, actor_id, action,
                object_type, object_id, remote_addr, details_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                str(uuid.uuid4()),
                now_ms(),
                actor_type,
                actor_id,
                action,
                object_type,
                object_id,
                remote_addr,
                json.dumps(details or {}, ensure_ascii=False),
            ),
        )

    def authenticate_device(self, token: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM devices
                WHERE token_hash = ? AND state = 'active' AND revoked_at_ms IS NULL
                """,
                (_token_hash(token),),
            ).fetchone()
        return self._device_dict(row) if row else None

    def _device_dict(self, row: sqlite3.Row) -> dict[str, Any]:
        return {
            "device_id": row["device_id"],
            "site_id": row["site_id"],
            "name": row["name"],
            "ring": row["ring"],
            "state": row["state"],
            "current_version": row["current_version"],
            "last_health": (
                json.loads(row["last_health_json"]) if row["last_health_json"] else None
            ),
            "last_seen_at_ms": row["last_seen_at_ms"],
            "created_at_ms": row["created_at_ms"],
            "revoked_at_ms": row["revoked_at_ms"],
        }

    def get_device(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
        return self._device_dict(row) if row else None

    def list_devices(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM devices ORDER BY created_at_ms DESC"
            ).fetchall()
        return [self._device_dict(row) for row in rows]

    def revoke_device(
        self,
        device_id: str,
        remote_addr: str | None = None,
        actor_id: str = "control-plane",
    ) -> bool:
        timestamp = now_ms()
        replacement_hash = _token_hash(secrets.token_urlsafe(32))
        with self._lock, self._connection:
            cursor = self._connection.execute(
                """
                UPDATE devices
                SET state = 'revoked', token_hash = ?, revoked_at_ms = ?
                WHERE device_id = ?
                """,
                (replacement_hash, timestamp, device_id),
            )
            if cursor.rowcount != 1:
                return False
            self._insert_audit_locked(
                "admin",
                actor_id,
                "device_revoked",
                "device",
                device_id,
                remote_addr,
                {},
            )
        return True

    def heartbeat(
        self,
        device_id: str,
        current_version: str | None,
        health: dict[str, Any] | None = None,
        remote_addr: str | None = None,
    ) -> dict[str, Any]:
        timestamp = now_ms()
        with self._lock, self._connection:
            previous = self._connection.execute(
                "SELECT current_version FROM devices WHERE device_id = ?", (device_id,)
            ).fetchone()
            if previous is None:
                raise ValueError(f"unknown device: {device_id}")
            self._connection.execute(
                """
                UPDATE devices
                SET last_seen_at_ms = ?, current_version = ?, last_health_json = ?
                WHERE device_id = ?
                """,
                (
                    timestamp,
                    current_version,
                    json.dumps(health, ensure_ascii=False) if health is not None else None,
                    device_id,
                ),
            )
            if previous["current_version"] != current_version:
                self._insert_audit_locked(
                    "device",
                    device_id,
                    "version_changed",
                    "device",
                    device_id,
                    remote_addr,
                    {"from": previous["current_version"], "to": current_version},
                )
        return self.get_device(device_id) or {}

    def add_release(
        self,
        version: str,
        manifest: dict[str, Any],
        download_url: str,
        signature_verified: bool,
        remote_addr: str | None = None,
        actor_id: str = "control-plane",
        state: str = "approved",
        approval_note: str | None = None,
        required_approvals: int = 1,
        approval_group: str | None = None,
        approval_deadline_ms: int | None = None,
    ) -> dict[str, Any]:
        if not version or not download_url:
            raise ValueError("version and download_url are required")
        if state not in {"pending_approval", "approved", "rejected"}:
            raise ValueError("release state is invalid")
        if not isinstance(required_approvals, int) or not 1 <= required_approvals <= 10:
            raise ValueError("required_approvals must be between 1 and 10")
        if not isinstance(manifest, dict) or manifest.get("version") not in {None, version}:
            raise ValueError("manifest.version must match release version")
        timestamp = now_ms()
        approved = state == "approved"
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO releases(
                    version, manifest_json, download_url, signature_verified,
                    state, submitted_by, required_approvals,
                    approval_group, approval_deadline_ms,
                    approved_at_ms, approved_by, approval_note, published_at_ms
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(version) DO UPDATE SET
                    manifest_json = excluded.manifest_json,
                    download_url = excluded.download_url,
                    signature_verified = excluded.signature_verified,
                    state = excluded.state,
                    submitted_by = excluded.submitted_by,
                    required_approvals = excluded.required_approvals,
                    approval_group = excluded.approval_group,
                    approval_deadline_ms = excluded.approval_deadline_ms,
                    approved_at_ms = excluded.approved_at_ms,
                    approved_by = excluded.approved_by,
                    approval_note = excluded.approval_note,
                    published_at_ms = excluded.published_at_ms
                """,
                (
                    version,
                    json.dumps(manifest, ensure_ascii=False),
                    download_url,
                    int(signature_verified),
                    state,
                    actor_id,
                    required_approvals,
                    approval_group,
                    approval_deadline_ms,
                    timestamp if approved else None,
                    actor_id if approved else None,
                    approval_note,
                    timestamp,
                ),
            )
            self._connection.execute(
                "DELETE FROM release_approvals WHERE release_version = ?", (version,)
            )
            self._insert_audit_locked(
                "admin",
                actor_id,
                "release_published" if approved else "release_submitted",
                "release",
                version,
                remote_addr,
                {"signature_verified": signature_verified, "state": state},
            )
        return self.get_release(version) or {}

    def get_release(self, version: str) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                "SELECT * FROM releases WHERE version = ?", (version,)
            ).fetchone()
        if row is None:
            return None
        return {
            "version": row["version"],
            "manifest": json.loads(row["manifest_json"]),
            "download_url": row["download_url"],
            "signature_verified": bool(row["signature_verified"]),
            "state": row["state"],
            "submitted_by": row["submitted_by"],
            "required_approvals": int(row["required_approvals"]),
            "approval_group": row["approval_group"],
            "approval_deadline_ms": row["approval_deadline_ms"],
            "approval_expired": bool(
                row["state"] == "pending_approval"
                and row["approval_deadline_ms"] is not None
                and now_ms() > int(row["approval_deadline_ms"])
            ),
            "approved_at_ms": row["approved_at_ms"],
            "approved_by": row["approved_by"],
            "approval_note": row["approval_note"],
            "published_at_ms": row["published_at_ms"],
            "approvals": self._release_approvals(str(row["version"])),
        }

    def _release_approvals(self, version: str) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                """
                SELECT * FROM release_approvals
                WHERE release_version = ?
                ORDER BY approved_at_ms ASC
                """,
                (version,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_releases(self) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT version FROM releases ORDER BY published_at_ms DESC"
            ).fetchall()
        return [release for row in rows if (release := self.get_release(row["version"]))]

    def approve_release(
        self,
        version: str,
        actor_id: str,
        actor_group: str | None = None,
        note: str | None = None,
        remote_addr: str | None = None,
    ) -> dict[str, Any]:
        timestamp = now_ms()
        with self._lock, self._connection:
            row = self._connection.execute(
                """
                SELECT state, required_approvals, approval_group, approval_deadline_ms
                FROM releases WHERE version = ?
                """,
                (version,),
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown release: {version}")
            if row["state"] != "pending_approval":
                raise ValueError(f"release is not pending approval: {version}")
            if row["approval_group"] and actor_group != row["approval_group"]:
                raise PermissionError(
                    f"approver group {actor_group!r} is not allowed for release {version}"
                )
            if row["approval_deadline_ms"] is not None and timestamp > int(
                row["approval_deadline_ms"]
            ):
                self._connection.execute(
                    "UPDATE releases SET state = 'expired' WHERE version = ?", (version,)
                )
                self._insert_audit_locked(
                    "admin",
                    actor_id,
                    "release_expired",
                    "release",
                    version,
                    remote_addr,
                    {"deadline_ms": row["approval_deadline_ms"]},
                )
                raise ValueError(f"release approval deadline expired: {version}")
            self._connection.execute(
                """
                INSERT OR IGNORE INTO release_approvals(
                    release_version, approver_id, approver_group, note, approved_at_ms
                ) VALUES (?, ?, ?, ?, ?)
                """,
                (version, actor_id, actor_group, note, timestamp),
            )
            count = self._connection.execute(
                "SELECT COUNT(*) AS n FROM release_approvals WHERE release_version = ?",
                (version,),
            ).fetchone()["n"]
            required = int(row["required_approvals"])
            if int(count) >= required:
                self._connection.execute(
                    """
                    UPDATE releases
                    SET state = 'approved', approved_at_ms = ?,
                        approved_by = ?, approval_note = ?
                    WHERE version = ?
                    """,
                    (timestamp, actor_id, note, version),
                )
                action = "release_approved"
            else:
                action = "release_approval_recorded"
            self._insert_audit_locked(
                "admin",
                actor_id,
                action,
                "release",
                version,
                remote_addr,
                {
                    "note": note,
                    "approvals": int(count),
                    "required": required,
                    "approver_group": actor_group,
                },
            )
        return self.get_release(version) or {}

    def reject_release(
        self,
        version: str,
        actor_id: str,
        actor_group: str | None = None,
        note: str | None = None,
        remote_addr: str | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT state, approval_group FROM releases WHERE version = ?", (version,)
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown release: {version}")
            if row["state"] != "pending_approval":
                raise ValueError(f"release is not pending approval: {version}")
            if row["approval_group"] and actor_group != row["approval_group"]:
                raise PermissionError(
                    f"approver group {actor_group!r} is not allowed for release {version}"
                )
            self._connection.execute(
                """
                UPDATE releases
                SET state = 'rejected', approved_at_ms = NULL,
                    approved_by = NULL, approval_note = ?
                WHERE version = ?
                """,
                (note, version),
            )
            self._insert_audit_locked(
                "admin",
                actor_id,
                "release_rejected",
                "release",
                version,
                remote_addr,
                {"note": note, "approver_group": actor_group},
            )
        return self.get_release(version) or {}

    def withdraw_release(
        self,
        version: str,
        actor_id: str,
        allow_any: bool = False,
        remote_addr: str | None = None,
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT state, submitted_by FROM releases WHERE version = ?", (version,)
            ).fetchone()
            if row is None:
                raise ValueError(f"unknown release: {version}")
            if row["state"] != "pending_approval":
                raise ValueError(f"release is not pending approval: {version}")
            if not allow_any and row["submitted_by"] != actor_id:
                raise PermissionError("only the submitter or an admin can withdraw this release")
            self._connection.execute(
                "UPDATE releases SET state = 'withdrawn' WHERE version = ?", (version,)
            )
            self._insert_audit_locked(
                "admin",
                actor_id,
                "release_withdrawn",
                "release",
                version,
                remote_addr,
                {},
            )
        return self.get_release(version) or {}

    def create_rollout(
        self,
        release_version: str,
        rings: list[str],
        percentage: int = 100,
        remote_addr: str | None = None,
        actor_id: str = "control-plane",
    ) -> dict[str, Any]:
        if not rings or not all(isinstance(ring, str) and ring for ring in rings):
            raise ValueError("rings must be a non-empty string list")
        if not isinstance(percentage, int) or not 0 <= percentage <= 100:
            raise ValueError("percentage must be between 0 and 100")
        release = self.get_release(release_version)
        if release is None:
            raise ValueError(f"unknown release: {release_version}")
        if release["state"] != "approved":
            raise ValueError(f"release is not approved: {release_version}")
        timestamp = now_ms()
        rollout_id = str(uuid.uuid4())
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE rollouts SET state = 'superseded', updated_at_ms = ? WHERE state = 'active'",
                (timestamp,),
            )
            self._connection.execute(
                """
                INSERT INTO rollouts(
                    rollout_id, release_version, rings_json, percentage,
                    state, created_at_ms, updated_at_ms
                ) VALUES (?, ?, ?, ?, 'active', ?, ?)
                """,
                (
                    rollout_id,
                    release_version,
                    json.dumps(sorted(set(rings))),
                    percentage,
                    timestamp,
                    timestamp,
                ),
            )
            self._insert_audit_locked(
                "admin",
                actor_id,
                "rollout_created",
                "rollout",
                rollout_id,
                remote_addr,
                {
                    "release_version": release_version,
                    "rings": rings,
                    "percentage": percentage,
                },
            )
        return {
            "rollout_id": rollout_id,
            "release_version": release_version,
            "rings": sorted(set(rings)),
            "percentage": percentage,
            "state": "active",
            "created_at_ms": timestamp,
            "updated_at_ms": timestamp,
        }

    def list_rollouts(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM rollouts ORDER BY created_at_ms DESC LIMIT ?", (limit,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["rings"] = json.loads(item.pop("rings_json"))
            item["percentage"] = int(item["percentage"])
            result.append(item)
        return result

    def get_update(self, device: dict[str, Any]) -> dict[str, Any] | None:
        with self._lock:
            row = self._connection.execute(
                """
                SELECT * FROM rollouts
                WHERE state = 'active'
                ORDER BY created_at_ms DESC
                LIMIT 1
                """
            ).fetchone()
        if row is None:
            return None
        rings = json.loads(row["rings_json"])
        if device["ring"] not in rings:
            return None
        percentage = int(row["percentage"])
        bucket = int(
            hashlib.sha256(
                f"{row['rollout_id']}:{device['device_id']}".encode()
            ).hexdigest()[:8],
            16,
        ) % 100
        if bucket >= percentage:
            return None
        if device.get("current_version") == row["release_version"]:
            return None
        release = self.get_release(row["release_version"])
        if release is None or release["state"] != "approved":
            return None
        return {
            "rollout_id": row["rollout_id"],
            "release_version": row["release_version"],
            "download_url": release["download_url"],
            "manifest": release["manifest"],
            "signature_verified": release["signature_verified"],
            "rollout_percentage": percentage,
            "device_bucket": bucket,
        }

    def list_audit(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self._connection.execute(
                "SELECT * FROM audit_log ORDER BY occurred_at_ms DESC LIMIT ?", (limit,)
            ).fetchall()
        result = []
        for row in rows:
            item = dict(row)
            item["details"] = json.loads(item.pop("details_json"))
            result.append(item)
        return result

    def health(self) -> dict[str, Any]:
        with self._lock:
            devices = self._connection.execute("SELECT COUNT(*) AS n FROM devices").fetchone()["n"]
            releases = self._connection.execute("SELECT COUNT(*) AS n FROM releases").fetchone()["n"]
            active = self._connection.execute(
                "SELECT COUNT(*) AS n FROM rollouts WHERE state = 'active'"
            ).fetchone()["n"]
        return {
            "devices": int(devices),
            "releases": int(releases),
            "active_rollouts": int(active),
            "schema_version": CONTROL_SCHEMA_VERSION,
        }

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    def __enter__(self) -> ControlPlaneStore:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
