import subprocess

import pytest

from sdc_download import __version__


@pytest.mark.parametrize("arguments", [["--help"]])
def test_help(arguments):
    result = subprocess.run(
        ["sdc-download", *arguments], capture_output=True, text=True, check=True
    )

    assert "usage: sdc-download" in result.stdout
    assert "--version" in result.stdout
    assert result.stderr == ""


def test_version():
    result = subprocess.run(
        ["sdc-download", "--version"], capture_output=True, text=True, check=True
    )

    assert result.stdout == f"sdc-download {__version__}\n"
    assert result.stderr == ""


def test_missing_manifest_file():
    result = subprocess.run(
        ["sdc-download", "manifest.ndjson"], check=False, capture_output=True, text=True
    )

    assert result.returncode == 2
    assert "Could not read a valid local manifest" in result.stderr


@pytest.mark.parametrize("bundle_kind", ["missing", "invalid", "directory"])
@pytest.mark.parametrize("use_env", [False, True])
def test_invalid_ca_bundle_before_login(
    tmp_path, monkeypatch, capsys, bundle_kind, use_env
):
    from sdc_download.cli.main import main

    manifest = tmp_path / "manifest.urls"
    manifest.write_text(
        "https://portal.example/api/v1/downloads/" + "a" * 32 + "/files/1\n"
    )
    bundle = tmp_path / "ca.pem"
    if bundle_kind == "invalid":
        bundle.write_text("not a certificate")
    elif bundle_kind == "directory":
        bundle.mkdir()
    arguments = [str(manifest)]
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)
    if use_env:
        monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(bundle))
    else:
        arguments.extend(["--ca-file", str(bundle)])
    assert main(arguments) == 2
    captured = capsys.readouterr()
    assert "Cannot load the CA certificate bundle" in captured.err
    assert "Trust " not in captured.out


@pytest.mark.parametrize(
    ("value", "message"),
    [("0", "between 1 and 8"), ("9", "between 1 and 8"), ("abc", "invalid jobs value")],
)
def test_jobs_outside_bound_is_refused(value, message):
    result = subprocess.run(
        ["sdc-download", "manifest.ndjson", "--jobs", value],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert "--jobs" in result.stderr
    assert message in result.stderr


def test_jobs_upper_bound_is_accepted():
    result = subprocess.run(
        ["sdc-download", "manifest.ndjson", "--jobs", "8"],
        check=False,
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert "Could not read a valid local manifest" in result.stderr


@pytest.fixture
def gateway_run(tmp_path, monkeypatch):
    """Run main() for a manifest on one host and record what it would contact."""
    from sdc_download.cli import main as cli

    seen = []

    class FakeCredentials:
        def __init__(self, gateway, **kwargs):
            seen.append(gateway)

        def close(self):
            pass

    class FakeDownloader:
        def __init__(self, credentials, output_dir, **kwargs):
            output_dir.mkdir(parents=True, exist_ok=True)

        def run(self, entries):
            return []

    monkeypatch.setattr(cli, "Credentials", FakeCredentials)
    monkeypatch.setattr(cli, "Downloader", FakeDownloader)
    monkeypatch.setenv("SDC_GATEWAY", "https://portal.example")
    monkeypatch.delenv("REQUESTS_CA_BUNDLE", raising=False)

    def run(host, *options):
        manifest = tmp_path / "manifest.urls"
        manifest.write_text(f"https://{host}/v1/downloads/abc/files/1\n")
        output = ["--output-dir", str(tmp_path / "out")]
        return cli.main([str(manifest), *output, *options]), seen

    return run


def test_configured_gateway_needs_no_prompt(gateway_run, monkeypatch):
    configured_gateway = "https://portal.example"

    monkeypatch.setattr("builtins.input", lambda *a: pytest.fail("prompted"))
    code, seen = gateway_run(configured_gateway.removeprefix("https://"))
    assert code == 0
    assert seen == [configured_gateway]


def test_manifest_for_other_host_stops_before_login(gateway_run, capsys):
    code, seen = gateway_run("evil.example")
    assert code == 2
    assert seen == []
    assert "https://evil.example" in capsys.readouterr().err


@pytest.mark.parametrize("use_env", [False, True])
def test_configured_gateway_replaces_default(gateway_run, monkeypatch, use_env):
    options = []
    if use_env:
        monkeypatch.setenv("SDC_GATEWAY", "https://staging.example")
    else:
        options = ["--gateway", "https://staging.example"]
    code, seen = gateway_run("staging.example", *options)
    assert code == 0
    assert seen == ["https://staging.example"]


@pytest.mark.parametrize(
    "gateway", ["http://staging.example", "https://staging.example/x"]
)
def test_invalid_gateway_setting_is_refused(gateway_run, gateway):
    code, seen = gateway_run("staging.example", "--gateway", gateway)
    assert code == 2
    assert seen == []
