Getting started
===============

This release supports Python 3.12+ on Linux and macOS (Windows users can use WSL).
Install the published package in an isolated environment::

    uv tool install --python 3.12 ctao-sdc-download

For an unpublished checkout, see :doc:`development`.

Download a basket
-----------------

1. In the portal, choose a basket and click **Create download**.
2. Review the included and unavailable files, then click **Save manifest**.
3. Run the package with the saved manifest::

       sdc-download ctao-download-DOWNLOAD_ID.ndjson --output-dir ./ctao-data

Confirm the portal hostname. On first login, open the displayed IAM link in your
browser and enter the short code. If your deployment uses a different registered
client ID, add ``--client-id YOUR_REGISTERED_CLIENT_ID`` as supplied by its operator.

Five files download concurrently by default; use ``--jobs 1`` for sequential
transfers. At most 8 are allowed. Rerun the command after an interruption to resume safely where possible.
Each run writes a JSON report to the output directory.

The manifest contains no credentials. Login credentials are handled separately
and must remain private. See :doc:`user-guide` for manifest examples, integrity
checks, credential storage and unattended use.
