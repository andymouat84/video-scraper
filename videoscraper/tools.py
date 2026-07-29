"""
First-run setup: find the external programs the app needs, or fetch them.

ffmpeg and Deno are far too big to ship inside the executable, so they're
downloaded once into a per-user folder and reused from then on. That folder
is prepended to PATH, so core.py can go on calling plain "ffmpeg" and yt-dlp
can find Deno by itself -- neither needs to know any of this happened.

Nothing here needs admin rights: everything lands under the user's own
AppData folder.
"""

import os
import shutil
import subprocess
import sys
import tarfile
import threading
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

APP_NAME = "VideoScraper"

LogFn = Callable[[str], None]
ProgressFn = Callable[[Optional[float], str], None]


class SetupError(Exception):
    """A required tool was missing and couldn't be fetched."""


@dataclass
class ToolSpec:
    """Where to get a tool, and which files to keep out of the archive."""

    name: str          # the command we ultimately want on PATH
    label: str         # what to call it when talking to the user
    url: str
    binaries: Tuple[str, ...]
    why: str           # shown if it can't be installed, so the user knows what broke


# Deno is required because YouTube gates format extraction behind JavaScript
# challenges that yt-dlp solves with it (see remote_components in core.py).
_FFMPEG_WHY = "converting videos to the required format"
_DENO_WHY = "letting YouTube downloads work"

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
        url="https://github.com/denoland/deno/releases/latest/download/deno-x86_64-pc-windows-msvc.zip",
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
        url="https://github.com/denoland/deno/releases/latest/download/deno-x86_64-unknown-linux-gnu.zip",
        binaries=("deno",),
        why=_DENO_WHY,
    ),
)


def required_tools() -> Tuple[ToolSpec, ...]:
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


def default_output_dir() -> Path:
    """Somewhere obvious for a non-technical user to find their videos."""
    videos = Path.home() / "Videos"
    return (videos if videos.is_dir() else Path.home()) / APP_NAME


def find_tool(name: str) -> Optional[str]:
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


def missing_tools() -> List[ToolSpec]:
    add_bin_to_path()
    return [spec for spec in required_tools() if find_tool(spec.name) is None]


def _download(url: str, dest: Path, on_progress: Optional[ProgressFn],
              label: str, cancel: Optional[threading.Event]) -> None:
    with urllib.request.urlopen(url, timeout=60) as response:
        total = int(response.headers.get("Content-Length") or 0)
        got = 0
        with open(dest, "wb") as f:
            while True:
                if cancel is not None and cancel.is_set():
                    raise _cancelled()
                chunk = response.read(256 * 1024)
                if not chunk:
                    break
                f.write(chunk)
                got += len(chunk)
                if on_progress is not None:
                    on_progress(got / total if total else None, label)


def _cancelled() -> Exception:
    # Imported lazily to keep this module independent of the pipeline.
    from .core import Cancelled

    return Cancelled()


def _extract(archive: Path, wanted: Tuple[str, ...], dest: Path) -> List[str]:
    """
    Pull just the binaries we care about out of the archive, flattened into
    dest. These archives all nest their contents inside a versioned folder,
    and we don't want the other ~100 MB of extras.
    """
    dest.mkdir(parents=True, exist_ok=True)
    found: List[str] = []

    if archive.suffix == ".zip":
        with zipfile.ZipFile(archive) as zf:
            for member in zf.namelist():
                name = os.path.basename(member)
                if name in wanted:
                    with zf.open(member) as src, open(dest / name, "wb") as out:
                        shutil.copyfileobj(src, out)
                    found.append(name)
    else:
        with tarfile.open(archive) as tf:
            for member in tf.getmembers():
                name = os.path.basename(member.name)
                if member.isfile() and name in wanted:
                    src = tf.extractfile(member)
                    if src is None:
                        continue
                    with src, open(dest / name, "wb") as out:
                        shutil.copyfileobj(src, out)
                    found.append(name)

    if os.name != "nt":
        for name in found:
            (dest / name).chmod(0o755)
    return found


def install_tool(spec: ToolSpec, on_log: Optional[LogFn] = None,
                 on_progress: Optional[ProgressFn] = None,
                 cancel: Optional[threading.Event] = None) -> None:
    """Download and unpack one tool into bin_dir()."""
    log = on_log or (lambda m: None)
    tmp_dir = app_dir() / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    archive = tmp_dir / os.path.basename(spec.url)

    log(f"Getting {spec.label}. This is a one-time download.")
    try:
        _download(spec.url, archive, on_progress, f"Getting {spec.label}", cancel)
        found = _extract(archive, spec.binaries, bin_dir())
    except Exception as e:
        raise SetupError(
            f"Couldn't set up {spec.label}, which is needed for {spec.why}.\n"
            f"Check your internet connection and try again.\n\nDetails: {e}"
        ) from e
    finally:
        archive.unlink(missing_ok=True)

    if not found:
        raise SetupError(f"Downloaded {spec.label}, but the file inside wasn't what we expected.")
    log(f"Installed {spec.label}.")


def ensure_tools(on_log: Optional[LogFn] = None,
                 on_progress: Optional[ProgressFn] = None,
                 cancel: Optional[threading.Event] = None) -> None:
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

    create_no_window = 0x08000000
    original = subprocess.Popen.__init__

    def patched(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        kwargs.setdefault("creationflags", 0)
        kwargs["creationflags"] |= create_no_window
        return original(self, *args, **kwargs)

    subprocess.Popen.__init__ = patched  # type: ignore[method-assign]


def open_folder(path: str) -> None:
    """Show a folder in the system file manager."""
    if os.name == "nt":
        os.startfile(path)  # type: ignore[attr-defined]
    elif sys.platform == "darwin":
        subprocess.Popen(["open", path])
    else:
        subprocess.Popen(["xdg-open", path])


def load_settings() -> Dict[str, str]:
    import json

    try:
        with open(app_dir() / "settings.json", "r", encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_settings(settings: Dict[str, str]) -> None:
    import json

    try:
        app_dir().mkdir(parents=True, exist_ok=True)
        with open(app_dir() / "settings.json", "w", encoding="utf-8") as f:
            json.dump(settings, f, indent=2)
    except OSError:
        pass  # Losing the remembered folder isn't worth interrupting the user.
