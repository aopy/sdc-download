User guide
==========

Download by ID or saved manifest
--------------------------------

Configure the gateway explicitly; its production hostname is not yet agreed.
The default IAM issuer is
``https://indigo-iam.ctao-computing-aiv.zeuthen.desy.de``.
Override the issuer for deployments using another IAM, for example::

    export SDC_GATEWAY=https://portal.example
    export SDC_ISSUER=https://iam.example/
    sdc-download get DOWNLOAD_ID --output-dir ./ctao-data
    sdc-download manifest.ndjson --output-dir ./ctao-data

``--gateway`` and ``--issuer`` override the corresponding environment variables.
For the issuer, the precedence is ``--issuer``, then ``SDC_ISSUER``, then the
built-in default. No gateway or issuer is taken on trust from a manifest.
The gateway metadata must confirm the configured issuer before the CLI contacts
IAM. A mismatch stops the command. Examples use placeholder addresses.

``get`` fetches ``/v1/downloads/DOWNLOAD_ID/manifest`` with the gateway bearer
credential on every run. It requires the authenticated manifest endpoint from
portal issue #135; gateways exposing only the browser-session manifest endpoint
must continue exporting saved manifests. The package does not fall back to a
browser cookie or follow a manifest redirect. Both invocation styles support
resuming previously downloaded files.

Transfers and retries
---------------------

Five files download at once by default. Use ``--jobs 1`` for sequential downloads
or ``--jobs N`` for a different concurrency, from 1 to 8. A higher value stops
the tool with an error before it contacts any host. ``--attempts`` defaults to 3. Server
rate limits still apply. HTTP 429 and 503 responses pause all workers using one
shared deadline, without consuming file attempts. ``Retry-After`` is honoured;
without a valid value, exponential back-off with jitter grows to at most five
minutes. The accumulated shared-pause budget is one hour per run, after which
the run stops transferring and reports failures. HTTP 404 is not retried.

Rerun the same command after an interruption. Completed files are verified and
skipped; partial files resume through a fresh gateway request when a strong ETag
or a catalogue/dCache checksum makes resume safe. Otherwise the partial file restarts.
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
Every file request carries ``Want-Digest: adler32``, including redirects and
range requests. The first supported dCache ``Digest`` is retained alongside the
partial file. Completed files, including resumed files, are checked first against
the manifest checksum, then against the dCache digest when present. A mismatch
with either supplied checksum discards the partial bytes and retries from zero.
The report's ``integrity`` field is ``manifest``, ``dcache_digest``, or ``unchecked``
when neither remote checksum was supplied. ADLER32 detects accidental corruption;
it is not a cryptographic authenticity check. A local SHA-256 receipt detects later changes
to completed files, but is not proof of the remote file's authenticity.

Each run writes a ``download-report-*.json`` with the package version, manifest
name, UTC execution times and per-file results. It contains no access tokens,
refresh credentials or redirected storage URLs. Hidden ``.sdc-*`` files in the
output folder hold partial files, locks and verification receipts.

Credentials and unattended use
------------------------------

Access tokens remain in memory. Refresh credentials prefer the OS keyring
(macOS Keychain, Windows credential storage, or supported Linux desktop stores).
If no supported keyring is available or writing it fails, the fallback is
unencrypted JSON under ``~/.config/sdc-download`` in owner-only files (0600)
inside a private directory (0700). ``SDC_CONFIG_DIR`` changes that fallback
location. A legacy file migrates after a successful keyring write.

Each successful refresh immediately stores the replacement refresh token. IAM,
not the CLI, must enforce the intended 24-hour lifetime and single-use rotation.
Treat fallback files and backups as credentials. Deleting a fallback file does
not remove a keyring credential; keyring entries use service
``ctao-sdc-download`` and the gateway/client cache key. Use OS keyring management
to remove those entries, and IAM controls to revoke issued credentials.
Avoid simultaneous CLI processes sharing the same refresh credential; refresh
serialization currently covers workers within one process only.

