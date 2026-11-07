Getting started
===============

Install
-------

This release supports Python 3.12+ on Linux and macOS (Windows users can use
WSL). Install the published package in an isolated environment::

    uv tool install --python 3.12 ctao-sdc-download

During development, before this feature has been published, install the checkout::

    python -m pip install -e '.[test]'

Download a basket
-----------------

In the portal, select a basket and click **Create download**. Review the included
and unavailable files, then click **Save manifest**. This freezes the selection;
subsequent basket changes do not change that download.

Run the package with the saved manifest::

    sdc-download ctao-download-DOWNLOAD_ID.ndjson --output-dir ./ctao-data

Confirm the portal hostname when prompted. On first login, open the displayed
IAM link in a browser and enter the short code. The package subsequently renews
its gateway access token using a refresh credential stored only on your machine.
No browser session cookie is copied into the package.

Five files download at once by default. Use ``--jobs 1`` for sequential downloads
or ``--jobs N`` for a different concurrency. ``--attempts`` defaults to 3. Server
rate limits still apply; the client respects ``Retry-After`` responses.

Rerun the same command after an interruption. Completed files are verified and
skipped; partial files resume through a fresh gateway request when a strong ETag
or a catalogue checksum makes resume safe. Otherwise the partial file restarts.
Unknown pre-existing files are never overwritten. If the download has expired,
create a new one in the portal.

The manifest contains gateway URLs, archive filenames and available integrity
metadata, never credentials or storage paths. NDJSON is recommended. Metalink 4
and plain URL lists are also supported; URL lists lack archive filenames and
checksums, so the client uses stable download/file identifiers as filenames.
Ambiguous duplicate filenames are rejected rather than overwriting data.

Integrity and reports
---------------------

The package verifies catalogue checksums and exact byte lengths when available.
ObsCore ``access_estsize`` is an estimate and is not used as an exact size.
When the catalogue has no checksum, the report explicitly records that no
catalogue checksum was verified. A local SHA-256 receipt detects later changes
to completed files, but is not proof of the remote file's authenticity.

Each run writes a ``download-report-*.json`` with the package version, manifest
name, UTC execution times and per-file results. It contains no access tokens,
refresh credentials or redirected storage URLs. Hidden ``.sdc-*`` files in the
output folder hold partial files, locks and verification receipts.

Credentials and unattended use
------------------------------

Refresh credentials are stored under ``~/.config/sdc-download`` in owner-only
files (0600) inside a private directory (0700). ``SDC_CONFIG_DIR`` changes that
location. Treat this directory as private; deleting its files signs the local
client out, but does not revoke credentials already issued by IAM. Use IAM's
revocation controls if a machine or credential is compromised. Avoid running
multiple device-login clients simultaneously against the same credential cache.

A pipeline can supply a gateway token in ``SDC_TOKEN`` or use an existing
``oidc-agent`` account::

    sdc-download manifest.ndjson --gateway https://portal.example --non-interactive
    sdc-download manifest.ndjson --gateway https://portal.example --oidc-agent my-account

Supply ``SDC_TOKEN`` through the pipeline's secret handling, never as a command
argument. An explicit ``--gateway`` (or ``SDC_GATEWAY``) is required for
unattended runs and external tokens so an untrusted manifest cannot send a token
to another host. The token's identity must own the frozen download; a different
service account cannot download somebody else's manifest.

TLS verification is always enabled. For a development/private CA, use
``--ca-file path/to/ca.pem`` or ``REQUESTS_CA_BUNDLE``. Automatic proxy and
``.netrc`` authentication are disabled to prevent ambient credentials from
being sent to storage. The gateway bearer is removed on the first redirect,
including same-origin redirects. Storage URLs exist only in memory during a
transfer; a retry always begins at the gateway.
