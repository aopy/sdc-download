# `ctao-sdc-download`

Command-line tool for downloading CTAO SDC data

Docs: https://cta-computing.gitlab-pages.cta-observatory.org/suss/sdc-portal/sdc-download

## Getting started

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) 0.13.5 or
newer, then install the CLI in its own environment:

```sh
uv tool install --python 3.12 ctao-sdc-download
```

uv downloads Python 3.12 if needed. No virtual environment activation is required.
If the command is not found, run `uv tool update-shell` and restart your terminal.

Display help and check the installed version:

```sh
sdc-download --help
sdc-download --version
```

See [Getting started](docs/getting-started.rst) for the full setup instructions.

## Development

Install prek and set up the Git hooks:

```sh
uv tool install prek
prek install -f
prek run --all-files
```

## Authenticated manifest downloads

Create a download in the portal, save its token-free NDJSON manifest, then run:

```sh
sdc-download manifest.ndjson --output-dir ./ctao-data
```

The first run asks you to approve the portal hostname and sign in through IAM's
browser/device flow. Downloads use five workers by default (`--jobs 1` is
sequential), renew gateway credentials, retry transient failures, and resume
safe partial files. Gateway credentials are never forwarded to storage.

See [Getting started](docs/getting-started.rst) for installation, the
[User guide](docs/user-guide.rst) for credentials and verification, and
[Development](docs/development.rst) for local HTTPS setup.
This implementation requires a portal deployed with the matching manifest download API
and IAM client configuration; installing the CLI alone does not enable it.

Configure `SDC_GATEWAY` (or `--gateway`) before downloading; its production hostname is not yet agreed. The default IAM issuer is `https://indigo-iam.ctao-computing-aiv.zeuthen.desy.de`; override it with `SDC_ISSUER` or `--issuer` for another deployment. Use `sdc-download get DOWNLOAD_ID` when the gateway exposes the authenticated manifest endpoint; saved manifests remain supported.
