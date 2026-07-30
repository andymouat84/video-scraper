# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A Windows desktop app (plus a CLI) that downloads videos from YouTube/Facebook and re-encodes them to a consistent spec: MP4/H.264, max 1920x1080, max 30fps, max 10 Mbps bitrate. It is aimed at non-technical end users, who get a single `VideoScraper.exe` and never see a terminal.

## Running

```powershell
python main.py                                  # opens the desktop window
python main.py "<video URL>" ["<video URL>" ...]  # CLI
python main.py --file urls.txt -o "C:\Videos"
python main.py --setup                          # fetch ffmpeg + Deno, then exit
```

Always quote URLs passed on the command line — unquoted URLs containing `&` get mangled by the shell. `--file` takes one URL per line; blank lines and `#` comments are skipped.

Dependencies: `yt-dlp` (pip), plus `ffmpeg` and Deno, which `--setup` and the app both download automatically into `%LOCALAPPDATA%\VideoScraper\bin`. Tkinter is needed for the window only.

**Python 3.10+ is required** — yt-dlp itself dropped 3.9 in its 2025.10.22 release. `requirements.txt` also pins yt-dlp to 2025.11.12 or newer, which is the first release with the `remote_components` option `core.py` passes for YouTube's JS challenges; older versions accept the option and then quietly fail to resolve formats.

## Code standards

There are no tests. Everything else is enforced by two checkers, both configured entirely in `pyproject.toml` and both run by `.github/workflows/checks.yml` on every push:

```bash
pip install -r requirements.txt -r requirements-dev.txt
ruff check .    # add --fix for the automatic ones
mypy            # paths come from pyproject.toml
```

- **mypy runs in `strict` mode** and the tree is clean: annotate everything, and don't reach for `Any` outside the yt-dlp boundary (yt-dlp ships no type information, so whatever it returns is `Any` by necessity).
- **Modern syntax only.** Every module that annotates anything starts with `from __future__ import annotations` and uses `list[str]` / `X | None` / `collections.abc` — not `typing.List`, `typing.Optional`, or `typing.Callable`.
- `# noqa` and `# type: ignore` need a rule code and a reason. `RUF100` and `warn_unused_ignores` will fail the build on stale ones.
- The rule set includes `T20`, which is what keeps `print()` out of `core.py` and `gui.py`; only `cli.py` may print.
- The few blanket ignores in `pyproject.toml` (`PLR0913`, `TRY003`, `TRY203`) are each there for a documented reason. Prefer fixing the code over adding another.

## Architecture

```
main.py                  entry point: arguments -> CLI, none -> desktop window
videoscraper/core.py     the pipeline (no UI)
videoscraper/tools.py    finds/downloads ffmpeg + Deno, per-user paths, settings
videoscraper/gui.py      the Tkinter window
videoscraper/cli.py      argparse front end
packaging/               PyInstaller spec + build.ps1
```

### The pipeline

`core.py` is a strict two-stage pipeline, and this separation is intentional — don't collapse it:

1. **`download_video()`** — uses `yt-dlp` with a deliberately loose format selector (`bestvideo+bestaudio/best`). It does **not** attempt to enforce resolution/fps/bitrate/codec at download time, because strict format selectors fail unpredictably on sites like Facebook where height/fps/ext metadata is inconsistent or videos are portrait (Reels). It returns a `Download` carrying the path, title, and duration — the duration is what makes a real progress bar possible during the encode.
2. **`enforce_spec()`** — takes whatever `download_video()` produced and re-encodes with `ffmpeg` to guarantee the target spec (H.264 8-bit via `-pix_fmt yuv420p`, capped resolution preserving aspect ratio/orientation, capped fps, capped bitrate via `-crf` plus `-maxrate`/`-bufsize`). This runs regardless of what the source format actually was. The scale filter carries `force_divisible_by=2`: fitting an arbitrary aspect ratio into the box otherwise produces odd dimensions (a 1080x1920 Reel becomes 607x1080), which libx264 refuses outright.

   **Every limit is a ceiling, never a target.** Two pieces of that are easy to undo by accident:
   - `-r 30` is only added when `_source_fps()` says the source is faster than 30. Applied unconditionally it *resamples upwards*, turning 24fps film into 30fps by duplicating frames. `_source_fps()` shells out to `ffprobe` (same archive as our ffmpeg) and reads `r_frame_rate`; anything it can't parse — no ffprobe on PATH, `0/0`, `N/A` — returns `None` and the cap goes on, so the failure mode is the old behaviour rather than an oversized file.
   - Bitrate is `-crf` (see `QUALITY_CRF`) constrained by `-maxrate`/`-bufsize`, not `-b:v`. CRF picks what each video needs and the ceiling clips the peaks; `-b:v` would re-encode a 360p clip at the full 10 Mbps.

