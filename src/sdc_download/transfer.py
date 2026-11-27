"""Bounded parallel transfers with gateway-only authentication and resumable files."""

import fcntl
import hashlib
import json
import math
import os
import random
import re
import stat
import tempfile
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urljoin

import requests

from .manifest import (
    AuthenticationError,
    DownloadError,
    DownloadUnavailableError,
    origin,
)


class RetryTransferError(Exception):
    """A transient network or service failure with a safe retry delay."""

    def __init__(self, delay=1):
        """Keep only a delay, never an exception containing a signed URL."""
        self.delay = delay


def retry_delay(value, fallback=1):
    """Interpret both HTTP Retry-After forms without shortening a server delay."""
    if not value:
        return fallback
    try:
        delay = float(value)
        return max(0, delay) if math.isfinite(delay) else fallback
    except ValueError:
        try:
            return max(
                0, (parsedate_to_datetime(value) - datetime.now(UTC)).total_seconds()
            )
        except (ValueError, TypeError, OverflowError):
            return fallback


MIN_PAUSE = 1  # seconds
INTERRUPTED_MESSAGE = "Download interrupted; rerun to resume."
REDIRECT_STATUSES = (301, 302, 303, 307, 308)


class SharedPauseError(Exception):
    """Retry after the run-wide back-off without spending a file attempt."""


class Backoff:
    """Coordinate rate-limit waits across workers, with a bounded total budget."""

    def __init__(self, stop, budget=3600):
        """Limit accumulated pauses to one hour by default."""
        self.stop = stop
        self.budget = budget
        self.lock = threading.Lock()
        self.until = 0.0
        self.total = 0.0
        self.level = 0
        self.exhausted = False

    def defer(self, value):
        """Extend one shared deadline rather than add each worker's wait."""
        with self.lock:
            now = time.monotonic()
            fallback = random.uniform(0.5, 1.0) * min(300, 2 ** min(self.level, 9))
            # A floor keeps "Retry-After: 0" from retrying at once without using budget.
            delay = max(MIN_PAUSE, retry_delay(value, fallback))
            deadline = now + delay
            extra = max(0, deadline - max(now, self.until))
            if self.total + extra > self.budget:
                self.exhausted = True
                raise DownloadError(
                    "Shared back-off budget exhausted; rerun to resume."
                )
            if now >= self.until:
                self.level += 1
            self.total += extra
            self.until = max(self.until, deadline)

    def wait(self):
        """Pause all workers, including active body transfers, until the deadline."""
        while True:
            with self.lock:
                if self.exhausted:
                    raise DownloadError(
                        "Shared back-off budget exhausted; rerun to resume."
                    )
                delay = self.until - time.monotonic()
            if self.stop.is_set() or (delay > 0 and self.stop.wait(delay)):
                raise DownloadError(INTERRUPTED_MESSAGE)
            if delay <= 0:
                return


def storage_digest(headers):
    """Read dCache's hexadecimal ADLER32 Digest, ignoring unsupported algorithms."""
    value = headers.get("Digest", "")
    for part in value.split(","):
        name, separator, digest = part.strip().partition("=")
        if separator and name.lower() == "adler32":
            digest = digest.strip().strip('"')
            if not re.fullmatch(r"[a-fA-F0-9]{1,8}", digest):
                raise DownloadError("Storage returned an invalid ADLER32 Digest.")
            return digest.lower().zfill(8)
    return None


def secure_open(path, flags):
    """Open a regular file without following a destination symlink."""
    if path.is_symlink():
        raise DownloadError("Refusing a symbolic link in the download directory.")
    fd = os.open(path, flags | getattr(os, "O_NOFOLLOW", 0), 0o600)
    if not stat.S_ISREG(os.fstat(fd).st_mode):
        os.close(fd)
        raise DownloadError("Download destination is not a regular file.")
    return fd


