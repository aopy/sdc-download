"""OAuth device login and refresh, isolated from storage requests and manifests."""

import hashlib
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

from .manifest import AuthenticationError, ConfigurationError, DownloadError, origin
from .token_store import TokenStore

DEFAULT_ISSUER = "https://indigo-iam.ctao-computing-aiv.zeuthen.desy.de"


def private_write(path, data):
    """Persist credentials with an actionable, credential-free filesystem error."""
    try:
        _private_write(path, data)
    except OSError:
        raise DownloadError(
            "Could not save login credentials. Set SDC_CONFIG_DIR to a writable "
            "private directory owned by you, then sign in again."
        ) from None


def _private_write(path, data):
    """Atomically write an owner-only credential file without following symlinks."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    mode = path.parent.stat().st_mode
    if path.parent.is_symlink() or mode & 0o077:
        raise DownloadError("Credential directory must be private (permissions 0700).")
    fd, temporary = tempfile.mkstemp(prefix=".credentials-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(data, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def private_read(path):
    """Read only regular owner-only credential files."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except FileNotFoundError:
        return {}
    with os.fdopen(fd) as stream:
        info = os.fstat(stream.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_mode & 0o077
            or (hasattr(os, "getuid") and info.st_uid != os.getuid())
        ):
            raise DownloadError(
                "Credential file permissions must be 0600 and owned by you."
            )
        value = json.load(stream)
        if not isinstance(value, dict):
            raise DownloadError(
                "Invalid credential cache; remove it and sign in again."
            )
        return value


