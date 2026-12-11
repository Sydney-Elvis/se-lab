"""Tier A throwaway TLS material, revocation serving and container trust bundles."""

from __future__ import annotations

import subprocess
import json
import ssl
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any


class CertificateFixtureError(RuntimeError):
    pass


@dataclass(frozen=True)
class TestCertificates:
    directory: Path

    @property
    def ca_cert(self) -> Path:
        return self.directory / "ca.crt"

    @property
    def server_cert(self) -> Path:
        return self.directory / "server.crt"

    @property
    def server_key(self) -> Path:
        return self.directory / "server.key"

    @property
    def untrusted_cert(self) -> Path:
        return self.directory / "untrusted.crt"

    @property
    def untrusted_key(self) -> Path:
        return self.directory / "untrusted.key"


def _openssl(*args: str, cwd: Path) -> None:
    result = subprocess.run(["openssl", *args], cwd=cwd, capture_output=True, text=True)
    if result.returncode != 0:
        raise CertificateFixtureError(f"openssl {' '.join(args[:2])} failed: {result.stderr.strip()}")


def generate_test_certificates(
    directory: Path,
    names: tuple[str, ...] = ("localhost",),
    crl_url: str | None = None,
    *, ip_addresses: tuple[str, ...] = ("127.0.0.1",),
    validity_days: int = 30, ca_label: str = "Lab Fixture CA",
) -> TestCertificates:
    """Fresh disposable CA/server/untrusted certificates and CRL; never reuse expired files.

    The issuer name is unique per generation to isolate persistent CRL caches.
    Consumers own names, trust mounts, validity and whether a CRL endpoint is published.
    """
    if not names and not ip_addresses:
        raise ValueError("At least one DNS name or IP address is required.")
    if validity_days < 1:
        raise ValueError("Certificate validity must be at least one day.")
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "tls-settings.json").unlink(missing_ok=True)
    certs = TestCertificates(directory)

    # A real v3 CA (basicConstraints CA:TRUE, keyCertSign): .NET refuses a v1 or constraint-less issuer even when it is trusted.
    (directory / "ca.ext").write_text("basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,cRLSign\nsubjectKeyIdentifier=hash\n")
    _openssl("genrsa", "-out", "ca.key", "2048", cwd=directory)
    # .NET's Linux CRL cache keys include the issuer name and URL, so a fresh CA needs a fresh issuer name too.
    ca_subject = f"/CN={ca_label} {uuid.uuid4().hex}"
    _openssl("req", "-new", "-key", "ca.key", "-subj", ca_subject, "-out", "ca.csr", cwd=directory)
    _openssl("x509", "-req", "-in", "ca.csr", "-signkey", "ca.key", "-sha256", "-days", str(validity_days), "-extfile", "ca.ext", "-out", "ca.crt", cwd=directory)

    # Minimal `openssl ca` database so the CA can sign with a CRL distribution point and publish a CRL.
    (directory / "index.txt").write_text("")
    (directory / "serial").write_text("1000\n")
    (directory / "crlnumber").write_text("01\n")
    (directory / "ca.cnf").write_text(
        "[ca]\ndefault_ca=CA_default\n[CA_default]\ndir=.\ndatabase=./index.txt\nnew_certs_dir=.\nserial=./serial\ncrlnumber=./crlnumber\n"
        f"certificate=./ca.crt\nprivate_key=./ca.key\ndefault_md=sha256\ndefault_days={validity_days}\ndefault_crl_days={validity_days}\npolicy=policy_any\n"
        "[policy_any]\ncommonName=supplied\n")

    san = ",".join([*(f"DNS:{name}" for name in names), *(f"IP:{address}" for address in ip_addresses)])
    (directory / "san.cnf").write_text(
        f"subjectAltName={san}\nbasicConstraints=CA:FALSE\nkeyUsage=digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n"
        "subjectKeyIdentifier=hash\nauthorityKeyIdentifier=keyid\n"
        + (f"crlDistributionPoints=URI:{crl_url}\n" if crl_url else ""))
    _openssl("genrsa", "-out", "server.key", "2048", cwd=directory)
    _openssl("req", "-new", "-key", "server.key", "-subj", f"/CN={names[0] if names else ip_addresses[0]}", "-out", "server.csr", cwd=directory)
    _openssl("ca", "-batch", "-config", "ca.cnf", "-in", "server.csr", "-out", "server.crt", "-extfile", "san.cnf", "-notext", cwd=directory)
    _openssl("ca", "-config", "ca.cnf", "-gencrl", "-out", "ca.pem.crl", cwd=directory)
    _openssl("crl", "-in", "ca.pem.crl", "-outform", "DER", "-out", "ca.der.crl", cwd=directory)

    _openssl("genrsa", "-out", "untrusted.key", "2048", cwd=directory)
    _openssl("req", "-new", "-key", "untrusted.key", "-subj", f"/CN={names[0] if names else ip_addresses[0]}", "-out", "untrusted.csr", cwd=directory)
    _openssl("x509", "-req", "-in", "untrusted.csr", "-signkey", "untrusted.key", "-out", "untrusted.crt", "-days", str(validity_days), "-sha256", "-extfile", "san.cnf", cwd=directory)
    (directory / "tls-settings.json").write_text(json.dumps({
        "names": list(names), "ip_addresses": list(ip_addresses), "crl_url": crl_url,
        "validity_days": validity_days, "ca_label": ca_label,
    }), encoding="utf-8")
    for path in directory.iterdir():
        if path.is_file():
            path.chmod(0o644)  # read by container users; lab-only material
    return certs


