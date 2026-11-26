"""Read credential-free manifests and constrain destinations and local filenames."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET


class DownloadError(Exception):
    """An actionable error safe to display without credentials or signed URLs."""

    exit_code = 1


class ConfigurationError(DownloadError):
    """Invalid command configuration or manifest."""

    exit_code = 2


class AuthenticationError(DownloadError):
    """Login failed or the gateway refused the credential."""

    exit_code = 3


class DownloadUnavailableError(DownloadError):
    """The gateway download no longer exists or has expired."""

    exit_code = 4


def origin(url):
    """Return a normalized HTTPS origin, rejecting embedded credentials."""
    parsed = urlsplit(url)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.fragment
        or any(ord(c) < 33 for c in url)
    ):
        raise DownloadError(
            "Only HTTPS URLs without embedded credentials are supported."
        )
    return f"https://{parsed.netloc.lower()}"


@dataclass(frozen=True)
class Entry:
    """One immutable gateway reference and optional authoritative file metadata."""

    url: str
    filename: str
    size: int | None = None
    checksum: dict | None = None


METALINK_NS = "{urn:ietf:params:xml:ns:metalink}"
# The legacy Python portal uses /api; the agreed gateway API starts at /v1.
# IDs are opaque URL-safe segments, not necessarily UUIDs or 32-character hex.
FILE_PATH = re.compile(
    r"/(?:api/)?v1/downloads/(?P<download>[A-Za-z0-9_~.-]+)/files/(?P<number>[1-9][0-9]*)"
)
CHECKSUM_LENGTHS = {"sha256": 64, "sha512": 128, "sha1": 40, "md5": 32, "adler32": 8}


def _metalink_row(element):
    urls = element.findall(METALINK_NS + "url")
    if len(urls) != 1:
        raise ValueError()
    check = element.find(METALINK_NS + "hash")
    size = element.findtext(METALINK_NS + "size")
    return {
        "url": urls[0].text,
        "filename": element.get("name"),
        "size": int(size) if size is not None else None,
        "checksum": {"algorithm": check.get("type"), "value": check.text}
        if check is not None
        else None,
    }


def _read_rows(content):
    """Read Metalink 4, NDJSON or plain URL rows without resolving XML entities."""
    if content.startswith("<"):
        if "<!DOCTYPE" in content.upper() or "<!ENTITY" in content.upper():
            raise ValueError()
        root = ET.fromstring(content)
        if root.tag != METALINK_NS + "metalink":
            raise ValueError()
        return [_metalink_row(e) for e in root.findall(METALINK_NS + "file")]
    lines = [line.strip() for line in content.splitlines() if line.strip()]
    if content.startswith("{"):
        return [json.loads(line) for line in lines]
    return [{"url": line} for line in lines]


def _check_url(url):
    gateway = origin(url)
    parsed = urlsplit(url)
    match = FILE_PATH.fullmatch(parsed.path)
    if parsed.query or not match or match["download"] in (".", ".."):
        raise ValueError()
    return gateway, match["download"], match["number"]


def _check_name(name, taken):
    if (
        not isinstance(name, str)
        or not name.isprintable()
        or len(name.encode()) > 220
        or name in (".", "..")
        or name.startswith(".")
        or re.search(r"[\\/:\x00-\x1f\x7f]", name)
        or name.endswith((".", " "))
        or name.casefold() in taken
    ):
        raise ValueError()


def _check_size(size):
    if size is not None and (type(size) is not int or size < 0):
        raise ValueError()


def _check_checksum(check):
    if check is None:
        return
    if not isinstance(check, dict):
        raise TypeError()
    length = CHECKSUM_LENGTHS.get(check["algorithm"])
    if length is None or not re.fullmatch(f"[a-fA-F0-9]{{{length}}}", check["value"]):
        raise ValueError()


def load_manifest(path):
    """Load and validate entries from NDJSON, Metalink 4 or a gateway URL list."""
    return parse_manifest(Path(path).read_text(encoding="utf-8"))


def parse_manifest(content):
    """Validate manifest text from a local file or authenticated gateway response."""
    content = content.strip()
    if not content:
        raise DownloadError("The manifest is empty.")
    try:
        entries, seen, names, gateways = [], set(), set(), set()
        for row in _read_rows(content):
            url = row["url"]
            gateway, download, number = _check_url(url)
            gateways.add(gateway)
            if url in seen:
                continue
            seen.add(url)
            name = row.get("filename") or f"download-{download}-{number}"
            _check_name(name, names)
            names.add(name.casefold())
            size, check = row.get("size"), row.get("checksum")
            _check_size(size)
            _check_checksum(check)
            entries.append(Entry(url, name, size, check))
        if not entries or len(gateways) != 1:
            raise ValueError()
        return entries, gateways.pop()
    except (ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        raise DownloadError(
            "Invalid manifest: check gateway URLs, metadata and unique safe filenames."
        ) from None