If saving a new credential fails, for example because the disk is full, the
current run keeps the new access and refresh credentials in memory and prints
one warning. The next run may require a new IAM login because the cached refresh
credential may already have been used. Correct the storage problem before relying
on unattended runs.

The device login requests ``openid offline_access`` and the gateway audience. Add
``--wlcg-groups`` to also request ``wlcg.groups``, which the IAM client must allow.
Changing this option asks for a new login.

A pipeline can supply a gateway token in ``SDC_TOKEN`` or use an existing
``oidc-agent`` account::

    sdc-download manifest.ndjson --gateway https://portal.example --non-interactive
    sdc-download manifest.ndjson --gateway https://portal.example --oidc-agent my-account

Supply ``SDC_TOKEN`` through the pipeline's secret handling, never as a command
argument. The tool sends a token only to the configured gateway: ``--gateway``,
then ``SDC_GATEWAY``; no production default is currently set. For example, use
``--gateway https://staging.example`` for a staging portal. A manifest with URLs
on another host stops the tool before the login, whatever the token source. The token's identity must own the frozen download; a different
service account cannot download somebody else's manifest.

TLS verification is always enabled. For a development/private CA, use
``--ca-file path/to/ca.pem`` or ``REQUESTS_CA_BUNDLE``. Automatic proxy and
``.netrc`` authentication are disabled to prevent ambient credentials from
being sent to storage. The gateway bearer is removed on the first redirect,
including same-origin redirects. Storage URLs exist only in memory during a
transfer; a retry always begins at the gateway.


Example manifest and dCache flow
--------------------------------

Download the :download:`example NDJSON manifest <examples/manifest.ndjson>`:

.. literalinclude:: examples/manifest.ndjson
   :language: json

This is illustrative: its gateway hostname and download ID are placeholders, not
a live downloadable dataset. Export a manifest from your portal for real use.
Each line is a separate JSON object. ``size: null`` and ``checksum: null`` mean
that the catalogue supplied no exact byte length or checksum.

The agreed route is ``https://GATEWAY/v1/downloads/DOWNLOAD_ID/files/NUMBER``.
Download IDs are opaque URL-safe identifiers, including short IDs and UUIDs.
The package also accepts ``/api/v1/downloads/...`` for compatibility with the
current Python portal. It preserves the supplied URL; it does not rewrite routes.
Plain URL lists derive filenames from the parsed download ID and file number.

For local testing, an exported line might look like this::

    {"url": "https://localhost:8443/api/v1/downloads/280e9c96870f41a4b1ac573f815fbace/files/1", "filename": "dl3-event-obs5000000001.fits.gz", "size": null, "checksum": null}

The manifest deliberately contains a gateway URL rather than a direct dCache URL.
After checking access, the gateway redirects the client to a dCache door, for
example a URL under ``https://webdav-cta.pic.es:8454/CTAO/Open-SDC/data/``.
The real object path comes from the server-side catalogue mapping, and the
redirect carries a short-lived storage credential. dCache may then redirect to
a storage pool. These transient URLs are not saved in the manifest or report.
Do not replace the manifest URL with a direct storage URL: the loader rejects it,
and doing so would bypass the gateway's authentication and refresh flow.


Exit codes
----------

* ``0``: every file is complete (see ``integrity`` for checksum coverage).
* ``1``: transfer, network or local output failure; rerun to resume.
* ``2``: invalid usage, manifest or configuration.
* ``3``: login failed or a download credential was refused.
* ``4``: gateway download unknown or expired; create a new download.
* ``130``: interrupted; rerun to resume.

For mixed file failures, the report gives each failure and the process returns
``4``, then ``3``, then ``2``, then ``1`` in that precedence. A storage-only 404 is
an individual file failure (``1``), rather than proof that the gateway snapshot
has expired. Reports contain no credentials or signed storage URLs.
