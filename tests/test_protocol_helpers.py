from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from agent import http
from agent.fixtures import ssh, tls
from agent.simulators import matrix


def test_http_preserves_auth_json_error_bodies_and_retries_dropped_connections():
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            requests.append((self.headers, self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(409)
            self.end_headers()
            self.wfile.write(b'{"error":"conflict"}')

        def do_GET(self):
            self.send_response(503)
            self.end_headers()

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert http.request(base, method="POST", json_body={"value": 1}, basic_auth=("u", "p")) == (409, b'{"error":"conflict"}')
        assert requests[0][0]["Authorization"] == "Basic dTpw"
        assert json.loads(requests[0][1]) == {"value": 1}
        assert http.probe(base)["status"] == 503
        with pytest.raises(ValueError):
            http.request(base, json_body={}, data=b"conflicting body")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(1)

        def close_without_response():
            with listener.accept()[0] as connection:
                connection.recv(4096)

        thread = threading.Thread(target=close_without_response, daemon=True)
        thread.start()
        assert http.request(f"http://127.0.0.1:{listener.getsockname()[1]}", timeout=5) == (0, b"")
        thread.join()


def test_element_configuration_is_generic_idempotent_and_browser_facing(tmp_path):
    path = matrix.ensure_element_config(tmp_path, "https://lab.example", server_name="example.test", brand="Example Lab")
    initial = path.stat().st_mtime_ns
    matrix.ensure_element_config(tmp_path, "https://lab.example", server_name="example.test", brand="Example Lab")
    assert path.stat().st_mtime_ns == initial
    config = json.loads(path.read_text())
    assert config["brand"] == "Example Lab"
    assert config["default_server_config"]["m.homeserver"]["base_url"] == "https://lab.example"
    assert config["disable_guests"] and config["disable_custom_urls"]


@pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="ssh-keygen required")
def test_ssh_fixture_reuses_private_identity_and_restores_missing_public_key(tmp_path):
    private, _ = ssh.ensure_test_keypair(tmp_path)
    public = (tmp_path / "id_ed25519.pub").read_text()
    assert ssh.ensure_test_keypair(tmp_path)[0] == private
    (tmp_path / "id_ed25519.pub").unlink()
    assert ssh.ensure_test_keypair(tmp_path)[0] == private
    assert (tmp_path / "id_ed25519.pub").read_text().split()[:2] == public.split()[:2]


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl required")
def test_tls_fixture_supports_consumer_dns_names_and_serves_the_exact_crl(tmp_path):
    certs = tls.generate_test_certificates(tmp_path, names=("smtp-fixture",), ip_addresses=(), crl_url="http://127.0.0.1/ca.crl")
    result = subprocess.run(["openssl", "verify", "-CAfile", str(certs.ca_cert), "-verify_hostname", "smtp-fixture", str(certs.server_cert)],
                            capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    server = tls.serve_crl(certs, bind="127.0.0.1")
    try:
        status, body = http.request(f"http://127.0.0.1:{server.server_port}/ca.crl")
        assert status == 200 and body == (tmp_path / "ca.der.crl").read_bytes()
    finally:
        server.shutdown()
        server.server_close()


def test_ca_bundle_keeps_system_trust_and_appends_only_the_supplied_ca(tmp_path, monkeypatch):
    ca = tmp_path / "ca.crt"
    ca.write_text("TEST CA")
    monkeypatch.setattr(tls.subprocess, "run", lambda *_, **__: subprocess.CompletedProcess([], 0, "SYSTEM CA", ""))
    path = tls.write_image_ca_bundle("example:dev", ca, tmp_path / "bundle.pem")
    assert path.read_text() == "SYSTEM CA\nTEST CA"


@pytest.mark.skipif(shutil.which("openssl") is None, reason="openssl required")
def test_cached_tls_preserves_valid_identity_and_repairs_missing_crls_or_changed_names(tmp_path):
    first = tls.ensure_test_certificates(tmp_path, names=("one-fixture",))
    original = first.ca_cert.read_bytes()
    assert tls.ensure_test_certificates(tmp_path, names=("one-fixture",)).ca_cert.read_bytes() == original
    (tmp_path / "ca.der.crl").unlink()
    repaired = tls.ensure_test_certificates(tmp_path, names=("one-fixture",)).ca_cert.read_bytes()
    assert repaired != original
    assert tls.ensure_test_certificates(tmp_path, names=("two-fixture",)).ca_cert.read_bytes() != repaired
