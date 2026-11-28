from __future__ import annotations

import json
import re
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID


class CertificateManagerError(RuntimeError):
    pass


@dataclass(frozen=True)
class IssuedCertificate:
    device_id: str
    serial_number: str
    cert_path: Path
    key_path: Path
    issued_at: str
    expires_at: str


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _safe_name(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", value).strip("._")
    if not safe:
        raise CertificateManagerError("device_id does not contain safe filename characters")
    return safe[:100]


class DeviceCertificateManager:
    """Offline X.509 client-certificate lifecycle manager.

    The generated CA and device keys are private operational material. They
    must never be committed to Git or shipped in a public release image.
    """

    def __init__(self, state_dir: str | Path) -> None:
        self.root = Path(state_dir).resolve()
        self.ca_dir = self.root / "ca"
        self.devices_dir = self.root / "devices"
        self.registry_path = self.root / "registry.json"
        self._lock = threading.RLock()

    def _load_registry(self) -> dict[str, Any]:
        if not self.registry_path.is_file():
            return {"devices": {}, "revoked_serials": []}
        try:
            data = json.loads(self.registry_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CertificateManagerError("device certificate registry is invalid JSON") from exc
        if not isinstance(data, dict) or not isinstance(data.get("devices"), dict):
            raise CertificateManagerError("device certificate registry has an invalid shape")
        data.setdefault("revoked_serials", [])
        if not isinstance(data["revoked_serials"], list):
            raise CertificateManagerError("device certificate registry revoked list is invalid")
        return data

    def _save_registry(self, registry: dict[str, Any]) -> None:
        self.registry_path.write_text(
            json.dumps(registry, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        self.registry_path.chmod(0o600)

    def _ensure_ca(self) -> tuple[Any, Any]:
        key_path = self.ca_dir / "ca.key"
        cert_path = self.ca_dir / "ca.crt"
        if not key_path.is_file() or not cert_path.is_file():
            raise CertificateManagerError(
                "CA is not initialized; run 'cert init-ca' first"
            )
        key = serialization.load_pem_private_key(key_path.read_bytes(), password=None)
        cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
        return key, cert

    def init_ca(self, common_name: str = "Shelf Device CA", days: int = 3650) -> Path:
        with self._lock:
            self.ca_dir.mkdir(parents=True, exist_ok=True)
            key_path = self.ca_dir / "ca.key"
            cert_path = self.ca_dir / "ca.crt"
            if key_path.exists() or cert_path.exists():
                raise CertificateManagerError("CA already exists")
            key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            now = _utc_now()
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])
            cert = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(subject)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(days=days))
                .add_extension(x509.BasicConstraints(ca=True, path_length=0), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True,
                        content_commitment=False,
                        key_encipherment=False,
                        data_encipherment=False,
                        key_agreement=False,
                        key_cert_sign=True,
                        crl_sign=True,
                        encipher_only=False,
                        decipher_only=False,
                    ),
                    critical=True,
                )
                .sign(key, hashes.SHA256())
            )
            key_path.write_bytes(
                key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )
            key_path.chmod(0o600)
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            cert_path.chmod(0o644)
            if not self.registry_path.exists():
                self._save_registry({"devices": {}, "revoked_serials": []})
                self.registry_path.chmod(0o600)
            self._write_crl(key, cert, self._load_registry())
            return cert_path

    def issue(self, device_id: str, days: int = 365) -> IssuedCertificate:
        with self._lock:
            ca_key, ca_cert = self._ensure_ca()
            registry = self._load_registry()
            safe = _safe_name(device_id)
            device_dir = self.devices_dir / safe
            device_dir.mkdir(parents=True, exist_ok=True)
            key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
            now = _utc_now()
            subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, device_id)])
            cert = (
                x509.CertificateBuilder()
                .subject_name(subject)
                .issuer_name(ca_cert.subject)
                .public_key(key.public_key())
                .serial_number(x509.random_serial_number())
                .not_valid_before(now - timedelta(minutes=1))
                .not_valid_after(now + timedelta(days=days))
                .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
                .add_extension(
                    x509.KeyUsage(
                        digital_signature=True,
                        content_commitment=False,
                        key_encipherment=True,
                        data_encipherment=False,
                        key_agreement=False,
                        key_cert_sign=False,
                        crl_sign=False,
                        encipher_only=False,
                        decipher_only=False,
                    ),
                    critical=True,
                )
                .add_extension(
                    x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]),
                    critical=False,
                )
                .sign(ca_key, hashes.SHA256())
            )
            cert_path = device_dir / "client.crt"
            key_path = device_dir / "client.key"
            key_path.write_bytes(
                key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption(),
                )
            )
            key_path.chmod(0o600)
            cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
            cert_path.chmod(0o644)
            serial = format(cert.serial_number, "x")
            previous = registry["devices"].get(device_id)
            if previous and previous.get("serial_number"):
                self._append_revoked_serial(
                    registry,
                    device_id=device_id,
                    serial_number=str(previous["serial_number"]),
                    revoked_at=now.isoformat(),
                    reason="rotated",
                )
            registry["devices"][device_id] = {
                "serial_number": serial,
                "cert_path": str(cert_path),
                "key_path": str(key_path),
                "issued_at": now.isoformat(),
                "expires_at": (now + timedelta(days=days)).isoformat(),
                "revoked_at": None,
                "revoke_reason": None,
            }
            self._save_registry(registry)
            self._write_crl(ca_key, ca_cert, registry)
            return IssuedCertificate(
                device_id=device_id,
                serial_number=serial,
                cert_path=cert_path,
                key_path=key_path,
                issued_at=now.isoformat(),
                expires_at=(now + timedelta(days=days)).isoformat(),
            )

    def revoke(self, device_id: str, reason: str = "manual") -> str:
        with self._lock:
            ca_key, ca_cert = self._ensure_ca()
            registry = self._load_registry()
            entry = registry["devices"].get(device_id)
            if not entry:
                raise CertificateManagerError(f"device certificate not found: {device_id}")
            if entry.get("revoked_at"):
                return str(entry["serial_number"])
            revoked_at = _utc_now().isoformat()
            entry["revoked_at"] = revoked_at
            entry["revoke_reason"] = reason
            self._append_revoked_serial(
                registry,
                device_id=device_id,
                serial_number=str(entry["serial_number"]),
                revoked_at=revoked_at,
                reason=reason,
            )
            self._save_registry(registry)
            self._write_crl(ca_key, ca_cert, registry)
            return str(entry["serial_number"])

    def _append_revoked_serial(
        self,
        registry: dict[str, Any],
        device_id: str,
        serial_number: str,
        revoked_at: str,
        reason: str,
    ) -> None:
        revoked = registry.setdefault("revoked_serials", [])
        if any(item.get("serial_number") == serial_number for item in revoked):
            return
        revoked.append(
            {
                "device_id": device_id,
                "serial_number": serial_number,
                "revoked_at": revoked_at,
                "reason": reason,
            }
        )

    def _write_crl(self, ca_key: Any, ca_cert: Any, registry: dict[str, Any]) -> Path:
        now = _utc_now()
        builder = x509.CertificateRevocationListBuilder()
        builder = builder.issuer_name(ca_cert.subject)
        builder = builder.last_update(now)
        builder = builder.next_update(now + timedelta(days=30))
        revoked_entries = list(registry.get("revoked_serials", []))
        for entry in registry["devices"].values():
            if entry.get("revoked_at") and entry.get("serial_number"):
                revoked_entries.append(
                    {
                        "serial_number": entry["serial_number"],
                        "revoked_at": entry["revoked_at"],
                    }
                )
        seen: set[str] = set()
        for entry in revoked_entries:
            serial_number = str(entry["serial_number"])
            if serial_number in seen:
                continue
            seen.add(serial_number)
            revoked_at = datetime.fromisoformat(str(entry["revoked_at"]))
            revoked = (
                x509.RevokedCertificateBuilder()
                .serial_number(int(serial_number, 16))
                .revocation_date(revoked_at)
                .build()
            )
            builder = builder.add_revoked_certificate(revoked)
        crl = builder.sign(ca_key, hashes.SHA256())
        path = self.ca_dir / "crl.pem"
        path.write_bytes(crl.public_bytes(serialization.Encoding.PEM))
        path.chmod(0o644)
        return path

    def status(self, device_id: str) -> dict[str, Any] | None:
        with self._lock:
            entry = self._load_registry()["devices"].get(device_id)
            if entry is None:
                return None
            result = dict(entry)
            result.pop("key_path", None)
            cert_path = Path(str(entry["cert_path"]))
            if cert_path.is_file():
                cert = x509.load_pem_x509_certificate(cert_path.read_bytes())
                result["not_valid_after"] = cert.not_valid_after_utc.isoformat()
                result["expired"] = cert.not_valid_after_utc <= _utc_now()
            else:
                result["expired"] = True
            result["active"] = not result["expired"] and not bool(entry.get("revoked_at"))
            return result

    def list_certificates(self) -> list[dict[str, Any]]:
        with self._lock:
            device_ids = list(self._load_registry()["devices"])
        return [status for device_id in device_ids if (status := self.status(device_id))]


__all__ = [
    "CertificateManagerError",
    "DeviceCertificateManager",
    "IssuedCertificate",
]
