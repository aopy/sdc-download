import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from sdc_download.credentials import Credentials, private_read, private_write
from sdc_download.manifest import DownloadError


@pytest.fixture
def credentials(tmp_path, monkeypatch):
    monkeypatch.delenv("SDC_TOKEN", raising=False)
    client = Credentials("https://portal.example", cache_dir=tmp_path / "credentials")
    yield client
    client.close()


def test_owner_only_persistence(tmp_path):
    path = tmp_path / "private" / "token.json"
    private_write(path, {"refresh_token": "SECRET"})
    assert path.stat().st_mode & 0o777 == 0o600
    assert path.parent.stat().st_mode & 0o777 == 0o700
    assert private_read(path)["refresh_token"] == "SECRET"
    path.chmod(0o644)
    with pytest.raises(DownloadError):
        private_read(path)


def test_parallel_refresh_only_once(credentials, monkeypatch):
    credentials.metadata = {
        "issuer": "https://iam.example/",
        "token_endpoint": "https://iam.example/token",
    }
    credentials.state = {"refresh_token": "refresh"}
    calls = []

    def request(method, url, **kwargs):
        calls.append(kwargs["data"])
        return {
            "access_token": "fresh",
            "token_type": "Bearer",
            "expires_in": 300,
            "refresh_token": "rotated",
        }

    monkeypatch.setattr(credentials, "_request", request)
    with ThreadPoolExecutor(max_workers=5) as pool:
        assert (
            list(pool.map(lambda _: credentials.token(), range(20))) == ["fresh"] * 20
        )
    assert len(calls) == 1
    assert calls[0]["audience"] == credentials.gateway
    saved = private_read(credentials.path)
    assert saved["refresh_token"] == "rotated"
    assert "access_token" not in saved
    assert credentials.token(rejected="old") == "fresh"


def test_external_token_no_refresh(credentials, monkeypatch):
    monkeypatch.setenv("SDC_TOKEN", "external")
    assert credentials.token() == "external"
    with pytest.raises(DownloadError, match="rejected"):
        credentials.token(rejected="external")


def test_device_poll_slowdown(credentials, monkeypatch):
    credentials.metadata = {
        "issuer": "https://iam.example/",
        "token_endpoint": "https://iam.example/token",
        "device_authorization_endpoint": "https://iam.example/device",
    }
    answers = iter(
        [
            {
                "verification_uri": "https://iam.example/verify",
                "user_code": "ABCD",
                "device_code": "secret-device",
                "interval": 1,
                "expires_in": 60,
            },
            {"error": "authorization_pending"},
            {"error": "slow_down"},
            {
                "access_token": "access",
                "refresh_token": "refresh",
                "token_type": "Bearer",
                "expires_in": 300,
            },
        ]
    )
    calls = []

    def request(method, url, **kwargs):
        calls.append(kwargs["data"])
        return next(answers)

    monkeypatch.setattr(credentials, "_request", request)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    sleeps = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    assert credentials.token() == "access"
    assert sleeps == [1, 1, 6]
    assert len(calls) == 4
    assert all(call["audience"] == credentials.gateway for call in calls)


def test_noninteractive_never_prompts(credentials, monkeypatch):
    credentials.metadata = {"issuer": "https://iam.example/"}
    credentials.non_interactive = True
    with pytest.raises(DownloadError, match="interactively"):
        credentials.token()


def test_discovery_origin_and_issuer(credentials, monkeypatch):
    answers = iter(
        [
            {
                "resource": credentials.gateway,
                "authorization_servers": ["https://iam.example/"],
            },
            {"issuer": "https://evil.example/"},
        ]
    )
    monkeypatch.setattr(credentials, "_request", lambda *a, **k: next(answers))
    with pytest.raises(DownloadError, match="issuer"):
        credentials.token()


