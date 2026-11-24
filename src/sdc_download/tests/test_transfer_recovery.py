import hashlib
import json
from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from sdc_download.manifest import Entry
from sdc_download.transfer import Downloader, digest_file


@pytest.mark.parametrize("failure", ["etag", "range", "total", "416"])
@pytest.mark.parametrize("attempts", [1, 2])
def test_resume_discards_stale_state(tmp_path, monkeypatch, failure, attempts):
    body = b"complete data"
    entry = Entry(
        "https://portal.example/v1/downloads/download-1/files/1", "dl3.fits", len(body)
    )
    tag = hashlib.sha256(entry.filename.encode()).hexdigest()
    partial = tmp_path / f".sdc-{tag}.part"
    sidecar = tmp_path / f".sdc-{tag}.json"
    fingerprint = hashlib.sha256(
        json.dumps([entry.url, entry.size, entry.checksum], sort_keys=True).encode()
    ).hexdigest()
    partial.write_bytes(b"old")
    sidecar.write_text(json.dumps({"fingerprint": fingerprint, "etag": '"old"'}))
    requests = []

    def response(session, item, headers):
        requests.append(dict(headers))
        if len(requests) == 1:
            assert headers["Range"] == "bytes=3-"
            data = {
                "ETag": '"new"',
                "Content-Range": f"bytes 3-{len(body) - 1}/{len(body)}",
            }
            if failure == "range":
                data["Content-Range"] = "bytes 4-5/6"
            elif failure == "total":
                data["Content-Range"] = "bytes 3-5/6"
            return nullcontext(
                SimpleNamespace(
                    status_code=416 if failure == "416" else 206, headers=data
                )
            )
        assert "Range" not in headers
        assert "If-Range" not in headers
        return nullcontext(
            SimpleNamespace(
                status_code=200,
                headers={"Content-Length": str(len(body))},
                iter_content=lambda **kw: iter([body]),
            )
        )

    downloader = Downloader(
        SimpleNamespace(token=lambda: "unused"), tmp_path, attempts=attempts
    )
    monkeypatch.setattr(downloader, "_response", response)
    monkeypatch.setattr(downloader.stop, "wait", lambda delay: False)
    result = downloader._safe_file(entry)
    assert not sidecar.exists()
    if attempts == 1:
        assert result["status"] == "failed"
        assert partial.read_bytes() == b""
        assert not (tmp_path / entry.filename).exists()
    else:
        assert result["status"] == "downloaded"
        assert (tmp_path / entry.filename).read_bytes() == body
        assert len(requests) == 2


@pytest.mark.parametrize(
    ("algorithm", "expected"),
    [
        ("sha256", hashlib.sha256(b"abc").hexdigest()),
        ("md5", "900150983cd24fb0d6963f7d28e17f72"),
        ("adler32", "024d0127"),
    ],
)
def test_digest_algorithms(tmp_path, algorithm, expected):
    p = tmp_path / "file"
    p.write_bytes(b"abc")
    assert digest_file(p, algorithm) == expected


def test_sha256_verification_reuses_receipt_digest(tmp_path, monkeypatch):
    body = b"verified data"
    entry = Entry(
        "https://portal.example/v1/downloads/short/files/1",
        "file.fits",
        len(body),
        {"algorithm": "sha256", "value": hashlib.sha256(body).hexdigest()},
    )
    downloader = Downloader(SimpleNamespace(token=lambda: "unused"), tmp_path)
    response = SimpleNamespace(
        status_code=200,
        headers={"Content-Length": str(len(body))},
        iter_content=lambda **kw: iter([body]),
    )
    monkeypatch.setattr(downloader, "_response", lambda *a: nullcontext(response))
    digest = Mock(wraps=digest_file)
    monkeypatch.setattr("sdc_download.transfer.digest_file", digest)
    assert downloader._safe_file(entry)["status"] == "downloaded"
    assert digest.call_count == 1
