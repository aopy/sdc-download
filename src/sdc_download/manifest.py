"""Read credential-free manifests and constrain destinations and local filenames."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree as ET


class DownloadError(Exception):
    """An actionable error safe to display without credentials or signed URLs."""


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


def load_manifest(path):
    """Load NDJSON, Metalink 4, or a list of gateway URLs."""
    content = Path(path).read_text(encoding="utf-8").strip()
    if not content:
        raise DownloadError("The manifest is empty.")
    try:
        if content.startswith("<"):
            # No DTD/entity expansion or network-backed XML parsing.
            if "<!DOCTYPE" in content.upper() or "<!ENTITY" in content.upper():
                raise ValueError()
            root = ET.fromstring(content)
            ns = "{urn:ietf:params:xml:ns:metalink}"
            if root.tag != ns + "metalink":
                raise ValueError()
            rows = []
            for element in root.findall(ns + "file"):
                urls = element.findall(ns + "url")
                if len(urls) != 1:
                    raise ValueError()
                check = element.find(ns + "hash")
                size = element.findtext(ns + "size")
                rows.append(
                    {
                        "url": urls[0].text,
                        "filename": element.get("name"),
                        "size": int(size) if size is not None else None,
                        "checksum": {
                            "algorithm": check.get("type"),
                            "value": check.text,
                        }
                        if check is not None
                        else None,
                    }
                )
        elif content.startswith("{"):
            rows = [json.loads(line) for line in content.splitlines() if line.strip()]
        else:
            rows = [
                {"url": line.strip()} for line in content.splitlines() if line.strip()
            ]
        entries, seen, names, gateways = [], set(), set(), set()
        for row in rows:
            url = row["url"]
            gateways.add(origin(url))
            parsed = urlsplit(url)
            if parsed.query or not re.fullmatch(
                r"/api/v1/downloads/[a-f0-9]{32}/files/[1-9][0-9]*", parsed.path
            ):
                raise ValueError()
            if url in seen:
                continue
            seen.add(url)
            # URL lists deliberately lack archive names; use stable download/file IDs.
            name = (
                row.get("filename")
                or "download-"
                + parsed.path.split("/")[4]
                + "-"
                + parsed.path.rsplit("/", 1)[-1]
            )
            if (
                not isinstance(name, str)
                or not name.isprintable()
                or len(name.encode()) > 220
                or name in (".", "..")
                or name.startswith(".")
                or re.search(r"[\\/:\x00-\x1f\x7f]", name)
                or name.endswith((".", " "))
                or name.casefold() in names
            ):
                raise ValueError()
            names.add(name.casefold())
            size = row.get("size")
            if size is not None and (type(size) is not int or size < 0):
                raise ValueError()
            check = row.get("checksum")
            if check:
                lengths = {
                    "sha256": 64,
                    "sha512": 128,
                    "sha1": 40,
                    "md5": 32,
                    "adler32": 8,
                }
                algorithm = check["algorithm"]
                if algorithm not in lengths or not re.fullmatch(
                    "[a-fA-F0-9]{" + str(lengths[algorithm]) + "}", check["value"]
                ):
                    raise ValueError()
            entries.append(Entry(url, name, size, check))
        if not entries or len(gateways) != 1:
            raise ValueError()
        return entries, gateways.pop()
    except (ValueError, KeyError, TypeError, AttributeError, ET.ParseError):
        raise DownloadError(
            "Invalid manifest: check gateway URLs, metadata and unique safe filenames."
        ) from None