@pytest.mark.parametrize(
    ("error", "message"),
    [
        ("invalid_scope", "must allow openid, offline_access;"),
        ("invalid_client", "Check --client-id"),
        ("unauthorized_client", "device-code grant"),
        ("unknown_error", "rejected the device authorization"),
    ],
)
def test_device_authorization_errors(credentials, monkeypatch, error, message):
    credentials.metadata = {
        "device_authorization_endpoint": "https://iam.example/device"
    }
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(
        credentials,
        "_request",
        lambda *a, **k: {"error": error, "error_description": "SENSITIVE"},
    )
    with pytest.raises(DownloadError, match=message) as caught:
        credentials.token()
    assert "SENSITIVE" not in str(caught.value)


@pytest.mark.parametrize("interval_fields", [{}, {"interval": None}])
def test_device_optional_interval(credentials, monkeypatch, interval_fields):
    credentials.metadata = {
        "issuer": "https://iam.example/",
        "token_endpoint": "https://iam.example/token",
        "device_authorization_endpoint": "https://iam.example/device",
    }
    answers = iter(
        [
            {
                "verification_uri": "https://iam.example/verify",
                "user_code": "ABCD",
                "device_code": "secret-device",
                "expires_in": 60,
                **interval_fields,
            },
            {"access_token": "access", "token_type": "Bearer", "expires_in": 300},
        ]
    )
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(credentials, "_request", lambda *a, **k: next(answers))
    sleeps = []
    monkeypatch.setattr(time, "sleep", sleeps.append)
    assert credentials.token() == "access"
    assert sleeps == [5]


@pytest.mark.parametrize("operation", ["mkdir", "replace"])
def test_credential_write_failure_is_actionable(tmp_path, monkeypatch, operation):
    from pathlib import Path

    def fail(*args, **kwargs):
        raise PermissionError("SENSITIVE filesystem details")

    if operation == "mkdir":
        monkeypatch.setattr(Path, "mkdir", fail)
    else:
        monkeypatch.setattr("sdc_download.credentials.os.replace", fail)
    with pytest.raises(DownloadError, match="SDC_CONFIG_DIR") as caught:
        private_write(tmp_path / "private" / "token.json", {"refresh_token": "SECRET"})
    assert "SENSITIVE" not in str(caught.value)
    assert "SECRET" not in str(caught.value)
    assert not list(tmp_path.rglob(".credentials-*"))


def test_rotated_credentials_survive_write_failure(credentials, monkeypatch, capsys):
    credentials.metadata = {
        "issuer": "https://iam.example/",
        "token_endpoint": "https://iam.example/token",
    }
    credentials.state = {"refresh_token": "old-refresh"}
    calls = []

    def request(method, url, **kwargs):
        calls.append(kwargs["data"]["refresh_token"])
        return {
            "access_token": f"access-{len(calls)}",
            "refresh_token": f"rotated-{len(calls)}",
            "token_type": "Bearer",
            "expires_in": 300,
        }

    def fail(*args, **kwargs):
        raise DownloadError("SECRET write failure")

    monkeypatch.setattr(credentials, "_request", request)
    monkeypatch.setattr("sdc_download.credentials.private_write", fail)
    assert credentials.token() == "access-1"
    assert credentials.token() == "access-1"
    assert credentials.token(rejected="access-1") == "access-2"
    assert calls == ["old-refresh", "rotated-1"]
    assert credentials.state["refresh_token"] == "rotated-2"
    warning = capsys.readouterr().err
    assert warning.count("Warning:") == 1
    assert "next run may require a new login" in warning
    assert "SECRET" not in warning
    assert "rotated-" not in warning


def test_invalid_cached_refresh_can_login_when_cache_unwritable(
    credentials, monkeypatch
):
    credentials.metadata = {
        "issuer": "https://iam.example/",
        "token_endpoint": "https://iam.example/token",
    }
    credentials.state = {"refresh_token": "used-refresh"}
    monkeypatch.setattr(
        credentials, "_request", lambda *a, **k: {"error": "invalid_grant"}
    )

    def fail(*args, **kwargs):
        raise DownloadError("private cache unavailable")

    monkeypatch.setattr("sdc_download.credentials.private_write", fail)
    monkeypatch.setattr(credentials, "_login", lambda: "new-login")
    assert credentials.token() == "new-login"
    assert credentials.state == {}


