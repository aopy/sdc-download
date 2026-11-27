import hashlib
import json
import threading
from contextlib import nullcontext
from types import SimpleNamespace

import pytest
from keyring.errors import KeyringError

from sdc_download.credentials import Credentials, private_read, private_write
from sdc_download.manifest import ConfigurationError, DownloadError, Entry
from sdc_download.token_store import TokenStore
from sdc_download.transfer import Backoff, Downloader, storage_digest


def test_issuer_mismatch_never_contacts_untrusted_issuer(tmp_path, monkeypatch):
    client = Credentials(
        "https://portal.example", issuer="https://trusted.example", cache_dir=tmp_path
    )
    calls = []

    def request(method, url, **kw):
        calls.append(url)
        return {
            "resource": client.gateway,
            "authorization_servers": ["https://evil.example"],
        }

    monkeypatch.setattr(client, "_request", request)
    with pytest.raises(ConfigurationError, match="issuer"):
        client.token()
    assert calls == [client.gateway + "/.well-known/oauth-protected-resource"]
    client.close()


def test_keyring_migration_rotation_and_fallback(tmp_path):
    path = tmp_path / "private" / "credentials.json"
    private_write(path, {"refresh_token": "old"})
    store = TokenStore(path)
    passwords = {}
    store.backend = SimpleNamespace(
        set_password=lambda service, user, value: passwords.update({user: value}),
        get_password=lambda service, user: passwords.get(user),
    )
    assert store.read()["refresh_token"] == "old"
    store.write({"refresh_token": "rotated"})
    assert not path.exists()
    assert store.read()["refresh_token"] == "rotated"

    def locked(*args):
        raise KeyringError("locked")

    store.backend.set_password = locked
    store.write({"refresh_token": "newest"})
    assert private_read(path)["refresh_token"] == "newest"
    assert path.stat().st_mode & 0o777 == 0o600


def test_shared_backoff_coalesces_workers_and_enforces_budget(monkeypatch):
    now = [100.0]
    monkeypatch.setattr("sdc_download.transfer.time.monotonic", lambda: now[0])
    stop = threading.Event()
    backoff = Backoff(stop, budget=20)
    backoff.defer("10")
    backoff.defer("10")
    assert backoff.total == 10
    waits = []

    def wait(delay):
        waits.append(delay)
        now[0] += delay
        return False

    monkeypatch.setattr(stop, "wait", wait)
    backoff.wait()
    backoff.wait()
    assert waits == [10]
    with pytest.raises(DownloadError, match="budget"):
        backoff.defer("11")
    with pytest.raises(DownloadError, match="budget"):
        backoff.wait()


