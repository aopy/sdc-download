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
