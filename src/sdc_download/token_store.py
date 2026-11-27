"""Prefer the operating-system keyring, with an owner-only file fallback."""

import json

import keyring
from keyring.errors import KeyringError

from .manifest import DownloadError


class TokenStore:
    """Store refresh credentials separately from manifests and access tokens."""

    service = "ctao-sdc-download"

    def __init__(self, path):
        """Use the existing gateway/client cache key for both storage backends."""
        self.path = path
        self.backend = None
        try:
            backend = keyring.get_keyring()
            # Accept OS stores only, never third-party plaintext keyring backends.
            if type(backend).__module__ in (
                "keyring.backends.macOS",
                "keyring.backends.SecretService",
                "keyring.backends.kwallet",
                "keyring.backends.Windows",
            ):
                self.backend = backend
        except (KeyringError, RuntimeError):
            pass

    def read(self):
        """Read a fallback/migration file first, otherwise the OS keyring."""
        from .credentials import private_read

        if self.path.exists() or self.path.is_symlink():
            return private_read(self.path)
        if self.backend:
            try:
                raw = self.backend.get_password(self.service, self.path.stem)
                value = json.loads(raw) if raw else {}
                if not isinstance(value, dict):
                    raise TypeError()
                return value
            except (KeyringError, RuntimeError):
                self.backend = None
            except (ValueError, TypeError):
                raise DownloadError(
                    "Invalid keyring credentials; sign in again."
                ) from None
        return {}

    def write(self, value):
        """Save rotation immediately; remove the old file only after keyring success."""
        from .credentials import private_write

        if self.backend:
            try:
                self.backend.set_password(
                    self.service, self.path.stem, json.dumps(value)
                )
            except (KeyringError, RuntimeError):
                self.backend = None
            else:
                # If removal fails, overwrite the old cache so it cannot shadow rotation.
                try:
                    self.path.unlink(missing_ok=True)
                except OSError:
                    private_write(self.path, value)
                return
        private_write(self.path, value)
