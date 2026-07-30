"""
First-run setup: find the external programs the app needs, or fetch them.

ffmpeg and Deno are far too big to ship inside the executable, so they're
downloaded once into a per-user folder and reused from then on. That folder
is prepended to PATH, so core.py can go on calling plain "ffmpeg" and yt-dlp
can find Deno by itself -- neither needs to know any of this happened.

Nothing here needs admin rights: everything lands under the user's own
AppData folder.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.request
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

APP_NAME = "VideoScraper"

LogFn = Callable[[str], None]
ProgressFn = Callable[[float | None, str], None]

_CHUNK_BYTES = 256 * 1024
_TIMEOUT_SECONDS = 60
_CREATE_NO_WINDOW = 0x08000000


class SetupError(Exception):
    """A required tool was missing and couldn't be fetched."""


@dataclass
class ToolSpec:
    """Where to get a tool, and which files to keep out of the archive."""

    name: str          # the command we ultimately want on PATH
    label: str         # what to call it when talking to the user
    url: str
    binaries: tuple[str, ...]
    why: str           # shown if it can't be installed, so the user knows what broke


# Deno is required because YouTube gates format extraction behind JavaScript
# challenges that yt-dlp solves with it (see remote_components in core.py).
_FFMPEG_WHY = "converting videos to the required format"
_DENO_WHY = "letting YouTube downloads work"
_DENO_RELEASE = "https://github.com/denoland/deno/releases/latest/download"

_WINDOWS_TOOLS = (
    ToolSpec(
        name="ffmpeg",
        label="the video converter (ffmpeg)",
        # The Windows build linked from ffmpeg.org's own download page.
        url="https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip",
        binaries=("ffmpeg.exe", "ffprobe.exe"),
        why=_FFMPEG_WHY,
    ),
    ToolSpec(
        name="deno",
        label="the YouTube helper (Deno)",
        url=f"{_DENO_RELEASE}/deno-x86_64-pc-windows-msvc.zip",
        binaries=("deno.exe",),
        why=_DENO_WHY,
    ),
)

_LINUX_TOOLS = (
    ToolSpec(
        name="ffmpeg",
        label="the video converter (ffmpeg)",
        url="https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-amd64-static.tar.xz",
        binaries=("ffmpeg", "ffprobe"),
        why=_FFMPEG_WHY,
    ),
    ToolSpec(
        name="deno",
        label="the YouTube helper (Deno)",
        url=f"{_DENO_RELEASE}/deno-x86_64-unknown-linux-gnu.zip",
        binaries=("deno",),
        why=_DENO_WHY,
    ),
)


def required_tools() -> tuple[ToolSpec, ...]:
    if os.name == "nt":
        return _WINDOWS_TOOLS
    return _LINUX_TOOLS


def app_dir() -> Path:
    """Per-user folder for downloaded tools and settings."""
    if os.name == "nt":
        root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    else:
        root = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    return Path(root) / APP_NAME


def bin_dir() -> Path:
    return app_dir() / "bin"


def settings_path() -> Path:
    return app_dir() / "settings.json"


def default_output_dir() -> Path:
    """Somewhere obvious for a non-technical user to find their videos."""
    videos = Path.home() / "Videos"
    return (videos if videos.is_dir() else Path.home()) / APP_NAME


def find_tool(name: str) -> str | None:
    """Our own copy first, then anything already installed on the system."""
    for candidate in (bin_dir() / name, bin_dir() / f"{name}.exe"):
        if candidate.is_file():
            return str(candidate)
    return shutil.which(name)


def add_bin_to_path() -> None:
    """Put our tool folder at the front of PATH for this process and its children."""
    path = os.environ.get("PATH", "")
    entry = str(bin_dir())
    if entry not in path.split(os.pathsep):
        os.environ["PATH"] = entry + os.pathsep + path


def missing_tools() -> list[ToolSpec]:
    add_bin_to_path()
    return [spec for spec in required_tools() if find_tool(spec.name) is None]


def _check_cancelled(cancel: threading.Event | None) -> None:
    if cancel is None or not cancel.is_set():
        return
    # Imported here to keep this module independent of the pipeline.
    from .core import CancelledError  # noqa: PLC0415

    raise CancelledError


def _download(
    url: str,
    dest: Path,
    on_progress: ProgressFn | None,
    label: str,
    cancel: threading.Event | None,
) -> None:
    with urllib.request.urlopen(url, timeout=_TIMEOUT_SECONDS) as response:
        total = int(response.headers.get("Content-Length") or 0)
        got = 0
        with dest.open("wb") as f:
            while True:
                _check_cancelled(cancel)
                chunk = response.read(_CHUNK_BYTES)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if on_progress is not None:
                    on_progress(got / total if total else None, label)