class Credentials:
    """Supply gateway access tokens; serialize refreshes across download workers."""

    def __init__(
        self,
        gateway,
        *,
        client_id="sdc-download",
        ca=True,
        non_interactive=False,
        agent=None,
        groups=False,
        cache_dir=None,
        issuer=None,
    ):
        """Bind all credentials and discovery to an explicitly trusted gateway."""
        self.gateway = gateway
        self.issuer = issuer or os.environ.get("SDC_ISSUER") or DEFAULT_ISSUER
        self.client_id = client_id
        self.scope = "openid offline_access" + (" wlcg.groups" if groups else "")
        self.ca = ca
        self.non_interactive = non_interactive
        self.agent = agent
        self.lock = threading.Lock()
        self.session = requests.Session()
        # Disable ambient netrc credentials, proxy credentials and cookie forwarding.
        self.session.trust_env = False
        root = Path(
            cache_dir
            or os.environ.get(
                "SDC_CONFIG_DIR", Path.home() / ".config" / "sdc-download"
            )
        )
        self.path = root / (
            hashlib.sha256((gateway + client_id).encode()).hexdigest() + ".json"
        )
        self.store = TokenStore(self.path)
        self.state = {}
        self.metadata = None
        self._cache_warning_shown = False

    def close(self):
        """Close the identity-service connection pool."""
        self.session.close()

    def _request(self, method, url, **kwargs):
        origin(url)
        try:
            self.session.cookies.clear()
            response = self.session.request(
                method, url, timeout=30, verify=self.ca, allow_redirects=False, **kwargs
            )
            if response.status_code not in (200, 400):
                raise DownloadError(
                    "Identity service is unavailable or rejected the request."
                )
            data = response.json()
            if not isinstance(data, dict):
                raise TypeError()
            return data
        except (requests.RequestException, ValueError, TypeError):
            raise DownloadError(
                "Could not contact the identity service securely."
            ) from None

    def _discover(self):
        if not self.issuer:
            raise ConfigurationError(
                "Configure the trusted IAM issuer with --issuer or SDC_ISSUER."
            )
        origin(self.issuer)
        resource = self._request(
            "GET", self.gateway + "/.well-known/oauth-protected-resource"
        )
        servers = resource.get("authorization_servers")
        if (
            resource.get("resource") != self.gateway
            or not isinstance(servers, list)
            or len(servers) != 1
            or not isinstance(servers[0], str)
        ):
            raise DownloadError("Invalid gateway authentication metadata.")
        issuer = resource["authorization_servers"][0]
        if not self.issuer or issuer.rstrip("/") != self.issuer.rstrip("/"):
            raise ConfigurationError(
                "Gateway issuer does not match the configured --issuer / SDC_ISSUER."
            )
        issuer_origin = origin(issuer)
        metadata = self._request(
            "GET", issuer.rstrip("/") + "/.well-known/openid-configuration"
        )
        if metadata.get("issuer") != issuer:
            raise DownloadError("Identity issuer does not match discovery metadata.")
        for name in ("device_authorization_endpoint", "token_endpoint"):
            if origin(metadata.get(name, "")) != issuer_origin:
                raise DownloadError(
                    "Identity endpoints must use the configured issuer origin."
                )
        self.metadata = metadata
        cached = self.store.read()
        if (
            cached.get("issuer") == issuer
            and cached.get("gateway") == self.gateway
            and cached.get("client_id") == self.client_id
            # A refresh token keeps the scope of the login that created it.
            and cached.get("scope") == self.scope
        ):
            self.state = cached

    def _accept(self, result):
        if (
            not isinstance(result.get("access_token"), str)
            or not result["access_token"]
            or not isinstance(result.get("token_type"), str)
            or result["token_type"].lower() != "bearer"
        ):
            raise DownloadError("Invalid token response from identity service.")
        try:
            lifetime = int(result["expires_in"])
            if lifetime <= 0:
                raise ValueError()
        except (KeyError, TypeError, ValueError):
            raise DownloadError(
                "Identity service did not provide a valid token expiry."
            ) from None
        refresh = result.get("refresh_token") or self.state.get("refresh_token")
        self.state = {
            "gateway": self.gateway,
            "client_id": self.client_id,
            "scope": self.scope,
            "issuer": self.metadata["issuer"],
            "access_token": result["access_token"],
            "expires_at": time.time() + lifetime,
            "refresh_token": refresh,
        }
        self._save_cache()
        return result["access_token"]

    def _save_cache(self):
        # A rotated refresh token must remain usable in memory even if disk is full.
        try:
            self.store.write(
                {
                    key: value
                    for key, value in self.state.items()
                    if key not in ("access_token", "expires_at")
                },
            )
        except (DownloadError, OSError):
            if not self._cache_warning_shown:
                print(
                    "Warning: could not save login credentials. This run can continue, "
                    "but the next run may require a new login. Check SDC_CONFIG_DIR "
                    "permissions and available disk space.",
                    file=sys.stderr,
                )
                self._cache_warning_shown = True

    def _login(self):
        if self.non_interactive or not sys.stdin.isatty():
            raise DownloadError(
                "Sign in interactively first, or provide SDC_TOKEN / --oidc-agent."
            )
        data = self._request(
            "POST",
            self.metadata["device_authorization_endpoint"],
            data={
                "client_id": self.client_id,
                "scope": self.scope,
                "audience": self.gateway,
            },
        )
        # OAuth errors are valid responses, not malformed device instructions.
        # Use fixed messages rather than displaying untrusted response contents.
        if "error" in data:
            if data["error"] == "invalid_scope":
                raise DownloadError(
                    "IAM rejected the requested scopes. The public download client "
                    f"must allow {self.scope.replace(' ', ', ')}; ask the IAM "
                    "administrator to enable them."
                )
            if data["error"] in ("invalid_client", "unauthorized_client"):
                raise DownloadError(
                    "IAM rejected the download client. Check --client-id and that "
                    "the device-code grant is enabled."
                )
            raise DownloadError("IAM rejected the device authorization request.")
        try:
            verification = data["verification_uri"]
            if origin(verification) != origin(self.metadata["issuer"]):
                raise ValueError()
            code = data["user_code"]
            if not isinstance(code, str) or not code.isprintable():
                raise ValueError()
            # Some IAM versions serialize the optional interval as null.
            interval_value = data.get("interval")
            interval = max(1, int(5 if interval_value is None else interval_value))
            deadline = time.monotonic() + int(data["expires_in"])
            device = data["device_code"]
        except (KeyError, TypeError, ValueError):
            raise DownloadError("Invalid device authorization response.") from None
        print(f"Sign in at {verification}\nEnter code: {code}", flush=True)
        while time.monotonic() < deadline:
            time.sleep(interval)
            result = self._request(
                "POST",
                self.metadata["token_endpoint"],
                data={
                    "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                    "device_code": device,
                    "client_id": self.client_id,
                    # IAM needs the intended resource on token requests too.
                    "audience": self.gateway,
                },
            )
            error = result.get("error")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            if error:
                raise DownloadError(
                    "Device login was denied or expired. Run the command again."
                )
            return self._accept(result)
        raise DownloadError("Device login expired. Run the command again.")

    def token(self, rejected=None):
        """Return a token, preserving configuration and authentication exit categories."""
        try:
            return self._token(rejected)
        except ConfigurationError:
            raise
        except DownloadError as exc:
            raise AuthenticationError(str(exc)) from None

    def _token(self, rejected=None):
        """Serialize refresh and device login across workers."""
        external = os.environ.get("SDC_TOKEN")
        if external:
            if rejected is not None:
                raise DownloadError(
                    "SDC_TOKEN was rejected; obtain a new gateway token."
                )
            return external
        with self.lock:
            if self.agent:
                return self._agent_token()
            if self.metadata is None:
                self._discover()
            if (
                self.state.get("access_token")
                and self.state.get("expires_at", 0) > time.time() + 30
                and (rejected is None or rejected != self.state["access_token"])
            ):
                return self.state["access_token"]
            refresh = self.state.get("refresh_token")
            if refresh:
                result = self._request(
                    "POST",
                    self.metadata["token_endpoint"],
                    data={
                        "grant_type": "refresh_token",
                        "refresh_token": refresh,
                        "client_id": self.client_id,
                        "audience": self.gateway,
                    },
                )
                if "error" not in result:
                    return self._accept(result)
                if result["error"] != "invalid_grant":
                    raise DownloadError(
                        "Identity service could not refresh the session. Retry later."
                    )
                self.state = {}
                self._save_cache()
            return self._login()

    def _agent_token(self):
        """Obtain a token from oidc-agent without exposing subprocess diagnostics."""
        try:
            result = subprocess.run(
                ["oidc-token", self.agent, "--audience", self.gateway],
                capture_output=True,
                text=True,
                timeout=30,
                check=True,
            )
            token = result.stdout.strip()
            if not token or any(c.isspace() for c in token):
                raise ValueError()
            return token
        except (OSError, ValueError, subprocess.SubprocessError):
            raise DownloadError(
                "Could not obtain a gateway token from oidc-agent."
            ) from None
