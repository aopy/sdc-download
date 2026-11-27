import hashlib
import ipaddress
import json
import os
import ssl
import subprocess
import sys
import threading
import time
import zlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID

from sdc_download.manifest import Entry
from sdc_download.transfer import Downloader

BODY = b"CTAO-FITS-fixture\x00" * 200000
DOWNLOAD_PATH = "/api/v1/downloads/" + "a" * 32 + "/files/"
CANONICAL_PATH = "/v1/downloads/download-ABC/files/"


@pytest.fixture
def storage(tmp_path):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    certificate = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(datetime.now(UTC) - timedelta(days=1))
        .not_valid_after(datetime.now(UTC) + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName(
                [x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]
            ),
            critical=False,
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .sign(key, hashes.SHA256())
    )
    cert = tmp_path / "ca.pem"
    cert.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    private = tmp_path / "key.pem"
    private.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    seen, active = [], [0, 0]
    wants, grants, manifests = [], [], []
    digest = f"{zlib.adler32(BODY):08x}"
    reset = [0]
    guard = threading.Lock()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def send_json(self, value):
            body = json.dumps(value).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):
            from urllib.parse import parse_qs

            data = parse_qs(
                self.rfile.read(int(self.headers["Content-Length"])).decode()
            )
            if self.path == "/devicecode":
                self.send_json(
                    {
                        "verification_uri": base + "/device",
                        "user_code": "TEST",
                        "device_code": "device",
                        "interval": 1,
                        "expires_in": 60,
                    }
                )
                return
            grants.append(data)
            self.send_json(
                {
                    "access_token": "GATEWAY-SECRET",
                    "token_type": "Bearer",
                    "expires_in": 300,
                    "refresh_token": "rotated-" + str(len(grants)),
                }
            )

        def do_GET(self):
            if self.path == "/.well-known/oauth-protected-resource":
                self.send_json({"resource": base, "authorization_servers": [base]})
                return
            if self.path == "/.well-known/openid-configuration":
                self.send_json(
                    {
                        "issuer": base,
                        "token_endpoint": base + "/token",
                        "device_authorization_endpoint": base + "/devicecode",
                    }
                )
                return
            if self.path == "/v1/downloads/download-ABC/manifest":
                manifests.append(self.headers.get("Authorization"))
                body = "\n".join(
                    json.dumps(
                        {
                            "url": base + CANONICAL_PATH + str(number),
                            "filename": name,
                            "size": len(BODY),
                            "checksum": None,
                        }
                    )
                    for number, name in [(1, "dl3.fits"), (2, "dl3-2.fits")]
                ).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            wants.append(self.headers.get("Want-Digest"))
            seen.append(
                (
                    self.path,
                    self.headers.get("Authorization"),
                    self.headers.get("Range"),
                )
            )
            if self.path.startswith((DOWNLOAD_PATH, CANONICAL_PATH)):
                if self.headers.get("Authorization") != "Bearer GATEWAY-SECRET":
                    self.send_response(401)
                else:
                    self.send_response(302)
                    self.send_header("Location", "/door?authz=STORAGE-SECRET")
                self.end_headers()
                return
            if self.path.startswith("/door"):
                self.send_response(302)
                self.send_header("Location", "/pool")
                self.send_header("Digest", "adler32=" + digest)
                self.end_headers()
                return
            with guard:
                active[0] += 1
                active[1] = max(active)
            try:
                time.sleep(0.03)
                offset = int(self.headers.get("Range", "bytes=0-")[6:-1])
                self.send_response(206 if offset else 200)
                self.send_header("Content-Length", str(len(BODY) - offset))
                self.send_header("ETag", '"stable"')
                if offset:
                    self.send_header(
                        "Content-Range", f"bytes {offset}-{len(BODY) - 1}/{len(BODY)}"
                    )
                self.end_headers()
                if reset[0]:
                    reset[0] -= 1
                    self.wfile.write(BODY[offset : offset + 1_500_000])
                    self.wfile.flush()
                    self.close_connection = True
                else:
                    self.wfile.write(BODY[offset:])
            finally:
                with guard:
                    active[0] -= 1

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, private)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    base = f"https://127.0.0.1:{server.server_port}"
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {
        "base": f"https://127.0.0.1:{server.server_port}",
        "cert": str(cert),
        "seen": seen,
        "active": active,
        "reset": reset,
        "wants": wants,
        "grants": grants,
        "manifests": manifests,
    }
    server.shutdown()
    server.server_close()
    thread.join()


