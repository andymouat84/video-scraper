"""Command-line interface. The desktop app lives in gui.py."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from . import tools
from .core import CancelledError, process_batch, read_url_file

# A working bundle has well over a thousand extractors; a broken one has a handful.
_MIN_EXTRACTORS = 100

_EXIT_FAILURE = 1
_EXIT_INTERRUPTED = 130  # what a shell reports for Ctrl-C


def _install_missing() -> None:
    missing = tools.missing_tools()
    if not missing:
        print("Everything needed is already installed.")
        return
    for spec in missing:
        tools.install_tool(spec, on_log=print)
    print(f"Done. Tools are in {tools.bin_dir()}")


def _selftest() -> int:
    """
    Prove a packaged build actually works, using the exit code alone -- the
    windowed executable has no console to print to.

    The failure this catches is yt-dlp's extractors going missing from the
    bundle: they're loaded dynamically, so PyInstaller can't find them by
    following imports, and the app would build cleanly but fail on every URL.
    """
    try:
        # Imported here on purpose: this is the bundled import under test, and
        # a top-level version of it would run on every startup.
        from yt_dlp.extractor import gen_extractor_classes  # noqa: PLC0415

        extractors = len(gen_extractor_classes())
    except Exception:
        return 2

    if extractors < _MIN_EXTRACTORS:
        return 3

    try:
        from .gui import App  # noqa: F401, PLC0415  -- import only; needs a display
    except ImportError:
        return 4
    return 0


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="main.py",
        description="Download videos and re-encode them to a consistent spec. "
                    "Run with no arguments to open the desktop app instead.",
    )
    parser.add_argument(
        "urls",
        nargs="*",
        help="One or more video URLs (always quote them -- '&' breaks unquoted URLs).",
    )
    parser.add_argument(
        "-f", "--file",
        help="Path to a text file containing one URL per line "
             "(blank lines and lines starting with '#' are ignored).",
    )
    parser.add_argument(
        "-o", "--output-dir", default="downloads",
        help="Where to save the finished videos (default: downloads).",
    )
    parser.add_argument(
        "--setup", action="store_true",
        help="Download ffmpeg and Deno into this app's own folder, then exit.",
    )
    # Used by the build workflow to prove the packaged app isn't broken.
    parser.add_argument("--selftest", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    tools.add_bin_to_path()

    if args.selftest:
        sys.exit(_selftest())

    if args.setup:
        _install_missing()
        return

    urls = list(args.urls)
    if args.file:
        try:
            urls = read_url_file(args.file) + urls
        except OSError as error:
            print(f"Could not read URL file: {error}")
            sys.exit(_EXIT_FAILURE)

    if not urls:
        parser.print_help()
        sys.exit(_EXIT_FAILURE)

    missing = tools.missing_tools()
    if missing:
        names = ", ".join(spec.name for spec in missing)
        print(f"Missing required tools: {names}")
        print("Install them yourself (see the README), or run: python main.py --setup")
        sys.exit(_EXIT_FAILURE)

    try:
        saved, failed = process_batch(
            urls,
            args.output_dir,
            on_log=print,
            on_item=lambda index, total, url: print(f"\n=== [{index}/{total}] {url} ==="),
        )
    except CancelledError:
        print("\nStopped.")
        sys.exit(_EXIT_FAILURE)
    except KeyboardInterrupt:
        print("\nStopped.")
        sys.exit(_EXIT_INTERRUPTED)

    print(f"\nFinished: {len(saved)}/{len(urls)} succeeded.")
    if failed:
        print("Failed URLs:")
        for url in failed:
            print(f"  {url}")
        sys.exit(_EXIT_FAILURE)
