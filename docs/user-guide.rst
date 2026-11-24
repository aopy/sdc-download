User guide
==========

Transfers and retries
---------------------

Five files download at once by default. Use ``--jobs 1`` for sequential downloads
or ``--jobs N`` for a different concurrency, from 1 to 8. A higher value stops
the tool with an error before it contacts any host. ``--attempts`` defaults to 3. Server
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

Access tokens remain in memory. Refresh credentials are stored as unencrypted JSON under ``~/.config/sdc-download`` in owner-only
files (0600) inside a private directory (0700). ``SDC_CONFIG_DIR`` changes that
location. Treat this directory as private; deleting its files signs the local
client out, but does not revoke credentials already issued by IAM. Use IAM's
revocation controls if a machine or credential is compromised. Avoid running
multiple device-login clients simultaneously against the same credential cache.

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
then ``SDC_GATEWAY``, then the default built into the package, for example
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