@pytest.mark.parametrize(
    ("groups", "scope"),
    [
        (False, "openid offline_access"),
        (True, "openid offline_access wlcg.groups"),
    ],
)
def test_login_scope_and_audience(tmp_path, monkeypatch, groups, scope):
    monkeypatch.delenv("SDC_TOKEN", raising=False)
    client = Credentials(
        "https://portal.example", groups=groups, cache_dir=tmp_path / "credentials"
    )
    client.metadata = {
        "issuer": "https://iam.example/",
        "token_endpoint": "https://iam.example/token",
        "device_authorization_endpoint": "https://iam.example/device",
    }
    answers = iter(
        [
            {
                "verification_uri": "https://iam.example/verify",
                "user_code": "ABCD",
                "device_code": "secret-device",
                "interval": 1,
                "expires_in": 60,
            },
            {"access_token": "access", "token_type": "Bearer", "expires_in": 300},
        ]
    )
    sent = []

    def request(method, url, **kwargs):
        sent.append(kwargs["data"])
        return next(answers)

    monkeypatch.setattr(client, "_request", request)
    monkeypatch.setattr("sys.stdin.isatty", lambda: True)
    monkeypatch.setattr(time, "sleep", lambda delay: None)
    assert client.token() == "access"
    assert sent[0]["scope"] == scope
    assert sent[0]["audience"] == "https://portal.example"
    assert private_read(client.path)["scope"] == scope
    client.close()


def test_cached_refresh_token_with_other_scope_is_ignored(tmp_path, monkeypatch):
    monkeypatch.delenv("SDC_TOKEN", raising=False)
    client = Credentials(
        "https://portal.example", groups=False, cache_dir=tmp_path / "credentials"
    )
    base = {
        "gateway": "https://portal.example",
        "client_id": "sdc-download",
        "issuer": "https://iam.example",
        "refresh_token": "cached-refresh",
    }
    private_write(client.path, {**base, "scope": "openid offline_access wlcg.groups"})
    answers = [
        {
            "resource": "https://portal.example",
            "authorization_servers": ["https://iam.example"],
        },
        {
            "issuer": "https://iam.example",
            "device_authorization_endpoint": "https://iam.example/device",
            "token_endpoint": "https://iam.example/token",
        },
    ]
    monkeypatch.setattr(client, "_request", lambda *a, **k: answers.pop(0))
    client._discover()
    assert client.state == {}
    private_write(client.path, {**base, "scope": "openid offline_access"})
    answers.extend(
        [
            {
                "resource": "https://portal.example",
                "authorization_servers": ["https://iam.example"],
            },
            {
                "issuer": "https://iam.example",
                "device_authorization_endpoint": "https://iam.example/device",
                "token_endpoint": "https://iam.example/token",
            },
        ]
    )
    client._discover()
    assert client.state["refresh_token"] == "cached-refresh"
    client.close()


def test_issuer_default_and_override_precedence(tmp_path, monkeypatch):
    from sdc_download.credentials import DEFAULT_ISSUER

    monkeypatch.delenv("SDC_ISSUER", raising=False)
    client = Credentials("https://portal.example", cache_dir=tmp_path)
    assert client.issuer == DEFAULT_ISSUER
    client.close()
    monkeypatch.setenv("SDC_ISSUER", "https://environment.example")
    client = Credentials("https://portal.example", cache_dir=tmp_path)
    assert client.issuer == "https://environment.example"
    client.close()
    client = Credentials(
        "https://portal.example", issuer="https://explicit.example", cache_dir=tmp_path
    )
    assert client.issuer == "https://explicit.example"
    client.close()
