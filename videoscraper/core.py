"""
The download + re-encode pipeline, with no UI attached to it.

Progress and messages are reported through optional callbacks so the CLI
and the desktop app can drive exactly the same code. Long-running steps
also accept a `cancel` event, so the app's Cancel button can stop a job
part-way through a download or an encode.

The two-stage structure is deliberate and is described in CLAUDE.md:
download loosely, then force the spec with ffmpeg afterwards.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yt_dlp

MAX_WIDTH = 1920
MAX_HEIGHT = 1080
MAX_FPS = 30
MAX_BITRATE_BPS = 10_000_000  # 10 Mbps -- a ceiling, not a target: see QUALITY_CRF
# x264's quality dial, and what actually decides the bitrate of any given video.
# Lower is better and bigger; 18 is visually lossless, 23 is x264's own default.
QUALITY_CRF = 20

_FFPROBE_TIMEOUT_SECONDS = 30

# Keeps child processes from flashing up a console window in the packaged
# (windowed) Windows build. Popen takes creationflags=0 on every platform and
# only rejects a non-zero value away from Windows, so the call sites don't need
# to branch on the operating system.
_CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

# on_log(message) / on_progress(fraction_or_None, label)
LogFn = Callable[[str], None]
ProgressFn = Callable[[float | None, str], None]


class CancelledError(Exception):
    """Raised when the caller asked for the running job to stop."""


class ExtractionError(Exception):
    """yt-dlp reached the site but came back with nothing usable."""


@dataclass
class Download:
    """What download_video() produced, plus what enforce_spec() needs next."""

    path: str
    title: str
    duration: float | None  # seconds; None when the site doesn't report it


def _check_cancelled(cancel: threading.Event | None) -> None:
    if cancel is not None and cancel.is_set():
        raise CancelledError


class _YdlLogger:
    """Feeds yt-dlp's own messages into our log callback instead of stdout."""

    def __init__(self, log: LogFn) -> None:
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


def _as_seconds(value: object) -> float | None:
    """Durations come back as an int, a float, or not at all, depending on the site."""
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _downloaded_path(ydl: yt_dlp.YoutubeDL, info: dict[str, Any]) -> str:
    """
    Where the finished file actually landed.

    yt-dlp records the real path in `requested_downloads` after its
    postprocessors have run, which is the only place that reflects the mp4
    merge. Extractors that don't fill it in fall back to reconstructing the
    name from the output template.
    """
    for entry in info.get("requested_downloads") or ():
        path = entry.get("filepath")
        if path and os.path.exists(path):
            return str(path)

    guessed = str(ydl.prepare_filename(info))
    merged = os.path.splitext(guessed)[0] + ".mp4"
    return merged if os.path.exists(merged) else guessed


