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

    assert result.returncode == 1
    assert "Could not read or write" in result.stderr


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
    assert main(arguments) == 1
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

    assert result.returncode == 1
    assert "Could not read or write" in result.stderr
