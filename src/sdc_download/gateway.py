"""Fetch a fresh manifest from the pinned gateway without following redirects."""

import re

import requests

from .manifest import (
    AuthenticationError,
    ConfigurationError,
    DownloadError,
    DownloadUnavailableError,
    parse_manifest,
)


def download_id(value):
    """Accept a single opaque URL-safe download identifier."""
    if not re.fullmatch(r"[A-Za-z0-9_~.-]+", value) or value in (".", ".."):
        raise ConfigurationError(
            "Invalid download ID: expected one URL-safe identifier."
        )
    return value


def fetch_manifest(credentials, identifier, backoff, ca=True, attempts=3):
    """Reload the protected manifest on every invocation, keeping tokens at the gateway."""
    url = credentials.gateway + "/v1/downloads/" + download_id(identifier) + "/manifest"
    token = credentials.token()
    refreshed = False
    failures = 0
    with requests.Session() as session:
        session.trust_env = False
        while failures < attempts:
            backoff.wait()
            try:
                session.cookies.clear()
                with session.get(
                    url,
                    headers={
                        "Authorization": "Bearer " + token,
                        "Accept": "application/x-ndjson",
                    },
                    timeout=(15, 60),
                    verify=ca,
                    allow_redirects=False,
                ) as response:
                    status = response.status_code
                    if status == 401 and not refreshed:
                        token = credentials.token(rejected=token)
                        refreshed = True
                        continue
                    action = _response_action(response, backoff)
                    if action == "pause":
                        continue
                    if action == "retry":
                        failures += 1
                        continue
                    return _manifest_entries(
                        response.text, credentials.gateway, identifier
                    )
            except requests.RequestException:
                failures += 1
    raise DownloadError("Could not fetch the manifest securely; rerun to retry.")


def _response_action(response, backoff):
    """Classify a manifest response after the one permitted credential refresh."""
    status = response.status_code
    if status in (401, 403):
        raise AuthenticationError("Gateway refused the download credential.")
    if status in (404, 410):
        raise DownloadUnavailableError(
            "Download unknown or expired; create a new download."
        )
    if status in (429, 503):
        backoff.defer(response.headers.get("Retry-After"))
        return "pause"
    if status in (408, 425, 500, 502, 504):
        return "retry"
    if status != 200:
        raise DownloadError("Gateway could not provide the manifest.")
    return "complete"


def _manifest_entries(content, expected_gateway, identifier):
    """Require every manifest entry to belong to the requested download."""
    try:
        entries, gateway = parse_manifest(content)
    except DownloadError as exc:
        raise ConfigurationError(str(exc)) from None
    if gateway != expected_gateway or any(
        entry.url.split("/downloads/", 1)[1].split("/", 1)[0] != identifier
        for entry in entries
    ):
        raise ConfigurationError(
            "Manifest does not match the requested gateway and download ID."
        )
    return entries
