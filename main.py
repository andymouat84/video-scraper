"""
VideoScraper entry point.

Double-clicking the app (or running this with no arguments) opens the
desktop window. Passing any argument runs the command-line version instead,
so `python main.py "<url>"` still works exactly as it always did.
"""

from __future__ import annotations

import io
import sys


def main() -> None:
    # The packaged Windows app is windowed, so it has no console and these
    # are None. Plenty of library code assumes they're writable.
    if sys.stdout is None:
        sys.stdout = io.StringIO()
    if sys.stderr is None:
        sys.stderr = io.StringIO()

    # Imported here rather than at the top of the file so a command-line run
    # never has to load Tkinter, and the window never has to load argparse.
    if len(sys.argv) > 1:
        from videoscraper.cli import main as run_cli  # noqa: PLC0415 -- see above

        run_cli()
    else:
        from videoscraper.gui import main as run_gui  # noqa: PLC0415 -- see above

        run_gui()


if __name__ == "__main__":
    main()
