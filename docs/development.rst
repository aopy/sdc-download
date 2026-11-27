Development and local testing
=============================

Install the checkout
--------------------

Before the new package release is published, activate your development environment
and install from the repository root::

    python -m pip install -e '.[test]'
    python -m pytest

The editable installation picks up source changes without reinstalling, but rerun
the installation command when dependencies change (this update adds ``keyring``).
The tests include a local HTTPS fixture and do not require a real IAM login.

Test against a local portal
---------------------------

Start the portal services and your HTTPS reverse proxy. With Caddy, a local-only
configuration can forward ``https://localhost:8443`` to the auth service::

    https://localhost:8443 {
        tls internal
        reverse_proxy http://127.0.0.1:8001
    }

Set the trusted local deployment before running the command::

    export SDC_GATEWAY=https://localhost:8443
    export SDC_ISSUER=https://indigo-iam.ctao-computing-aiv.zeuthen.desy.de

Export a fresh manifest from the basket. Use the actual public IAM client ID,
not the display name; enable the device-code and refresh-token grants and allow
``openid offline_access`` for that client, and ``wlcg.groups`` as well if users
run with ``--wlcg-groups``.

If the default credential directory is not writable, select a private directory
owned by you. For example on macOS::

    export SDC_CONFIG_DIR="$HOME/Library/Application Support/sdc-download"

Trust the local certificate authority
-------------------------------------

A browser trusting Caddy does not necessarily mean Python trusts it. Supply a
PEM bundle containing the standard public roots plus Caddy's local public root.
``--ca-file`` replaces the default trust bundle, so keep the public roots needed
for IAM and PIC as well. Never use the CA private key or disable TLS verification.

For a typical macOS Caddy installation, create a persistent bundle::

    python - <<'PYCODE'
    from pathlib import Path
    import certifi

    root = Path.home() / "Library/Application Support/Caddy/pki/authorities/local/root.crt"
    bundle = Path.home() / "Library/Application Support/sdc-download-tls/ca-bundle.pem"
    bundle.parent.mkdir(parents=True, exist_ok=True)
    bundle.write_bytes(Path(certifi.where()).read_bytes() + b"\n" + root.read_bytes())
    print(bundle)
    PYCODE

The Caddy data directory can differ between installations. Use the root belonging
to your running Caddy instance. Reuse the bundle while its CA remains valid and
unchanged. Rebuild it if Caddy's CA changes, the file is lost, or public CA updates
are needed; generating a new manifest does not require a new certificate bundle.
Avoid storing this configuration in ``/tmp``, which may be cleared on restart.

Run the CLI::

    sdc-download manifest.ndjson --output-dir ./ctao-data \
      --ca-file "$HOME/Library/Application Support/sdc-download-tls/ca-bundle.pem" \
      --client-id YOUR_REGISTERED_CLIENT_ID

Both legacy ``/api/v1/downloads/...`` and canonical ``/v1/downloads/...``
manifest URLs are accepted. ``get DOWNLOAD_ID`` additionally requires the
authenticated canonical manifest endpoint from portal issue #135. A production gateway
using a publicly trusted certificate normally needs no custom CA bundle.
