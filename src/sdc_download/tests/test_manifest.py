import json

import pytest

from sdc_download.manifest import DownloadError, load_manifest

URL = "https://portal.example/api/v1/downloads/" + "a" * 32 + "/files/1"


def test_manifest_roundtrip(tmp_path):
    path = tmp_path / "manifest.ndjson"
    path.write_text(
        json.dumps({"url": URL, "filename": "dl3.fits.gz", "size": 42}) + "\n"
    )
    entries, gateway = load_manifest(path)
    assert gateway == "https://portal.example"
    assert entries[0].filename == "dl3.fits.gz"
    assert entries[0].size == 42


@pytest.mark.parametrize(
    "change",
    [
        {"url": URL.replace("https:", "http:")},
        {"url": URL + "?authz=secret"},
        {"url": URL.replace("/files/1", "/files/../2")},
        {"url": URL.replace("portal.example", "user:secret@portal.example")},
        {"filename": "../escape"},
        {"filename": "a/b"},
        {"filename": "a\\b"},
        {"filename": ".hidden"},
        {"filename": "a\n.fits"},
        {"size": -1},
        {"size": "3"},
        {"checksum": {"algorithm": "sha256", "value": "wrong"}},
    ],
)
def test_unsafe_manifest(tmp_path, change):
    path = tmp_path / "bad.ndjson"
    path.write_text(json.dumps({"url": URL, "filename": "dl3.fits", **change}))
    with pytest.raises(DownloadError):
        load_manifest(path)


def test_duplicates_and_collisions(tmp_path):
    path = tmp_path / "manifest.ndjson"
    row = {"url": URL, "filename": "dl3.fits"}
    path.write_text(json.dumps(row) + "\n" + json.dumps(row))
    assert len(load_manifest(path)[0]) == 1
    path.write_text(json.dumps(row) + "\n" + json.dumps({**row, "url": URL[:-1] + "2"}))
    with pytest.raises(DownloadError):
        load_manifest(path)


def test_metalink_and_url_list(tmp_path):
    path = tmp_path / "manifest"
    path.write_text(
        f'<metalink xmlns="urn:ietf:params:xml:ns:metalink"><file name="dl3.fits"><url>{URL}</url><size>12</size></file></metalink>'
    )
    assert load_manifest(path)[0][0].size == 12
    path.write_text(URL + "\n")
    assert load_manifest(path)[0][0].filename.endswith("-1")
    path.write_text("<!DOCTYPE evil><metalink/>")
    with pytest.raises(DownloadError):
        load_manifest(path)
