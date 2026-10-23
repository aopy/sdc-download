# `ctao-sdc-download`

Command-line tool for downloading CTAO SDC data

Docs: https://cta-computing.gitlab-pages.cta-observatory.org/suss/sdc-portal/sdc-download

## Install

You can use the usual python package managers (uv, pixi, pip). For example with: `uv add ctao-sdc-download` or `pip install ctao-sdc-download`

## Usage

```sh
sdc-download --help
sdc-download --version
```

Running `sdc-download` without arguments also displays help.

## Development

Install prek and set up the Git hooks:

```sh
uv tool install prek
prek install -f
prek run --all-files
```