def atomic_json(path, value):
    """Replace local bookkeeping atomically using owner-only permissions."""
    fd, temporary = tempfile.mkstemp(prefix=".sdc-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(value, stream)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_json(path):
    """Read a sidecar without following symlinks; absent sidecars are empty."""
    try:
        with os.fdopen(secure_open(path, os.O_RDONLY)) as stream:
            return json.load(stream)
    except (FileNotFoundError, ValueError):
        return {}


def digest_file(path, algorithm="sha256"):
    """Compute an integrity digest in bounded memory."""
    if algorithm == "adler32":
        checksum = 1

        def update(chunk):
            nonlocal checksum
            checksum = zlib.adler32(chunk, checksum)

        def finish():
            return f"{checksum & 0xFFFFFFFF:08x}"
    else:
        digest = hashlib.new(algorithm, usedforsecurity=False)
        update, finish = digest.update, digest.hexdigest
    with os.fdopen(secure_open(path, os.O_RDONLY), "rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            update(chunk)
    return finish()


def verify(path, entry, *, sha256=None):
    """Verify metadata, reusing an already computed SHA-256 when available."""
    if entry.size is not None and path.stat().st_size != entry.size:
        return False
    if not entry.checksum:
        return True
    algorithm = entry.checksum["algorithm"]
    digest = (
        sha256
        if algorithm == "sha256" and sha256 is not None
        else digest_file(path, algorithm)
    )
    return digest.lower().zfill(8) == entry.checksum["value"].lower()


def reset_partial(partial, state_path):
    """Discard stale resume information so the next attempt starts from byte zero."""
    with os.fdopen(secure_open(partial, os.O_WRONLY | os.O_CREAT | os.O_TRUNC), "wb"):
        pass
    state_path.unlink(missing_ok=True)


RETRY_STATUSES = (408, 425, 429, 500, 502, 503, 504)


def _resume_headers(entry, partial, state, fingerprint):
    """Return the resume offset and request headers for this attempt."""
    offset = partial.stat().st_size if partial.exists() else 0
    # A checksum can validate a resumed object; otherwise require a strong ETag.
    if state.get("fingerprint") != fingerprint or not (
        entry.checksum or state.get("digest") or state.get("etag")
    ):
        offset = 0
    headers = {"Accept-Encoding": "identity", "Want-Digest": "adler32"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
        if state.get("etag"):
            headers["If-Range"] = state["etag"]
    return offset, headers


def _digest_if_complete(response, entry, partial, offset, expected_digest=None):
    """Return the digest when a 416 shows the partial file is already complete."""
    total = re.fullmatch(
        r"bytes \*/([0-9]+)", response.headers.get("Content-Range", "")
    )
    if total and int(total[1]) == offset and (entry.checksum or expected_digest):
        checksum = digest_file(partial)
        if verify(partial, entry, sha256=checksum) and (
            not expected_digest or digest_file(partial, "adler32") == expected_digest
        ):
            return checksum
    return None


def _body_range(response, status, offset, size):
    """Return (offset, length) of the body, or None for an unusable byte range."""
    if status == 206:
        match = re.fullmatch(
            r"bytes ([0-9]+)-([0-9]+)/([0-9]+)",
            response.headers.get("Content-Range", ""),
        )
        if (
            not match
            or int(match[1]) != offset
            or int(match[2]) < offset
            or int(match[2]) + 1 != int(match[3])
            or (size is not None and size != int(match[3]))
        ):
            return None
        return offset, int(match[3]) - offset
    # 200: If-Range failed or the server ignored Range, so replace the partial bytes.
    raw = response.headers.get("Content-Length")
    length = int(raw) if raw and raw.isdecimal() else None
    if size is not None and length is not None and size != length:
        raise DownloadError("Storage byte length differs from catalogue metadata.")
    return 0, length


def _strong_etag(headers):
    etag = headers.get("ETag", "")
    return etag if etag.startswith('"') and etag.endswith('"') else None


def _redirect_digest(response, first_digest):
    """Retain the first digest and close the response if a redirect contradicts it."""
    if response.status_code not in (200, 206, *REDIRECT_STATUSES):
        return first_digest
    try:
        current = storage_digest(response.headers)
        if first_digest and current and first_digest != current:
            raise RetryTransferError()
        return first_digest or current
    except (DownloadError, RetryTransferError):
        response.close()
        raise


def _redirect_destination(response, current_url):
    """Close the redirect and reject missing, insecure or credential-bearing targets."""
    location = response.headers.get("Location")
    response.close()
    if not location:
        raise DownloadError("A download redirect was missing its destination.")
    url = urljoin(current_url, location)
    origin(url)
    return url


def _check_body_response(response):
    """Reject permanent HTTP errors and unsupported content encoding."""
    status = response.status_code
    if status in (401, 403):
        raise AuthenticationError(
            "Storage refused the download credential; rerun to obtain a fresh one."
        )
    if status not in (200, 206):
        raise DownloadError(
            f"Download rejected (HTTP {status}); recreate the download or sign in again."
        )
    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
        raise DownloadError("Storage returned unsupported content encoding.")


def _body_metadata(response, entry, offset, state, partial, state_path, fingerprint):
    """Validate resumed ranges and retain the checksum before streaming bytes."""
    _check_body_response(response)
    status = response.status_code
    body = _body_range(response, status, offset, entry.size)
    etag = _strong_etag(response.headers)
    changed = status == 206 and state.get("etag") and etag and etag != state["etag"]
    if body is None or changed:
        reset_partial(partial, state_path)
        raise RetryTransferError()
    offset, length = body
    digest = storage_digest(response.headers)
    previous = state.get("digest") if state.get("fingerprint") == fingerprint else None
    if previous and digest and previous != digest:
        reset_partial(partial, state_path)
        raise RetryTransferError()
    digest = previous or digest
    return offset, length, etag, digest


@dataclass(frozen=True)
class FilePaths:
    """Local transfer files and the immutable manifest fingerprint they belong to."""

    destination: Path
    partial: Path
    sidecar: Path
    receipt: Path
    lock: Path
    fingerprint: str


def _file_paths(directory, entry):
    """Derive private bookkeeping filenames without exposing remote URLs."""
    tag = hashlib.sha256(entry.filename.encode()).hexdigest()
    prefix = ".sdc-" + tag
    fingerprint = hashlib.sha256(
        json.dumps([entry.url, entry.size, entry.checksum], sort_keys=True).encode()
    ).hexdigest()
    return FilePaths(
        directory / entry.filename,
        directory / (prefix + ".part"),
        directory / (prefix + ".json"),
        directory / (prefix + ".done.json"),
        directory / (prefix + ".lock"),
        fingerprint,
    )


class Downloader:
    """Download independent files using a fixed worker pool and per-file retries."""

    def __init__(self, credentials, output_dir, *, jobs=5, attempts=3, ca=True):
        """Configure concurrency, retries, verified TLS and cooperative cancellation."""
        self.credentials = credentials
        self.directory = Path(output_dir)
        self.directory.mkdir(parents=True, exist_ok=True)
        self.jobs = jobs
        self.attempts = attempts
        self.ca = ca
        self.stop = threading.Event()
        self.backoff = Backoff(self.stop)

    def _request_response(self, session, url, headers, token, gateway):
        """Make one request without cookies or ambient storage credentials."""
        self.backoff.wait()
        request_headers = dict(headers)
        if gateway:
            request_headers["Authorization"] = "Bearer " + token
        session.cookies.clear()
        return session.get(
            url,
            headers=request_headers,
            stream=True,
            allow_redirects=False,
            timeout=(15, 60),
            verify=self.ca,
        )

    def _check_response(self, response, gateway):
        """Close rejected responses before pausing or reporting gateway failures."""
        if response.status_code in (429, 503):
            delay = response.headers.get("Retry-After")
            response.close()
            self.backoff.defer(delay)
            raise SharedPauseError()
        if gateway and response.status_code in (401, 403, 404, 410):
            status = response.status_code
            response.close()
            if status in (404, 410):
                raise DownloadUnavailableError(
                    "Download unknown or expired; create a new download."
                )
            raise AuthenticationError("Gateway refused the download credential.")

    def _response(self, session, entry, headers):
        """Start at the gateway and strip its bearer on the first redirect."""
        token = self.credentials.token()
        url = entry.url
        gateway = True
        refreshed = False
        first_digest = None
        for _ in range(8):
            response = self._request_response(session, url, headers, token, gateway)
            if gateway and response.status_code == 401 and not refreshed:
                response.close()
                token = self.credentials.token(rejected=token)
                refreshed = True
                continue
            self._check_response(response, gateway)
            first_digest = _redirect_digest(response, first_digest)
            if response.status_code in REDIRECT_STATUSES:
                url = _redirect_destination(response, url)
                gateway = False
                continue
            if first_digest:
                response.headers["Digest"] = "adler32=" + first_digest
            return response
        raise DownloadError("Too many download redirects.")

    def _write_body(self, response, partial, offset):
        flags = os.O_WRONLY | os.O_CREAT | (os.O_APPEND if offset else os.O_TRUNC)
        received = 0
        with os.fdopen(secure_open(partial, flags), "ab" if offset else "wb") as stream:
            for chunk in response.iter_content(chunk_size=1024 * 1024):
                if self.stop.is_set():
                    raise DownloadError(INTERRUPTED_MESSAGE)
                self.backoff.wait()
                stream.write(chunk)
                received += len(chunk)
            stream.flush()
            os.fsync(stream.fileno())
        return received

    def _attempt(self, session, entry, partial, state_path, fingerprint):
        state = read_json(state_path)
        offset, headers = _resume_headers(entry, partial, state, fingerprint)
        with self._response(session, entry, headers) as response:
            status = response.status_code
            if status in (429, 503):
                self.backoff.defer(response.headers.get("Retry-After"))
                raise SharedPauseError()
            if status in RETRY_STATUSES:
                raise RetryTransferError(
                    retry_delay(response.headers.get("Retry-After"))
                )
            if status == 416 and offset:
                checksum = _digest_if_complete(
                    response, entry, partial, offset, state.get("digest")
                )
                if checksum:
                    return checksum
                # Unknown/inconsistent completion: restart through gateway next attempt.
                reset_partial(partial, state_path)
                raise RetryTransferError()
            offset, length, etag, digest = _body_metadata(
                response, entry, offset, state, partial, state_path, fingerprint
            )
            atomic_json(
                state_path, {"fingerprint": fingerprint, "etag": etag, "digest": digest}
            )
            received = self._write_body(response, partial, offset)
            if length is not None and received != length:
                raise RetryTransferError()
            checksum = digest_file(partial)
            if not verify(partial, entry, sha256=checksum) or (
                digest and digest_file(partial, "adler32") != digest
            ):
                # Discard corrupt content before trying again, never append to it.
                reset_partial(partial, state_path)
                raise RetryTransferError()
            return checksum

    def _existing_file(self, entry, files):
        """Accept existing bytes only with a matching checksum or local receipt."""
        if entry.checksum and verify(files.destination, entry):
            integrity = "manifest"
        else:
            saved = read_json(files.receipt)
            if not (
                saved.get("fingerprint") == files.fingerprint
                and saved.get("sha256") == digest_file(files.destination)
                and verify(files.destination, entry)
            ):
                raise DownloadError(
                    "An unverified file already exists; choose another output directory."
                )
            integrity = saved.get("integrity", "unchecked")
        return {
            "filename": entry.filename,
            "status": "existing_verified",
            "integrity": integrity,
            "bytes": files.destination.stat().st_size,
        }

    def _publish_file(self, entry, files, checksum):
        """Publish verified bytes atomically without overwriting an existing file."""
        os.link(files.partial, files.destination, follow_symlinks=False)
        files.partial.unlink()
        digest = read_json(files.sidecar).get("digest")
        integrity = "unchecked"
        if entry.checksum:
            integrity = "manifest"
        elif digest:
            integrity = "dcache_digest"
        files.sidecar.unlink(missing_ok=True)
        atomic_json(
            files.receipt,
            {
                "fingerprint": files.fingerprint,
                "sha256": checksum,
                "integrity": integrity,
                "digest": digest,
            },
        )
        return {
            "filename": entry.filename,
            "status": "downloaded",
            "bytes": files.destination.stat().st_size,
            "catalogue_checksum_verified": bool(entry.checksum),
            "integrity": integrity,
        }

    def _transfer_file(self, session, entry, files):
        """Retry transient failures; shared throttling never consumes attempts."""
        attempt = 0
        while attempt < self.attempts:
            self.backoff.wait()
            try:
                checksum = self._attempt(
                    session, entry, files.partial, files.sidecar, files.fingerprint
                )
                return self._publish_file(entry, files, checksum)
            except SharedPauseError:
                continue
            except (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.ChunkedEncodingError,
                ConnectionResetError,
                ConnectionAbortedError,
                BrokenPipeError,
                RetryTransferError,
            ) as exc:
                delay = (
                    exc.delay
                    if isinstance(exc, RetryTransferError)
                    else min(2**attempt, 30)
                )
                attempt += 1
                if attempt == self.attempts:
                    raise DownloadError(
                        "Transfer failed after retries; rerun to resume."
                    ) from None
                if self.stop.wait(delay):
                    raise DownloadError(INTERRUPTED_MESSAGE) from None
        raise DownloadError("Transfer did not complete.")

    def _file(self, entry):
        """Hold the per-file advisory lock through verification and publishing."""
        files = _file_paths(self.directory, entry)
        with os.fdopen(secure_open(files.lock, os.O_RDWR | os.O_CREAT), "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise DownloadError(
                    "Another process is already downloading this filename."
                ) from None
            if files.destination.exists() or files.destination.is_symlink():
                return self._existing_file(entry, files)
            with requests.Session() as session:
                session.trust_env = (
                    False  # Prevent .netrc credentials going to storage.
                )
                return self._transfer_file(session, entry, files)

    def _safe_file(self, entry):
        try:
            return self._file(entry)
        except DownloadError as exc:
            return {
                "filename": entry.filename,
                "status": "failed",
                "message": str(exc),
                "exit_code": exc.exit_code,
            }
        except (OSError, ValueError, requests.RequestException):
            # Exception strings can contain signed storage URLs: never print them.
            return {
                "filename": entry.filename,
                "status": "failed",
                "message": "Local file or secure connection error.",
            }

    def run(self, entries):
        """Download in parallel and return deterministic, credential-free results."""
        # Obtain credentials on the main thread so interactive login appears once.
        self.credentials.token()
        results = {}
        with ThreadPoolExecutor(max_workers=self.jobs) as executor:
            pending = {
                executor.submit(self._safe_file, entry): index
                for index, entry in enumerate(entries)
            }
            try:
                for future in as_completed(pending):
                    result = future.result()
                    results[pending[future]] = result
                    print(f"{result['filename']}: {result['status']}", flush=True)
            except KeyboardInterrupt:
                self.stop.set()
                for future in pending:
                    future.cancel()
                raise
        return [results[index] for index in range(len(entries))]
