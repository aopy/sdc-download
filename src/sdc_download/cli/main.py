"""Command-line entry point for sdc-download."""

from argparse import ArgumentParser

from ..version import __version__


def main():
    """Display command help or package version."""
    parser = ArgumentParser(
        prog="sdc-download",
        description="Download securely CTAO SDC data.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {__version__}"
    )
    parser.parse_args()
    parser.print_help()


if __name__ == "__main__":
    main()
