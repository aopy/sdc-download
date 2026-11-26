"""Keep tests isolated from the user's OS keyring and deployment configuration."""

import pytest


@pytest.fixture(autouse=True)
def isolated_credentials(monkeypatch):
    monkeypatch.setattr("keyring.get_keyring", lambda: None)
    monkeypatch.setenv("SDC_ISSUER", "https://iam.example/")
    monkeypatch.setenv("SDC_GATEWAY", "https://portal.example")