def ensure_test_certificates(
    directory: Path, names: tuple[str, ...] = ("localhost",), crl_url: str | None = None,
    *, ip_addresses: tuple[str, ...] = ("127.0.0.1",), validity_days: int = 30, ca_label: str = "Lab Fixture CA",
) -> TestCertificates:
    """Keep a valid matching fixture identity; replace incomplete, expired or changed material.

    Consumers reusing running services can retain their trusted identity until it
    needs renewal. A one-day margin keeps a long suite clear of expiry boundaries.
    """
    expected = {"names": list(names), "ip_addresses": list(ip_addresses), "crl_url": crl_url,
                "validity_days": validity_days, "ca_label": ca_label}
    certs = TestCertificates(directory)
    try:
        if json.loads((directory / "tls-settings.json").read_text(encoding="utf-8")) == expected:
            _openssl("verify", "-CAfile", "ca.crt", "-CRLfile", "ca.der.crl", "-crl_check",
                     "-attime", str(int(time.time()) + 86400), "server.crt", cwd=directory)
            _openssl("x509", "-in", "untrusted.crt", "-checkend", "86400", "-noout", cwd=directory)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(certs.server_cert, certs.server_key)
            context.load_cert_chain(certs.untrusted_cert, certs.untrusted_key)
            return certs
    except (OSError, ValueError, CertificateFixtureError):
        pass
    return generate_test_certificates(directory, names, crl_url, ip_addresses=ip_addresses,
                                      validity_days=validity_days, ca_label=ca_label)


def serve_crl(certs: TestCertificates, *, bind: str = "0.0.0.0", port: int = 0) -> Any:
    """Serve the generated CRL. The caller owns shutdown() and server_close()."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    crl = (certs.directory / "ca.der.crl").read_bytes()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/pkix-crl")
            self.send_header("Content-Length", str(len(crl)))
            self.end_headers()
            self.wfile.write(crl)

        def log_message(self, *_: Any) -> None:
            pass

    server = ThreadingHTTPServer((bind, port), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def write_image_ca_bundle(image: str, ca_certificate: Path, destination: Path) -> Path:
    """Extend the image's own trust store with one disposable CA, preserving public trust."""
    result = subprocess.run(
        ["docker", "run", "--rm", "--entrypoint", "cat", image, "/etc/ssl/certs/ca-certificates.crt"],
        check=True, capture_output=True, text=True,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(result.stdout + "\n" + ca_certificate.read_text(encoding="utf-8"), encoding="utf-8")
    return destination
