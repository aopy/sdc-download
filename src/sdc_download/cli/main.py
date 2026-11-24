"""Command-line entry point for authenticated manifest downloads."""

import os
import ssl
import sys
from argparse import ArgumentParser, ArgumentTypeError
from datetime import UTC, datetime
from pathlib import Path

from ..credentials import Credentials
from ..manifest import DownloadError, load_manifest, origin
from ..transfer import Downloader, atomic_json
from ..version import __version__

MAX_JOBS = 8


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
        description="Download CTAO SDC data from a credential-free manifest.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.add_argument("manifest", type=Path)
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
        default=os.environ.get("SDC_GATEWAY"),
        help="explicit trusted HTTPS portal origin",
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
        entries, gateway = load_manifest(args.manifest)
        if args.ca_file:
            # Fail before login with an actionable error, not a download-file error.
            try:
                ssl.create_default_context(cafile=args.ca_file)
            except (OSError, ValueError):
                raise DownloadError(
                    "Cannot load the CA certificate bundle. Check --ca-file or "
                    "REQUESTS_CA_BUNDLE: the file must exist, be readable, and "
                    "contain valid PEM CA certificates."
                ) from None
        if args.gateway:
            if (
                args.gateway.rstrip("/") != origin(args.gateway)
                or origin(args.gateway) != gateway
            ):
                raise DownloadError(
                    "Manifest gateway does not match --gateway / SDC_GATEWAY."
                )
        elif (
            args.non_interactive
            or not sys.stdin.isatty()
            or os.environ.get("SDC_TOKEN")
        ):
            raise DownloadError(
                "Set --gateway or SDC_GATEWAY to the portal origin you trust."
            )
        elif (
            input(f"Trust {gateway} for login and downloads? [y/N] ").strip().lower()
            != "y"
        ):
            raise DownloadError("Gateway not approved.")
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
        )
        downloader = Downloader(
            credentials,
            args.output_dir,
            jobs=args.jobs,
            attempts=args.attempts,
            ca=args.ca_file or True,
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
                "manifest": args.manifest.name,
                "started_at": started,
                "finished_at": datetime.now(UTC).isoformat(),
                "results": results,
            },
        )
        print(f"Report: {report.resolve()}")
        return 1 if any(item["status"] == "failed" for item in results) else 0
    except (DownloadError, OSError, ValueError) as exc:
        print(
            str(exc)
            if isinstance(exc, DownloadError)
            else "Could not read or write local download files.",
            file=sys.stderr,
        )
        return 1
    except KeyboardInterrupt:
        print("Interrupted. Rerun the same command to resume.", file=sys.stderr)
        return 130
    finally:
        if credentials:
            credentials.close()


if __name__ == "__main__":
    sys.exit(main())
