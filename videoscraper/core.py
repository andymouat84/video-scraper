"""
The download + re-encode pipeline, with no UI attached to it.

Progress and messages are reported through optional callbacks so the CLI
and the desktop app can drive exactly the same code. Long-running steps
also accept a `cancel` event, so the app's Cancel button can stop a job
part-way through a download or an encode.

The two-stage structure is deliberate and is described in CLAUDE.md:
download loosely, then force the spec with ffmpeg afterwards.
"""

import os
import subprocess
import threading
from dataclasses import dataclass
from typing import Callable, List, Optional, Sequence, Tuple

import yt_dlp

MAX_WIDTH = 1920
MAX_HEIGHT = 1080
MAX_FPS = 30
MAX_BITRATE_BPS = 10_000_000  # 10 Mbps

# on_log(message) / on_progress(fraction_or_None, label)
LogFn = Callable[[str], None]
ProgressFn = Callable[[Optional[float], str], None]


class Cancelled(Exception):
    """Raised when the caller asked for the running job to stop."""


@dataclass
class Download:
    """What download_video() produced, plus what enforce_spec() needs next."""

    path: str
    title: str
    duration: Optional[float]  # seconds; None when the site doesn't report it


def _no_window() -> dict:
    """
    Keep child processes from flashing up a console window.

    Without this, every ffmpeg call in the packaged (windowed) Windows build
    pops a black box on screen.
    """
    if os.name == "nt":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def _check_cancelled(cancel: Optional[threading.Event]) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


class _YdlLogger:
    """Feeds yt-dlp's own messages into our log callback instead of stdout."""

    def __init__(self, log: LogFn):
        self._log = log

    def debug(self, msg: str) -> None:
        # yt-dlp routes ordinary output through debug(); its real debug
        # lines are prefixed with '[debug] ' and are just noise here.
        if not msg.startswith("[debug] "):
            self._log(msg)

    def info(self, msg: str) -> None:
        self._log(msg)

    def warning(self, msg: str) -> None:
        self._log(msg)

    def error(self, msg: str) -> None:
        self._log(msg)


def download_video(
    url: str,
    output_dir: str = "downloads",
    on_log: Optional[LogFn] = None,
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
    quiet: bool = False,
) -> Download:
    """
    Download the best available video+audio and mux to mp4.

    Resolution/fps/bitrate/codec enforcement happens later via ffmpeg
    (enforce_spec), not here -- this avoids format-selector failures on
    sites like Facebook where height/fps/ext metadata is inconsistent
    or where videos are portrait-oriented (e.g. Reels).

    `quiet` diverts yt-dlp's console output into on_log, for callers with no
    console to print to. On the command line it stays off, so yt-dlp's own
    progress display keeps working as usual.
    """
    os.makedirs(output_dir, exist_ok=True)

    def hook(d: dict) -> None:
        _check_cancelled(cancel)  # the only place we can interrupt yt-dlp
        if d.get("status") != "downloading" or on_progress is None:
            return
        total = d.get("total_bytes") or d.get("total_bytes_estimate")
        got = d.get("downloaded_bytes") or 0
        on_progress(got / total if total else None, "Downloading")

    ydl_opts = {
        "format": "bestvideo+bestaudio/best",
        "merge_output_format": "mp4",
        "outtmpl": os.path.join(output_dir, "%(title).100B [%(id)s].%(ext)s"),
        "noplaylist": True,
        "remote_components": ["ejs:github"],
        "progress_hooks": [hook],
    }
    if quiet and on_log is not None:
        ydl_opts["logger"] = _YdlLogger(on_log)
        ydl_opts["noprogress"] = True

    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        info = ydl.extract_info(url, download=True)
        filepath = ydl.prepare_filename(info)
        base, _ = os.path.splitext(filepath)
        mp4_path = base + ".mp4"
        path = mp4_path if os.path.exists(mp4_path) else filepath
        return Download(
            path=path,
            title=info.get("title") or os.path.basename(path),
            duration=info.get("duration"),
        )


def _ffmpeg_cmd(input_path: str, output_path: str, report: bool) -> List[str]:
    cmd = [
        "ffmpeg", "-y",
        "-i", input_path,
        "-vf",
        f"scale='min({MAX_WIDTH},iw)':'min({MAX_HEIGHT},ih)':force_original_aspect_ratio=decrease",
        "-r", str(MAX_FPS),
        "-c:v", "libx264",
        "-b:v", f"{MAX_BITRATE_BPS}",
        "-maxrate", f"{MAX_BITRATE_BPS}",
        "-bufsize", f"{MAX_BITRATE_BPS * 2}",
        "-c:a", "aac",
        "-b:a", "192k",
    ]
    if report:
        # Machine-readable progress on stdout, errors only on stderr.
        cmd += ["-nostats", "-loglevel", "error", "-progress", "pipe:1"]
    return cmd + [output_path]