def _extract(archive: Path, wanted: tuple[str, ...], dest: Path) -> list[str]:
    """
    Pull just the binaries we care about out of the archive, flattened into
    dest. These archives all nest their contents inside a versioned folder,
    and we don't want the other ~100 MB of extras.
    """
    dest.mkdir(parents=True, exist_ok=True)
    found: list[str] = []

    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as zf:
            for entry_name in zf.namelist():
                name = os.path.basename(entry_name)
                if name in wanted:
                    with zf.open(entry_name) as source, (dest / name).open("wb") as out:
                        shutil.copyfileobj(source, out)
                    found.append(name)
    else:
        with tarfile.open(archive) as tf:
            for member in tf.getmembers():
                name = os.path.basename(member.name)
                if member.isfile() and name in wanted:
                    extracted = tf.extractfile(member)
                    if extracted is None:  # directories and links have no content
                        continue
                    with extracted, (dest / name).open("wb") as out:
                        shutil.copyfileobj(extracted, out)
                    found.append(name)

    if os.name != "nt":
        for name in found:
            (dest / name).chmod(0o755)
    return found


def install_tool(
    spec: ToolSpec,
    on_log: LogFn | None = None,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """Download and unpack one tool into bin_dir()."""
    from .core import CancelledError  # noqa: PLC0415 -- see _check_cancelled

    log: LogFn = on_log or (lambda _message: None)
    tmp_dir = app_dir() / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    archive = tmp_dir / os.path.basename(spec.url)

    log(f"Getting {spec.label}. This is a one-time download.")
    try:
        _download(spec.url, archive, on_progress, f"Getting {spec.label}", cancel)
        found = _extract(archive, spec.binaries, bin_dir())
    except CancelledError:
        # Pressing Stop during the one-time download isn't a setup failure.
        raise
    except Exception as error:
        raise SetupError(
            f"Couldn't set up {spec.label}, which is needed for {spec.why}.\n"
            f"Check your internet connection and try again.\n\nDetails: {error}"
        ) from error
    finally:
        archive.unlink(missing_ok=True)

    if not found:
        raise SetupError(
            f"Downloaded {spec.label}, but the file inside wasn't what we expected."
        )
    log(f"Installed {spec.label}.")


def ensure_tools(
    on_log: LogFn | None = None,
    on_progress: ProgressFn | None = None,
    cancel: threading.Event | None = None,
) -> None:
    """
    Make sure every required tool is available, downloading any that aren't.
    Safe to call on every run: it's a no-op once everything is in place.
    """
    add_bin_to_path()
    for spec in required_tools():
        if find_tool(spec.name) is None:
            install_tool(spec, on_log, on_progress, cancel)
    add_bin_to_path()


def suppress_console_windows() -> None:
    """
    Stop child processes flashing console windows in the packaged app.

    core.py passes CREATE_NO_WINDOW to its own subprocess calls, but yt-dlp
    spawns ffmpeg itself when merging streams, and we can't pass flags into
    those calls -- so in the frozen windowed build we set the flag as the
    process-wide default instead.
    """
    if os.name != "nt" or not getattr(sys, "frozen", False):
        return

    original_init = subprocess.Popen.__init__

    # Any is unavoidable: we're standing in front of every Popen call there is.
    def patched(self: subprocess.Popen[Any], *args: Any, **kwargs: Any) -> None:  # noqa: ANN401
        kwargs["creationflags"] = int(kwargs.get("creationflags") or 0) | _CREATE_NO_WINDOW
        original_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = patched  # type: ignore[method-assign]


def open_folder(path: str) -> None:
    """Show a folder in the system file manager."""
    if os.name == "nt":
        # S606: os.startfile is the Windows way to hand a path to Explorer.
        os.startfile(path)  # type: ignore[attr-defined]  # noqa: S606
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def load_settings() -> dict[str, str]:
    """The remembered output folder and friends; {} if there's nothing readable."""
    try:
        with settings_path().open(encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(key): str(value) for key, value in data.items()}


def save_settings(settings: dict[str, str]) -> None:
    """Merge `settings` into the stored file, leaving any other keys alone."""
    merged = load_settings()
    merged.update(settings)
    # Losing the remembered folder isn't worth interrupting the user over.
    with contextlib.suppress(OSError):
        app_dir().mkdir(parents=True, exist_ok=True)
        with settings_path().open("w", encoding="utf-8") as f:
            json.dump(merged, f, indent=2)