class Token:
    def token(self, **kwargs):
        return "GATEWAY-SECRET"


def entries(storage, count=1):
    return [
        Entry(
            storage["base"] + DOWNLOAD_PATH + str(i + 1),
            f"dl3-{i}.fits",
            len(BODY),
            {"algorithm": "sha256", "value": hashlib.sha256(BODY).hexdigest()},
        )
        for i in range(count)
    ]


def test_https_redirects_parallel_and_verified_skip(storage, tmp_path):
    downloader = Downloader(Token(), tmp_path / "out", jobs=3, ca=storage["cert"])
    result = downloader.run(entries(storage, 6))
    assert all(row["status"] == "downloaded" for row in result)
    assert 1 < storage["active"][1] <= 3
    for path, token, _ in storage["seen"]:
        assert token == (
            "Bearer GATEWAY-SECRET" if path.startswith(DOWNLOAD_PATH) else None
        )
    assert (tmp_path / "out/dl3-0.fits").read_bytes() == BODY
    assert downloader.run(entries(storage))[0]["status"] == "existing_verified"


def test_resume_reenters_gateway_and_preserves_range(storage, tmp_path):
    output = tmp_path / "out"
    output.mkdir()
    entry = entries(storage)[0]
    tag = hashlib.sha256(entry.filename.encode()).hexdigest()
    fingerprint = hashlib.sha256(
        json.dumps([entry.url, entry.size, entry.checksum], sort_keys=True).encode()
    ).hexdigest()
    (output / f".sdc-{tag}.part").write_bytes(BODY[:5000])
    (output / f".sdc-{tag}.json").write_text(
        json.dumps({"fingerprint": fingerprint, "etag": '"stable"'})
    )
    result = Downloader(Token(), output, ca=storage["cert"]).run([entry])
    assert result[0]["status"] == "downloaded"
    assert all(row[2] == "bytes=5000-" for row in storage["seen"])
    assert storage["seen"][0][0].startswith(DOWNLOAD_PATH)


def test_connection_loss_retries(storage, tmp_path):
    storage["reset"][0] = 1
    result = Downloader(Token(), tmp_path / "out", attempts=3, ca=storage["cert"]).run(
        entries(storage)
    )
    assert result[0]["status"] == "downloaded"
    assert sum(path.startswith(DOWNLOAD_PATH) for path, _, _ in storage["seen"]) == 2


@pytest.mark.parametrize("canonical", [False, True])
def test_cli_reports_without_tokens(storage, tmp_path, canonical):
    manifest = tmp_path / "manifest.ndjson"
    entry = entries(storage)[0]
    if canonical:
        entry = replace(entry, url=storage["base"] + CANONICAL_PATH + "1")
    manifest.write_text(
        json.dumps(
            {
                "url": entry.url,
                "filename": entry.filename,
                "size": entry.size,
                "checksum": entry.checksum,
            }
        )
    )
    output = tmp_path / "output"
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "sdc_download.cli.main",
            str(manifest),
            "--output-dir",
            str(output),
            "--gateway",
            storage["base"],
            "--ca-file",
            storage["cert"],
            "--non-interactive",
        ],
        env={**os.environ, "SDC_TOKEN": "GATEWAY-SECRET"},
        capture_output=True,
        check=False,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    report = next(output.glob("download-report-*.json")).read_text()
    assert json.loads(report)["results"][0]["status"] == "downloaded"
    for data in [report, result.stdout, result.stderr]:
        assert "GATEWAY-SECRET" not in data
        assert "STORAGE-SECRET" not in data


