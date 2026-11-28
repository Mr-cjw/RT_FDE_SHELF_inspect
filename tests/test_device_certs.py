from __future__ import annotations

from pathlib import Path

import pytest

from shelf_inspect.ops_agent.device_certs import DeviceCertificateManager


def test_device_certificate_issue_rotate_revoke_and_crl(tmp_path: Path) -> None:
    pytest.importorskip("cryptography")
    from cryptography import x509
    from cryptography.hazmat.primitives import serialization

    manager = DeviceCertificateManager(tmp_path)
    ca_path = manager.init_ca("Test Shelf CA")
    ca = x509.load_pem_x509_certificate(ca_path.read_bytes())
    assert ca.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value == "Test Shelf CA"
    assert (manager.ca_dir / "crl.pem").is_file()

    first = manager.issue("edge-001", days=30)
    first_cert = x509.load_pem_x509_certificate(first.cert_path.read_bytes())
    assert first_cert.subject.get_attributes_for_oid(x509.NameOID.COMMON_NAME)[0].value == "edge-001"
    assert first.key_path.stat().st_mode & 0o777 == 0o600
    first_key = serialization.load_pem_private_key(first.key_path.read_bytes(), password=None)
    assert (
        first_key.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        == first_cert.public_key().public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
    )
    assert manager.status("edge-001")["active"] is True

    second = manager.issue("edge-001", days=30)
    assert second.serial_number != first.serial_number
    crl = x509.load_pem_x509_crl((manager.ca_dir / "crl.pem").read_bytes())
    revoked_serials = {format(item.serial_number, "x") for item in crl}
    assert int(first.serial_number, 16) in {item.serial_number for item in crl}
    assert int(second.serial_number, 16) not in {item.serial_number for item in crl}
    assert first.serial_number in revoked_serials

    manager.revoke("edge-001", "test cleanup")
    status = manager.status("edge-001")
    assert status["active"] is False
    assert status["revoke_reason"] == "test cleanup"
    crl = x509.load_pem_x509_crl((manager.ca_dir / "crl.pem").read_bytes())
    assert {int(first.serial_number, 16), int(second.serial_number, 16)} <= {
        item.serial_number for item in crl
    }
