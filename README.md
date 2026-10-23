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

Running `sdc-download` without arguments also displays help. Manifest loading,
authentication, and file downloads are not available yet.

See [Getting started](docs/getting-started.rst) for the full setup instructions.

## Development

Install prek and set up the Git hooks:

```sh
uv tool install prek
prek install -f
prek run --all-files
```
