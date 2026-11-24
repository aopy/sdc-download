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


@pytest.mark.parametrize("prefix", ["/v1", "/api/v1"])
@pytest.mark.parametrize(
    "download_id",
    ["7f3c9a2e", "280e9c96-870f-41a4-b1ac-573f815fbace", "download_ABC-12"],
)
@pytest.mark.parametrize("format_name", ["urls", "ndjson", "metalink"])
def test_gateway_paths_and_opaque_ids(tmp_path, prefix, download_id, format_name):
    url = f"https://portal.example{prefix}/downloads/{download_id}/files/17"
    content = url
    if format_name == "ndjson":
        content = json.dumps({"url": url})
    elif format_name == "metalink":
        content = f'<metalink xmlns="urn:ietf:params:xml:ns:metalink"><file><url>{url}</url></file></metalink>'
    p = tmp_path / "manifest"
    p.write_text(content)
    items, gateway = load_manifest(p)
    assert gateway == "https://portal.example"
    assert items[0].url == url
    assert items[0].filename == f"download-{download_id}-17"


@pytest.mark.parametrize(
    "path",
    [
        "/v1/downloads/../files/1",
        "/v1/downloads/./files/1",
        "/v1/downloads/%2e%2e/files/1",
        "/v1/downloads/a%2fb/files/1",
        "/v1/downloads/id/files/0",
        "/v1/downloads/id/files/1/extra",
        "/CTAO/Open-SDC/data/dl3.fits.gz",
    ],
)
def test_reject_unsafe_or_non_gateway_paths(tmp_path, path):
    p = tmp_path / "manifest"
    p.write_text("https://portal.example" + path)
    with pytest.raises(DownloadError):
        load_manifest(p)


@pytest.mark.parametrize(
    "check", [{}, False, [], "sha256", {"algorithm": [], "value": "a"}]
)
def test_malformed_checksum(tmp_path, check):
    p = tmp_path / "manifest"
    p.write_text(json.dumps({"url": URL, "checksum": check}))
    with pytest.raises(DownloadError):
        load_manifest(p)


def test_documented_manifest_loads():
    from pathlib import Path

    example = Path(__file__).resolve().parents[3] / "docs/examples/manifest.ndjson"
    entries, gateway = load_manifest(example)
    assert gateway == "https://portal.example"
    assert entries[0].filename == "dl3-event-obs5000000001.fits.gz"
    assert entries[0].size is None
    assert entries[0].checksum is None
