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


def main(argv=None):
    """Authenticate to a trusted gateway and download a token-free manifest."""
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
    args = parser.parse_args(argv)
    credentials = None
    try:
        identifier = None
        if args.manifest == "get":
            if not args.download_id:
                raise ConfigurationError("get requires a download ID.")
            identifier = download_id(args.download_id)
        elif args.download_id:
            raise ConfigurationError("Unexpected argument after the manifest filename.")
        entries = None
        if identifier is None:
            try:
                entries, gateway = load_manifest(args.manifest)
            except (DownloadError, OSError, ValueError) as exc:
                raise ConfigurationError(
                    "Could not read a valid local manifest; check its path and content."
                ) from exc
        if args.ca_file:
            # Fail before login with an actionable error, not a download-file error.
            try:
                ssl.create_default_context(cafile=args.ca_file)
            except (OSError, ValueError):
                raise ConfigurationError(
                    "Cannot load the CA certificate bundle. Check --ca-file or "
                    "REQUESTS_CA_BUNDLE: the file must exist, be readable, and "
                    "contain valid PEM CA certificates."
                ) from None
        if not args.gateway:
            raise ConfigurationError(
                "Configure --gateway or SDC_GATEWAY; the production address is not yet pinned."
            )
        try:
            configured_gateway = origin(args.gateway)
            if args.issuer:
                origin(args.issuer)
        except (DownloadError, ValueError):
            raise ConfigurationError(
                "Gateway and issuer must be valid HTTPS addresses."
            ) from None
        if args.gateway.rstrip("/") != configured_gateway:
            raise ConfigurationError(
                "The gateway must be an HTTPS origin without a path."
            )
        if identifier is not None:
            gateway = origin(args.gateway)
        if origin(args.gateway) != gateway:
            raise ConfigurationError(
                f"The manifest is for {gateway}, but the configured gateway is "
                f"{origin(args.gateway)}. Set --gateway or SDC_GATEWAY to change it."
            )
        if not args.issuer:
            raise ConfigurationError(
                "Configure the trusted IAM issuer with --issuer or SDC_ISSUER."
            )
        origin(args.issuer)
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
        report = args.output_dir / (
            "download-report-"
            + datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
            + ".json"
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
        codes = {
            item.get("exit_code", 1) for item in results if item["status"] == "failed"
        }
        return next((code for code in (4, 3, 2, 1) if code in codes), 0)
    except (DownloadError, OSError, ValueError) as exc:
        print(
            str(exc)
            if isinstance(exc, DownloadError)
            else "Could not read or write local download files.",
            file=sys.stderr,
        )
        return exc.exit_code if isinstance(exc, DownloadError) else 1
    except KeyboardInterrupt:
        print("Interrupted. Rerun the same command to resume.", file=sys.stderr)
        return 130
    finally:
        if credentials:
            credentials.close()


if __name__ == "__main__":
    sys.exit(main())