def test_no_overwrite_or_symlink(storage, tmp_path):
    output = tmp_path / "output"
    output.mkdir()
    (output / "dl3-0.fits").write_bytes(b"existing-user-file")
    result = Downloader(Token(), output, ca=storage["cert"]).run(entries(storage))
    assert result[0]["status"] == "failed"
    assert (output / "dl3-0.fits").read_bytes() == b"existing-user-file"


def test_checksum_mismatch_never_publishes(storage, tmp_path):
    entry = entries(storage)[0]
    bad = Entry(
        entry.url,
        entry.filename,
        entry.size,
        {"algorithm": "sha256", "value": "0" * 64},
    )
    result = Downloader(Token(), tmp_path / "out", attempts=1, ca=storage["cert"]).run(
        [bad]
    )
    assert result[0]["status"] == "failed"
    assert not (tmp_path / "out" / entry.filename).exists()


def test_retry_after_formats():
    from sdc_download.transfer import retry_delay

    assert retry_delay("17") == 17
    assert retry_delay("Wed, 01 Jan 2020 00:00:00 GMT") == 0
    assert retry_delay("invalid", 3) == 3


@pytest.mark.parametrize(
    "target", ["http://storage.test/file", "https://user:secret@storage.test/file"]
)
def test_unsafe_redirects_rejected(tmp_path, target):
    from sdc_download.manifest import DownloadError

    class Response:
        status_code = 302

        def __init__(self):
            self.headers = {"Location": target}

        def close(self):
            pass

    class Session:
        cookies = type("Cookies", (), {"clear": lambda self: None})()

        def get(self, *args, **kwargs):
            return Response()

    downloader = Downloader(Token(), tmp_path)
    with pytest.raises(DownloadError):
        downloader._response(Session(), Entry("https://portal.test/file", "file"), {})


@pytest.fixture
def get_arguments(storage, tmp_path, monkeypatch):
    monkeypatch.delenv("SDC_TOKEN", raising=False)
    monkeypatch.setenv("SDC_CONFIG_DIR", str(tmp_path / "credentials"))
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    return [
        "get",
        "download-ABC",
        "--gateway",
        storage["base"],
        "--issuer",
        storage["base"],
        "--ca-file",
        storage["cert"],
        "--output-dir",
        str(tmp_path / "get-output"),
    ]


def test_get_resumes_after_interrupted_run(storage, tmp_path, get_arguments):
    from sdc_download.cli.main import main

    storage["reset"][0] = 1000
    assert main(get_arguments) != 0
    output = tmp_path / "get-output"
    assert list(output.glob(".sdc-*.part"))
    assert not (output / "dl3.fits").exists()
    storage["reset"][0] = 0
    storage["seen"].clear()
    assert main(get_arguments) == 0
    pool = [row for row in storage["seen"] if row[0].startswith("/pool")]
    assert pool
    assert all(range_ and range_ != "bytes=0-" for _, _, range_ in pool)
    latest = max(output.glob("download-report-*.json"))
    rows = json.loads(latest.read_text())["results"]
    assert [row["status"] for row in rows] == ["downloaded", "downloaded"]
    for name in ["dl3.fits", "dl3-2.fits"]:
        assert (output / name).read_bytes() == BODY


def test_get_twice_uses_refresh_and_dcache_digest(storage, tmp_path, get_arguments):
    from sdc_download.cli.main import main

    arguments = get_arguments
    assert main(arguments) == 0
    assert main(arguments) == 0
    assert len(storage["manifests"]) == 2
    assert storage["grants"][0]["grant_type"] == [
        "urn:ietf:params:oauth:grant-type:device_code"
    ]
    assert storage["grants"][1]["grant_type"] == ["refresh_token"]
    assert storage["grants"][1]["refresh_token"] == ["rotated-1"]
    assert all(value == "adler32" for value in storage["wants"])
    reports = sorted((tmp_path / "get-output").glob("download-report-*.json"))
    assert len(reports) == 2
    for report in reports:
        for row in json.loads(report.read_text())["results"]:
            assert row["integrity"] == "dcache_digest"
    assert (tmp_path / "get-output/dl3.fits").read_bytes() == BODY