def download_video(
    url: str,
    output_dir: str = "downloads",
    on_log: LogFn | None = None,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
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

    def hook(status: dict[str, Any]) -> None:
        _check_cancelled(cancel)  # the only place we can interrupt yt-dlp
        if status.get("status") != "downloading" or on_progress is None:
            return
        total = status.get("total_bytes") or status.get("total_bytes_estimate")
        got = status.get("downloaded_bytes") or 0
        on_progress(got / total if total else None, "Downloading")

    ydl_opts: dict[str, Any] = {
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
        if info is None:
            raise ExtractionError(f"yt-dlp returned no video information for {url}")
        path = _downloaded_path(ydl, info)
        return Download(
            path=path,
            title=str(info.get("title") or os.path.basename(path)),
            duration=_as_seconds(info.get("duration")),
        )


def _source_fps(input_path: str) -> float | None:
    """
    The source's frame rate according to ffprobe, or None if it can't say.

    ffprobe comes out of the same archive as the ffmpeg we install, but a
    system ffmpeg found on PATH might not have it, and container metadata is
    not always sane. None means "assume it's too fast", which is what the code
    did unconditionally before.
    """
    try:
        probe = subprocess.run(
            [
                "ffprobe", "-v", "error",
                "-select_streams", "v:0",
                "-show_entries", "stream=r_frame_rate",
                "-of", "default=noprint_wrappers=1:nokey=1",
                input_path,
            ],
            check=True,
            capture_output=True,
            text=True,
            timeout=_FFPROBE_TIMEOUT_SECONDS,
            creationflags=_CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    # ffprobe reports a rational: '30/1', '30000/1001', occasionally '0/0'.
    numerator, _, denominator = probe.stdout.strip().partition("/")
    try:
        fps = float(numerator) / float(denominator or 1)
    except (ValueError, ZeroDivisionError):
        return None
    return fps or None


def _ffmpeg_cmd(
    input_path: str,
    output_path: str,
    report: bool,
    cap_fps: bool,
) -> list[str]:
    cmd = [
        "ffmpeg", "-y",
        "-i", input_path,
        # force_divisible_by=2 matters: libx264 refuses odd dimensions, and
        # fitting an arbitrary aspect ratio into the box regularly produces them
        # (a 1080x1920 Reel scales to 607x1080 without it).
        "-vf",
        f"scale='min({MAX_WIDTH},iw)':'min({MAX_HEIGHT},ih)'"
        ":force_original_aspect_ratio=decrease:force_divisible_by=2",
    ]
    if cap_fps:
        # Only when the source really is faster. -r applied blindly resamples a
        # 24fps film up to 30, duplicating frames and paying for them in bitrate.
        cmd += ["-r", str(MAX_FPS)]
    cmd += [
        "-c:v", "libx264",
        # Facebook's VP9 sources are sometimes 10-bit, which would otherwise
        # produce H.264 High 10 -- valid, but unplayable in a lot of players.
        "-pix_fmt", "yuv420p",
        # Constrained quality: CRF picks the bitrate each video actually needs,
        # while maxrate/bufsize stop it ever exceeding the ceiling. Targeting
        # the ceiling directly (-b:v) would re-encode a 360p clip at 10 Mbps.
        "-crf", str(QUALITY_CRF),
        "-maxrate", str(MAX_BITRATE_BPS),
        "-bufsize", str(MAX_BITRATE_BPS * 2),
        "-c:a", "aac",
        "-b:a", "192k",
    ]
    if report:
        # Machine-readable progress on stdout, errors only on stderr.
        cmd += ["-nostats", "-loglevel", "error", "-progress", "pipe:1"]
    return [*cmd, output_path]


def _report_ffmpeg_progress(
    line: str,
    duration: float | None,
    on_progress: ProgressFn | None,
) -> None:
    """Turn one line of ffmpeg's `-progress` output into a progress callback."""
    if on_progress is None:
        return
    key, _, value = line.strip().partition("=")
    # ffmpeg reports elapsed output time in microseconds; it can also emit
    # 'N/A' before the first frame is written.
    if key == "out_time_us" and duration and value.isdigit():
        on_progress(min(int(value) / 1_000_000 / duration, 1.0), "Converting")
    elif key == "progress" and value == "end":
        on_progress(1.0, "Converting")


def enforce_spec(
    input_path: str,
    output_path: str,
    duration: float | None = None,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """
    Re-encode to guarantee H.264, <=1920x1080 (preserving orientation/aspect
    ratio -- portrait sources stay portrait, just scaled down), <=30fps,
    <=10Mbps, regardless of what the source actually was.

    All three limits are ceilings: a 720p 24fps clip stays 720p and 24fps, and
    is encoded at whatever bitrate CRF asks for rather than the full 10 Mbps.
    """
    fps = _source_fps(input_path)
    cap_fps = fps is None or fps > MAX_FPS

    if on_progress is None and cancel is None:
        # Plain path: let ffmpeg draw its own familiar output on the console.
        subprocess.run(
            _ffmpeg_cmd(input_path, output_path, report=False, cap_fps=cap_fps),
            check=True,
            creationflags=_CREATE_NO_WINDOW,
        )
        return

    # ffmpeg's errors go to a file rather than a pipe. Nothing reads that pipe
    # until the encode is over, so a talkative failure could fill the buffer and
    # wedge ffmpeg while we sit waiting for progress lines that never arrive.
    with tempfile.TemporaryFile("w+", encoding="utf-8", errors="replace") as stderr_file:
        process = subprocess.Popen(
            _ffmpeg_cmd(input_path, output_path, report=True, cap_fps=cap_fps),
            stdout=subprocess.PIPE,
            stderr=stderr_file,
            text=True,
            creationflags=_CREATE_NO_WINDOW,
        )
        with process:
            if process.stdout is None:  # stdout=PIPE guarantees otherwise
                raise RuntimeError("ffmpeg gave us no progress stream to read")
            for line in process.stdout:
                if cancel is not None and cancel.is_set():
                    process.kill()  # leaving the block waits for it to die
                    raise CancelledError
                _report_ffmpeg_progress(line, duration, on_progress)

        if process.returncode:
            stderr_file.seek(0)
            raise subprocess.CalledProcessError(
                process.returncode, "ffmpeg", stderr=stderr_file.read().strip() or None
            )


def process_url(
    url: str,
    output_dir: str = "downloads",
    on_log: LogFn | None = None,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
    quiet: bool = False,
) -> str:
    """
    Download a single URL and re-encode it to spec, then delete the raw
    download so only the spec-compliant file is kept. Returns the path to
    the final file.
    """
    log: LogFn = on_log or (lambda _message: None)

    download = download_video(url, output_dir, on_log, on_progress, cancel, quiet=quiet)
    log(f"Downloaded: {os.path.basename(download.path)}")

    final_path = os.path.splitext(download.path)[0] + "_spec.mp4"
    log("Converting to spec...")
    try:
        enforce_spec(download.path, final_path, download.duration, on_progress, cancel)
    except CancelledError:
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
    on_log: LogFn | None = None,
    on_progress: ProgressFn | None = None,
    on_item: Callable[[int, int, str], None] | None = None,
    cancel: threading.Event | None = None,
    quiet: bool = False,
) -> tuple[list[str], list[str]]:
    """
    Run process_url() over a list of URLs, returning (saved_paths, failed_urls).

    One bad URL shouldn't abandon the rest of the list, so per-URL errors are
    caught and reported. Cancellation is not an error and stops the batch.
    """
    log: LogFn = on_log or (lambda _message: None)
    saved: list[str] = []
    failed: list[str] = []

    for index, url in enumerate(urls, 1):
        _check_cancelled(cancel)
        if on_item is not None:
            on_item(index, len(urls), url)
        try:
            saved.append(
                process_url(url, output_dir, on_log, on_progress, cancel, quiet=quiet)
            )
        except CancelledError:
            raise
        except Exception as error:
            log(f"FAILED: {url}\n  {error}")
            failed.append(url)

    return saved, failed


def parse_urls(text: str) -> list[str]:
    """Pull URLs out of pasted text -- one per line, blanks and '#' skipped."""
    lines = [line.strip() for line in text.splitlines()]
    return [line for line in lines if line and not line.startswith("#")]


def read_url_file(path: str) -> list[str]:
    """
    Read URLs from a text file, one per line. Blank lines and lines
    starting with '#' are ignored so lists can be commented.
    """
    return parse_urls(Path(path).read_text(encoding="utf-8"))