def test_zero_retry_after_still_spends_budget(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("sdc_download.transfer.time.monotonic", lambda: now[0])
    backoff = Backoff(threading.Event(), budget=3)

    def pause_repeatedly():
        for _ in range(10):
            backoff.defer("0")
            now[0] = backoff.until

    with pytest.raises(DownloadError, match="budget"):
        pause_repeatedly()


def test_backoff_exponential_jitter_cap(monkeypatch):
    now = [0.0]
    monkeypatch.setattr("sdc_download.transfer.time.monotonic", lambda: now[0])
    monkeypatch.setattr("sdc_download.transfer.random.uniform", lambda a, b: 1)
    backoff = Backoff(threading.Event(), budget=10000)
    delays = []
    for _ in range(12):
        backoff.defer(None)
        delays.append(backoff.until - now[0])
        now[0] = backoff.until
    assert delays[:4] == [1, 2, 4, 8]
    assert delays[-1] == 300


@pytest.mark.parametrize("status", [429, 503])
def test_shared_pause_does_not_spend_attempts(tmp_path, monkeypatch, status):
    downloader = Downloader(
        SimpleNamespace(token=lambda: "token"), tmp_path, attempts=1
    )
    responses = iter(
        [
            SimpleNamespace(status_code=status, headers={"Retry-After": "0"}),
            SimpleNamespace(
                status_code=200,
                headers={"Content-Length": "3"},
                iter_content=lambda **kw: [b"abc"],
            ),
        ]
    )
    monkeypatch.setattr(
        downloader, "_response", lambda *args: nullcontext(next(responses))
    )
    result = downloader._safe_file(
        Entry("https://portal.example/v1/downloads/a/files/1", "file")
    )
    assert result["status"] == "downloaded"
    assert result["integrity"] == "unchecked"


@pytest.mark.parametrize(
    "manifest_checksum",
    [None, {"algorithm": "sha256", "value": hashlib.sha256(b"abc").hexdigest()}],
)
def test_digest_mismatch_discards_and_retries(tmp_path, monkeypatch, manifest_checksum):
    downloader = Downloader(SimpleNamespace(token=lambda: "token"), tmp_path)
    monkeypatch.setattr(downloader.stop, "wait", lambda delay: False)
    responses = iter(
        [
            SimpleNamespace(
                status_code=200,
                headers={"Digest": "adler32=deadbeef"},
                iter_content=lambda **kw: [b"abc"],
            ),
            SimpleNamespace(
                status_code=200,
                headers={"Digest": "adler32=24d0127"},
                iter_content=lambda **kw: [b"abc"],
            ),
        ]
    )
    monkeypatch.setattr(
        downloader, "_response", lambda *args: nullcontext(next(responses))
    )
    row = downloader._safe_file(
        Entry(
            "https://portal.example/v1/downloads/a/files/1",
            "file",
            checksum=manifest_checksum,
        )
    )
    assert row["status"] == "downloaded"
    assert row["integrity"] == ("manifest" if manifest_checksum else "dcache_digest")
    assert (tmp_path / "file").read_bytes() == b"abc"


def test_resume_uses_retained_digest_without_etag(tmp_path, monkeypatch):
    entry = Entry("https://portal.example/v1/downloads/a/files/1", "file")
    tag = hashlib.sha256(entry.filename.encode()).hexdigest()
    fingerprint = hashlib.sha256(
        json.dumps([entry.url, None, None], sort_keys=True).encode()
    ).hexdigest()
    (tmp_path / f".sdc-{tag}.part").write_bytes(b"a")
    (tmp_path / f".sdc-{tag}.json").write_text(
        json.dumps({"fingerprint": fingerprint, "digest": "024d0127"})
    )
    downloader = Downloader(SimpleNamespace(token=lambda: "token"), tmp_path)

    def response(session, item, headers):
        assert headers["Range"] == "bytes=1-"
        assert headers["Want-Digest"] == "adler32"
        return nullcontext(
            SimpleNamespace(
                status_code=206,
                headers={"Content-Range": "bytes 1-2/3"},
                iter_content=lambda **kw: [b"bc"],
            )
        )

    monkeypatch.setattr(downloader, "_response", response)
    row = downloader._safe_file(entry)
    assert row["status"] == "downloaded"
    assert row["integrity"] == "dcache_digest"


def test_adler32_accepts_iana_short_hex():
    assert storage_digest({"Digest": "ADLER32=3DA0195"}) == "03da0195"


@pytest.mark.parametrize(("status", "code"), [(401, 3), (403, 3), (404, 4), (410, 4)])
def test_manifest_http_exit_categories(status, code, monkeypatch):
    import requests

    from sdc_download.gateway import fetch_manifest

    class Response:
        status_code = status

        def __init__(self):
            self.headers = {}

        def __enter__(self):
            return self

        def __exit__(self, *args):
            # In-memory response fixture owns no resources and suppresses no exceptions.
            return False

    monkeypatch.setattr(requests.Session, "get", lambda *a, **kw: Response())
    credentials = SimpleNamespace(
        gateway="https://portal.example", token=lambda **kw: "token"
    )
    with pytest.raises(DownloadError) as error:
        fetch_manifest(credentials, "id", Backoff(threading.Event()))
    assert error.value.exit_code == code


@pytest.mark.parametrize(
    ("failure", "code"),
    [("auth", 3), ("expired", 4), ("network", 1), ("interrupt", 130)],
)
def test_cli_exit_categories(tmp_path, monkeypatch, failure, code):
    from sdc_download.cli import main as cli
    from sdc_download.manifest import AuthenticationError, DownloadUnavailableError

    manifest = tmp_path / "files.urls"
    manifest.write_text("https://portal.example/v1/downloads/id/files/1\n")

    def run(self, entries):
        if failure == "interrupt":
            raise KeyboardInterrupt()
        exception = {
            "auth": AuthenticationError,
            "expired": DownloadUnavailableError,
            "network": DownloadError,
        }[failure]
        raise exception("safe test failure")

    monkeypatch.setattr(cli.Downloader, "run", run)
    assert cli.main([str(manifest), "--output-dir", str(tmp_path / "out")]) == code


def test_saved_manifest_missing_configuration_contacts_nothing(tmp_path, monkeypatch):
    from sdc_download.cli import main as cli

    monkeypatch.delenv("SDC_GATEWAY", raising=False)
    monkeypatch.setattr(
        cli, "Credentials", lambda *a, **kw: pytest.fail("created credentials")
    )
    manifest = tmp_path / "files.urls"
    manifest.write_text("https://portal.example/v1/downloads/id/files/1\n")
    assert cli.main([str(manifest)]) == 2


def test_storage_404_is_not_retried(tmp_path, monkeypatch):
    downloader = Downloader(SimpleNamespace(token=lambda: "token"), tmp_path)
    calls = []

    def response(*args):
        calls.append(1)
        return nullcontext(SimpleNamespace(status_code=404, headers={}))

    monkeypatch.setattr(downloader, "_response", response)
    assert (
        downloader._safe_file(
            Entry("https://portal.example/v1/downloads/id/files/1", "file")
        )["status"]
        == "failed"
    )
    assert calls == [1]


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize("operation", ["manifest", "file"])
def test_repeated_zero_retry_after_stops_at_shared_budget(
    tmp_path, monkeypatch, status, operation
):
    import requests

    from sdc_download.gateway import fetch_manifest

    now = [100.0]
    monkeypatch.setattr("sdc_download.transfer.time.monotonic", lambda: now[0])
    credentials = SimpleNamespace(
        gateway="https://portal.example", token=lambda **kw: "token"
    )
    downloader = Downloader(credentials, tmp_path, attempts=1)
    downloader.backoff.budget = 3
    waits = []
    responses = []

    def wait(delay):
        waits.append(delay)
        now[0] += delay
        return False

    monkeypatch.setattr(downloader.stop, "wait", wait)

    def get(*args, **kwargs):
        # A finite fixture makes a regression fail promptly instead of hanging.
        assert len(responses) < 4
        response = requests.Response()
        response.status_code = status
        response.headers["Retry-After"] = "0"
        response._content = b""
        response._content_consumed = True
        responses.append(response)
        return response

    monkeypatch.setattr(requests.Session, "get", get)
    if operation == "manifest":
        with pytest.raises(DownloadError, match="Shared back-off budget exhausted"):
            fetch_manifest(credentials, "id", downloader.backoff, attempts=1)
    else:
        result = downloader._safe_file(
            Entry(credentials.gateway + "/v1/downloads/id/files/1", "file")
        )
        assert result["status"] == "failed"
        assert "Shared back-off budget exhausted" in result["message"]
        assert not (tmp_path / "file").exists()
    assert len(responses) == 4
    assert waits == [1, 1, 1]
    assert downloader.backoff.exhausted