`process_url()` chains the two: download → `<name>.mp4`, then enforce → `<name>_spec.mp4`, then delete the raw download so only the spec file remains. The raw file is deliberately only removed after `enforce_spec()` returns successfully — a failed encode leaves it behind for inspection. `process_batch()` loops over URLs, catching per-URL exceptions so one bad URL doesn't abandon the rest.

The `MAX_WIDTH` / `MAX_HEIGHT` / `MAX_FPS` / `MAX_BITRATE_BPS` / `QUALITY_CRF` constants at the top of `core.py` are the single source of truth for the target spec — change them there, not per-call.

### Why core.py has no UI in it

Both front ends drive the same functions, so progress and messages travel through optional `on_log` / `on_progress` / `on_item` callbacks, and every long step takes a `cancel` event. Keep it that way: `core.py` must not print or touch a widget.

- `quiet=True` diverts yt-dlp's console output into `on_log`, for the window, which has no console. The CLI leaves it off so yt-dlp's own progress display keeps working.
- `enforce_spec()` keeps a plain `subprocess.run()` path when no callbacks are passed, so console runs still show ffmpeg's familiar output. With callbacks it parses `-progress pipe:1` instead. ffmpeg reports `out_time_us` in **microseconds** despite some fields being named `_ms`, and can emit `N/A` before the first frame. On that path ffmpeg's stderr goes to a temporary file, not a pipe: nothing drains a stderr pipe until the encode is over, so a talkative failure could fill the buffer and wedge ffmpeg while we wait for progress lines that never come.
- `CancelledError` (from `core.py`, not asyncio's) means the user pressed Stop. It is not a failure: `process_batch()` and `install_tool()` both re-raise it ahead of their broad `except Exception`, so it reaches the front end as "Stopped" rather than a failed URL or a setup error.
- The GUI runs the pipeline on a worker thread that only ever posts tuples onto a queue; the UI thread drains it on a timer. The worker must never touch a widget.

### Dependency bootstrapping

`tools.py` downloads ffmpeg and Deno on first use into a per-user folder and prepends it to `PATH`, so `core.py` can go on calling plain `"ffmpeg"` and yt-dlp can find Deno by itself. Nothing needs admin rights. They are **not** bundled into the executable on purpose: that would add ~150 MB.

`suppress_console_windows()` sets `CREATE_NO_WINDOW` as a process-wide `Popen` default in the frozen build. That looks like a hack because it is one — `core.py` passes the flag to its own subprocesses, but yt-dlp spawns ffmpeg itself when merging streams and gives us no way to pass flags into those calls. Without it, black console boxes flash on screen mid-download.

### Packaging

`packaging/videoscraper.spec` builds a one-file windowed executable. Two things there matter: yt-dlp's extractors are loaded dynamically, so they need `collect_submodules("yt_dlp")` or the app builds cleanly and then fails on every URL; and UPX is off because it trips antivirus heuristics on a file non-technical users are downloading. `VideoScraper.exe --selftest` checks both of those from the exit code alone (a windowed exe has no console to print to) and runs in CI after every build.

## Known constraints (don't "fix" these without reading the README first)

- The `-maxrate`/`-bufsize` bitrate ceiling is not a hard/precise limit; a two-pass encode would be more precise but is intentionally not implemented.
- The fps cap is decided by an `ffprobe` call rather than `-fpsmax 30`, which would be one flag instead of a subprocess. `-fpsmax` needs ffmpeg 5.0+, and the Linux CLI path can find a distro ffmpeg 4.4 on PATH, where it is a hard error. If the floor ever moves to ffmpeg 5, `_source_fps()` can go.
- `_source_fps()` reads `r_frame_rate`, which for a variable-frame-rate source is the *maximum* rate and can be nonsense (`1000/1`). That errs towards capping, which is the safe direction — never towards leaving a 60fps video at 60.
- `outtmpl` truncates titles to 100 bytes and appends the video ID, to avoid Windows' ~260-char path limit (Facebook posts without a title can otherwise use the entire caption as the filename).
- Facebook often serves VP9; the ffmpeg re-encode step normalizes this to H.264 regardless.
- If format resolution ever fails with "Requested format is not available," the fix is almost never to tighten the yt-dlp selector — that looseness is deliberate. Diagnose with `python -m yt_dlp --list-formats "<url>"` instead.
- yt-dlp is frozen into the executable, so YouTube breakage needs a new build and release. CLI users just update the package. Switching the app to drive the standalone `yt-dlp.exe` as a subprocess would make it self-updating, at the cost of parsing its output instead of using the Python API.
