"""
The desktop window.

Downloads run on a worker thread so the window stays responsive; the worker
never touches a widget directly, it posts messages onto a queue that the UI
thread drains on a timer. That's the standard way to keep Tkinter happy.
"""

from __future__ import annotations

import contextlib
import os
import queue
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk
from typing import Any

from . import __version__, tools
from .core import CancelledError, parse_urls, process_batch, read_url_file

WINDOW_TITLE = "VideoScraper"
PAD = 10
_DRAIN_MS = 100
# yt-dlp reports progress for every chunk it reads, far more often than a person
# can see. Anything smaller than this isn't worth waking the UI thread for.
_PROGRESS_STEP = 0.005


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(WINDOW_TITLE)
        self.minsize(560, 620)

        self._queue: queue.Queue[tuple[Any, ...]] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._cancel = threading.Event()

        settings = tools.load_settings()
        self._output_dir = tk.StringVar(
            value=settings.get("output_dir") or str(tools.default_output_dir())
        )
        self._status = tk.StringVar(value="Ready.")

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(_DRAIN_MS, self._drain)

    # ---------------------------------------------------------------- layout

    def _build(self) -> None:
        self.columnconfigure(0, weight=1)
        self.rowconfigure(7, weight=1)  # the log grows with the window

        ttk.Label(
            self,
            text="Paste video links below, one per line:",
            font=("TkDefaultFont", 10, "bold"),
        ).grid(row=0, column=0, sticky="w", padx=PAD, pady=(PAD, 4))

        self._urls = scrolledtext.ScrolledText(self, height=7, wrap="none")
        self._urls.grid(row=1, column=0, sticky="nsew", padx=PAD)

        ttk.Button(self, text="Load list from file...", command=self._load_file) \
            .grid(row=2, column=0, sticky="w", padx=PAD, pady=(6, PAD))

        folder = ttk.LabelFrame(self, text="Save videos to")
        folder.grid(row=3, column=0, sticky="ew", padx=PAD)
        folder.columnconfigure(0, weight=1)
        ttk.Entry(folder, textvariable=self._output_dir).grid(
            row=0, column=0, sticky="ew", padx=(8, 4), pady=8
        )
        ttk.Button(folder, text="Browse...", command=self._browse).grid(
            row=0, column=1, padx=(0, 8), pady=8
        )

        buttons = ttk.Frame(self)
        buttons.grid(row=4, column=0, sticky="ew", padx=PAD, pady=PAD)
        self._download_btn = ttk.Button(buttons, text="Download", command=self._start)
        self._download_btn.pack(side="left")
        self._cancel_btn = ttk.Button(
            buttons, text="Stop", command=self._request_cancel, state="disabled"
        )
        self._cancel_btn.pack(side="left", padx=6)
        self._open_btn = ttk.Button(
            buttons, text="Open folder", command=self._open_output
        )
        self._open_btn.pack(side="right")

        self._bar = ttk.Progressbar(self, mode="determinate", maximum=1000)
        self._bar.grid(row=5, column=0, sticky="ew", padx=PAD)
        ttk.Label(self, textvariable=self._status).grid(
            row=6, column=0, sticky="w", padx=PAD, pady=(4, 0)
        )

        self._log = scrolledtext.ScrolledText(
            self, height=10, state="disabled", wrap="word"
        )
        self._log.grid(row=7, column=0, sticky="nsew", padx=PAD, pady=(6, PAD))

        self._say(f"{WINDOW_TITLE} {__version__} -- ready.")
        self._say("Videos are saved as MP4, up to 1920x1080, 30fps.")

    # ------------------------------------------------------------- UI events

    def _browse(self) -> None:
        chosen = filedialog.askdirectory(
            title="Where should the videos be saved?",
            initialdir=self._existing_output_dir(),
        )
        if chosen:
            self._output_dir.set(chosen)
            tools.save_settings({"output_dir": chosen})

    def _load_file(self) -> None:
        path = filedialog.askopenfilename(
            title="Choose a text file of links",
            filetypes=[("Text files", "*.txt"), ("All files", "*.*")],
        )
        if not path:
            return
        try:
            urls = read_url_file(path)
        except OSError as error:
            messagebox.showerror(WINDOW_TITLE, f"Couldn't read that file.\n\n{error}")
            return
        if not urls:
            messagebox.showwarning(WINDOW_TITLE, "That file didn't contain any links.")
            return
        existing = self._urls.get("1.0", "end").strip()
        self._urls.insert("end", ("\n" if existing else "") + "\n".join(urls))
        self._say(f"Loaded {len(urls)} link(s) from {os.path.basename(path)}.")

    def _open_output(self) -> None:
        self._open_folder(self._existing_output_dir())

    def _open_folder(self, target: str) -> None:
        try:
            os.makedirs(target, exist_ok=True)
            tools.open_folder(target)
        except OSError as error:
            messagebox.showerror(WINDOW_TITLE, f"Couldn't open that folder.\n\n{error}")

    def _existing_output_dir(self) -> str:
        """Walk up to the nearest folder that exists, for dialogs to start in."""
        path = self._output_dir.get() or str(tools.default_output_dir())
        while path and not os.path.isdir(path):
            parent = os.path.dirname(path)
            if parent == path:
                break
            path = parent
        return path or os.path.expanduser("~")

    def _request_cancel(self) -> None:
        self._cancel.set()
        self._status.set("Stopping...")
        self._cancel_btn.configure(state="disabled")

    def _on_close(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            if not messagebox.askokcancel(
                WINDOW_TITLE, "A download is still running. Stop it and quit?"
            ):
                return
            self._cancel.set()
        self.destroy()

    # ----------------------------------------------------------------- work

    def _start(self) -> None:
        urls = parse_urls(self._urls.get("1.0", "end"))
        if not urls:
            messagebox.showinfo(
                WINDOW_TITLE, "Paste at least one video link first, one per line."
            )
            return

        output_dir = self._output_dir.get().strip() or str(tools.default_output_dir())
        try:
            os.makedirs(output_dir, exist_ok=True)
        except OSError as error:
            messagebox.showerror(
                WINDOW_TITLE,
                f"Can't save to that folder.\n\n{error}\n\nPick another one.",
            )
            return
        tools.save_settings({"output_dir": output_dir})

        self._cancel.clear()
        self._download_btn.configure(state="disabled")
        self._cancel_btn.configure(state="normal")
        # A previous run may have left the bar animating in indeterminate mode.
        self._bar.stop()
        self._bar.configure(mode="determinate", value=0)
        self._say(f"\nStarting {len(urls)} video(s).")

        self._worker = threading.Thread(
            target=self._run, args=(urls, output_dir), daemon=True
        )
        self._worker.start()

    def _run(self, urls: list[str], output_dir: str) -> None:
        """Runs on the worker thread. Talks to the UI only through the queue."""
        post = self._queue.put

        def log(message: str) -> None:
            post(("log", message))

        # Forward only meaningful changes, so the queue doesn't fill up faster
        # than the UI thread drains it.
        last_fraction = -1.0  # stands for "size unknown", so repeats collapse too
        last_label = ""

        def progress(fraction: float | None, label: str) -> None:
            nonlocal last_fraction, last_label
            current = -1.0 if fraction is None else fraction
            if abs(current - last_fraction) >= _PROGRESS_STEP or label != last_label:
                last_fraction = current
                last_label = label
                post(("progress", fraction, label))

        try:
            tools.ensure_tools(log, progress, self._cancel)
            saved, failed = process_batch(
                urls,
                output_dir,
                on_log=log,
                on_progress=progress,
                on_item=lambda index, total, url: post(("item", index, total, url)),
                cancel=self._cancel,
                quiet=True,
            )
            post(("done", saved, failed, output_dir))
        except CancelledError:
            post(("cancelled",))
        except tools.SetupError as error:
            post(("fatal", str(error)))
        except Exception as error:
            post(("fatal", f"Something went wrong.\n\n{error}"))

    # -------------------------------------------------------- queue draining

    def _drain(self) -> None:
        with contextlib.suppress(queue.Empty):
            while True:
                self._handle(self._queue.get_nowait())
        self.after(_DRAIN_MS, self._drain)

    def _handle(self, message: tuple[Any, ...]) -> None:
        kind = message[0]

        if kind == "log":
            self._say(message[1])
        elif kind == "progress":
            self._show_progress(message[1], message[2])
        elif kind == "item":
            index, total, url = message[1], message[2], message[3]
            self._say(f"\n[{index} of {total}] {url}")
        elif kind == "cancelled":
            self._finish("Stopped.")
            self._say("Stopped.")
        elif kind == "fatal":
            self._finish("Ready.")
            self._say(message[1])
            messagebox.showerror(WINDOW_TITLE, message[1])
        elif kind == "done":
            saved, failed, output_dir = message[1], message[2], message[3]
            self._bar.stop()
            self._bar.configure(mode="determinate", value=1000)
            self._finish(
                f"Finished: {len(saved)} saved, {len(failed)} failed."
                if failed
                else f"Finished: {len(saved)} saved."
            )
            self._report(saved, failed, output_dir)

    def _show_progress(self, fraction: float | None, label: str) -> None:
        if fraction is None:
            # Size unknown -- show motion rather than a stuck bar. Only kick it
            # off once, or the animation restarts on every update.
            if self._bar.cget("mode") != "indeterminate":
                self._bar.configure(mode="indeterminate")
                self._bar.start(15)
            self._status.set(f"{label}...")
        else:
            self._bar.stop()
            self._bar.configure(mode="determinate", value=int(fraction * 1000))
            self._status.set(f"{label}... {int(fraction * 100)}%")

    def _finish(self, status: str) -> None:
        self._bar.stop()
        self._status.set(status)
        self._download_btn.configure(state="normal")
        self._cancel_btn.configure(state="disabled")

    def _report(self, saved: list[str], failed: list[str], output_dir: str) -> None:
        if failed:
            self._say("\nThese links didn't work:")
            for url in failed:
                self._say(f"  {url}")
            messagebox.showwarning(
                WINDOW_TITLE,
                f"Saved {len(saved)} video(s).\n"
                f"{len(failed)} link(s) didn't work -- see the list at the bottom "
                f"of the window for details.",
            )
        elif saved and messagebox.askyesno(
            WINDOW_TITLE,
            f"Saved {len(saved)} video(s).\n\nOpen the folder now?",
        ):
            # The folder the run actually wrote to, which isn't necessarily what
            # the box says any more -- it's editable while a download runs.
            self._open_folder(output_dir)

    def _say(self, message: str) -> None:
        self._log.configure(state="normal")
        self._log.insert("end", message.rstrip() + "\n")
        self._log.see("end")
        self._log.configure(state="disabled")


def main() -> None:
    tools.suppress_console_windows()
    tools.add_bin_to_path()
    App().mainloop()
