"""Command-line entry point for authenticated manifest downloads."""

import os
import ssl
import sys
from argparse import ArgumentParser, ArgumentTypeError
from datetime import UTC, datetime
from pathlib import Path

from ..credentials import DEFAULT_ISSUER, Credentials
from ..gateway import download_id, fetch_manifest
from ..manifest import ConfigurationError, DownloadError, load_manifest, origin
from ..transfer import Downloader, atomic_json
from ..version import __version__

MAX_JOBS = 8
# Placeholder: set to the production gateway origin before the first release.
DEFAULT_GATEWAY = None


def positive(value):
    """Parse a positive command-line integer."""
    number = int(value)
    if number < 1:
        raise ValueError("must be positive")
    return number


def jobs(value):
    """Parse the number of parallel transfers within the supported range."""
    number = int(value)
    if not 1 <= number <= MAX_JOBS:
        raise ArgumentTypeError(f"must be between 1 and {MAX_JOBS}")
    return number


def build_parser():
    """Create the command-line parser."""
    parser = ArgumentParser(
        prog="sdc-download",
        description="Download CTAO SDC data: sdc-download MANIFEST or sdc-download get DOWNLOAD_ID.",
        epilog="Exit codes: 0 complete; 1 incomplete, rerun to resume; 2 usage/configuration; "
        "3 login/token refused; 4 unknown/expired download; 130 interrupted, rerun to resume.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument(
        "manifest", help="saved manifest, or get followed by a download ID"
    )
    parser.add_argument("download_id", nargs="?")
    parser.add_argument(
        "--issuer",
        default=os.environ.get("SDC_ISSUER") or DEFAULT_ISSUER,
        help="trusted IAM issuer; also SDC_ISSUER (default: %(default)s)",
    )
    parser.add_argument("--output-dir", type=Path, default=Path("./ctao-data"))
    parser.add_argument(
        "--jobs",
        type=jobs,
        default=5,
        help=f"concurrent files, 1 to {MAX_JOBS} (default: 5)",
    )
    parser.add_argument("--attempts", type=positive, default=3)
    parser.add_argument(
        "--gateway",
        default=os.environ.get("SDC_GATEWAY") or DEFAULT_GATEWAY,
        help="HTTPS origin of the gateway; also SDC_GATEWAY (default: %(default)s)",
    )
    parser.add_argument("--client-id", default="sdc-download")
    parser.add_argument("--oidc-agent", metavar="ACCOUNT")
    parser.add_argument(
        "--wlcg-groups",
        action="store_true",
        help="also request the wlcg.groups scope at login",
    )
    parser.add_argument("--non-interactive", action="store_true")
    parser.add_argument(
        "--ca-file",
        default=os.environ.get("REQUESTS_CA_BUNDLE"),
        help="PEM CA bundle replacing the default trust bundle",
    )
    return parser


def _target(args):
    """Return the download ID, the manifest entries and the manifest's gateway."""
    if args.manifest == "get":
        if not args.download_id:
            raise ConfigurationError("get requires a download ID.")
        return download_id(args.download_id), None, None
    if args.download_id:
        raise ConfigurationError("Unexpected argument after the manifest filename.")
    try:
        entries, gateway = load_manifest(args.manifest)
    except (DownloadError, OSError, ValueError) as exc:
        raise ConfigurationError(
            "Could not read a valid local manifest; check its path and content."
        ) from exc
    return None, entries, gateway


def _check_ca(path):
    """Fail before login with an actionable error, not a download-file error."""
    try:
        ssl.create_default_context(cafile=path)
    except (OSError, ValueError):
        raise ConfigurationError(
            "Cannot load the CA certificate bundle. Check --ca-file or "
            "REQUESTS_CA_BUNDLE: the file must exist, be readable, and "
            "contain valid PEM CA certificates."
        ) from None


def _configured_gateway(args, manifest_gateway):
    """Validate the gateway and issuer settings and return the gateway origin."""
    if not args.gateway:
        raise ConfigurationError(
            "Configure --gateway or SDC_GATEWAY; the production address is not yet pinned."
        )
    try:
        gateway = origin(args.gateway)
        if args.issuer:
            origin(args.issuer)
    except (DownloadError, ValueError):
        raise ConfigurationError(
            "Gateway and issuer must be valid HTTPS addresses."
        ) from None
    if args.gateway.rstrip("/") != gateway:
        raise ConfigurationError("The gateway must be an HTTPS origin without a path.")
    if manifest_gateway and manifest_gateway != gateway:
        raise ConfigurationError(
            f"The manifest is for {manifest_gateway}, but the configured gateway is "
            f"{gateway}. Set --gateway or SDC_GATEWAY to change it."
        )
    if not args.issuer:
        raise ConfigurationError(
            "Configure the trusted IAM issuer with --issuer or SDC_ISSUER."
        )
    return gateway


def _write_report(args, identifier, started, results):
    report = args.output_dir / (
        "download-report-" + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + ".json"
    )
    atomic_json(
        report,
        {
            "tool": "ctao-sdc-download",
            "version": __version__,
            "manifest": Path(args.manifest).name if identifier is None else None,
            "download_id": identifier,
            "started_at": started,
            "finished_at": datetime.now(UTC).isoformat(),
            "results": results,
        },
    )
    print(f"Report: {report.resolve()}")


def _exit_code(results):
    codes = {item.get("exit_code", 1) for item in results if item["status"] == "failed"}
    return next((code for code in (4, 3, 2, 1) if code in codes), 0)


def _failure(exc):
    if isinstance(exc, DownloadError):
        print(exc, file=sys.stderr)
        return exc.exit_code
    print("Could not read or write local download files.", file=sys.stderr)
    return 1


def main(argv=None):
    """Authenticate to a trusted gateway and download a token-free manifest."""
    args = build_parser().parse_args(argv)
    credentials = None
    try:
        identifier, entries, manifest_gateway = _target(args)
        if args.ca_file:
            _check_ca(args.ca_file)
        gateway = _configured_gateway(args, manifest_gateway)
        if os.name != "posix":
            raise DownloadError(
                "This release requires Linux or macOS (Windows: use WSL)."
            )
        started = datetime.now(UTC).isoformat()
        credentials = Credentials(
            gateway,
            client_id=args.client_id,
            ca=args.ca_file or True,
            non_interactive=args.non_interactive,
            agent=args.oidc_agent,
            groups=args.wlcg_groups,
            issuer=args.issuer,
        )
        downloader = Downloader(
            credentials,
            args.output_dir,
            jobs=args.jobs,
            attempts=args.attempts,
            ca=args.ca_file or True,
        )
        if identifier is not None:
            entries = fetch_manifest(
                credentials,
                identifier,
                downloader.backoff,
                args.ca_file or True,
                args.attempts,
            )
        results = downloader.run(entries)
        _write_report(args, identifier, started, results)
        return _exit_code(results)
    except (DownloadError, OSError, ValueError) as exc:
        return _failure(exc)
    except KeyboardInterrupt:
        print("Interrupted. Rerun the same command to resume.", file=sys.stderr)
        return 130
    finally:
        if credentials:
            credentials.close()


if __name__ == "__main__":
    sys.exit(main())
