import subprocess

import pytest

from sdc_download import __version__


@pytest.mark.parametrize("arguments", [[], ["--help"]])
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


def test_manifest_not_supported_yet():
    result = subprocess.run(
        ["sdc-download", "manifest.ndjson"], check=False, capture_output=True, text=True
    )

    assert result.returncode == 2
    assert "unrecognized arguments: manifest.ndjson" in result.stderr