def enforce_spec(
    input_path: str,
    output_path: str,
    duration: Optional[float] = None,
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
) -> None:
    """
    Re-encode to guarantee H.264, <=1920x1080 (preserving orientation/aspect
    ratio -- portrait sources stay portrait, just scaled down), <=30fps,
    <=10Mbps, regardless of what the source actually was.
    """
    if on_progress is None and cancel is None:
        # Plain path: let ffmpeg draw its own familiar output on the console.
        subprocess.run(_ffmpeg_cmd(input_path, output_path, report=False),
                       check=True, **_no_window())
        return

    proc = subprocess.Popen(
        _ffmpeg_cmd(input_path, output_path, report=True),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **_no_window(),
    )
    assert proc.stdout is not None
    try:
        for raw in proc.stdout:
            if cancel is not None and cancel.is_set():
                proc.kill()
                proc.wait()
                raise Cancelled()
            key, _, value = raw.strip().partition("=")
            # ffmpeg reports elapsed output time in microseconds; it can also
            # emit 'N/A' before the first frame is written.
            if key == "out_time_us" and duration and value.isdigit():
                if on_progress is not None:
                    done = int(value) / 1_000_000 / duration
                    on_progress(min(done, 1.0), "Converting")
            elif key == "progress" and value == "end" and on_progress is not None:
                on_progress(1.0, "Converting")
    finally:
        proc.stdout.close()

    stderr = proc.stderr.read() if proc.stderr else ""
    if proc.wait() != 0:
        raise subprocess.CalledProcessError(
            proc.returncode, "ffmpeg", stderr=stderr.strip() or None
        )


def process_url(
    url: str,
    output_dir: str = "downloads",
    on_log: Optional[LogFn] = None,
    on_progress: Optional[ProgressFn] = None,
    cancel: Optional[threading.Event] = None,
    quiet: bool = False,
) -> str:
    """
    Download a single URL and re-encode it to spec, then delete the raw
    download so only the spec-compliant file is kept. Returns the path to
    the final file.
    """
    log = on_log or (lambda m: None)

    download = download_video(url, output_dir, on_log, on_progress, cancel, quiet)
    log(f"Downloaded: {os.path.basename(download.path)}")

    base, _ = os.path.splitext(download.path)
    final_path = base + "_spec.mp4"
    log("Converting to spec...")
    try:
        enforce_spec(download.path, final_path, download.duration, on_progress, cancel)
    except Cancelled:
        # A half-written encode is useless; the raw download is kept, since
        # it's the expensive part and may still be worth something.
        if os.path.exists(final_path):
            os.remove(final_path)
        raise

    os.remove(download.path)
    log(f"Saved: {os.path.basename(final_path)}")
    return final_path


def process_batch(
    urls: Sequence[str],
    output_dir: str = "downloads",
    on_log: Optional[LogFn] = None,
    on_progress: Optional[ProgressFn] = None,
    on_item: Optional[Callable[[int, int, str], None]] = None,
    cancel: Optional[threading.Event] = None,
    quiet: bool = False,
) -> Tuple[List[str], List[str]]:
    """
    Run process_url() over a list of URLs, returning (saved_paths, failed_urls).

    One bad URL shouldn't abandon the rest of the list, so per-URL errors are
    caught and reported. Cancellation is not an error and stops the batch.
    """
    log = on_log or (lambda m: None)
    saved: List[str] = []
    failed: List[str] = []

    for i, url in enumerate(urls, 1):
        _check_cancelled(cancel)
        if on_item is not None:
            on_item(i, len(urls), url)
        try:
            saved.append(process_url(url, output_dir, on_log, on_progress, cancel, quiet))
        except Cancelled:
            raise
        except Exception as e:
            log(f"FAILED: {url}\n  {e}")
            failed.append(url)

    return saved, failed


def read_url_file(path: str) -> List[str]:
    """
    Read URLs from a text file, one per line. Blank lines and lines
    starting with '#' are ignored so lists can be commented.
    """
    with open(path, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    return [line for line in lines if line and not line.startswith("#")]


def parse_urls(text: str) -> List[str]:
    """Pull URLs out of pasted text -- one per line, blanks and '#' skipped."""
    lines = [line.strip() for line in text.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]
