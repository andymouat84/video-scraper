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

There are no tests, lint config, or build steps beyond the PyInstaller packaging described below.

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
2. **`enforce_spec()`** — takes whatever `download_video()` produced and re-encodes with `ffmpeg` to guarantee the target spec (H.264, capped resolution preserving aspect ratio/orientation, capped fps, capped bitrate via `-maxrate`/`-bufsize`). This runs regardless of what the source format actually was.

`process_url()` chains the two: download → `<name>.mp4`, then enforce → `<name>_spec.mp4`, then delete the raw download so only the spec file remains. The raw file is deliberately only removed after `enforce_spec()` returns successfully — a failed encode leaves it behind for inspection. `process_batch()` loops over URLs, catching per-URL exceptions so one bad URL doesn't abandon the rest.

The `MAX_WIDTH` / `MAX_HEIGHT` / `MAX_FPS` / `MAX_BITRATE_BPS` constants at the top of `core.py` are the single source of truth for the target spec — change them there, not per-call.

### Why core.py has no UI in it

Both front ends drive the same functions, so progress and messages travel through optional `on_log` / `on_progress` / `on_item` callbacks, and every long step takes a `cancel` event. Keep it that way: `core.py` must not print or touch a widget.

- `quiet=True` diverts yt-dlp's console output into `on_log`, for the window, which has no console. The CLI leaves it off so yt-dlp's own progress display keeps working.
- `enforce_spec()` keeps a plain `subprocess.run()` path when no callbacks are passed, so console runs still show ffmpeg's familiar output. With callbacks it parses `-progress pipe:1` instead. ffmpeg reports `out_time_us` in **microseconds** despite some fields being named `_ms`, and can emit `N/A` before the first frame.
- The GUI runs the pipeline on a worker thread that only ever posts tuples onto a queue; the UI thread drains it on a timer. The worker must never touch a widget.

### Dependency bootstrapping

`tools.py` downloads ffmpeg and Deno on first use into a per-user folder and prepends it to `PATH`, so `core.py` can go on calling plain `"ffmpeg"` and yt-dlp can find Deno by itself. Nothing needs admin rights. They are **not** bundled into the executable on purpose: that would add ~150 MB.

`suppress_console_windows()` sets `CREATE_NO_WINDOW` as a process-wide `Popen` default in the frozen build. That looks like a hack because it is one — `core.py` passes the flag to its own subprocesses, but yt-dlp spawns ffmpeg itself when merging streams and gives us no way to pass flags into those calls. Without it, black console boxes flash on screen mid-download.

### Packaging

`packaging/videoscraper.spec` builds a one-file windowed executable. Two things there matter: yt-dlp's extractors are loaded dynamically, so they need `collect_submodules("yt_dlp")` or the app builds cleanly and then fails on every URL; and UPX is off because it trips antivirus heuristics on a file non-technical users are downloading. `VideoScraper.exe --selftest` checks both of those from the exit code alone (a windowed exe has no console to print to) and runs in CI after every build.

## Known constraints (don't "fix" these without reading the README first)

- The `-maxrate`/`-bufsize` bitrate cap is not a hard/precise limit; a two-pass encode would be more precise but is intentionally not implemented.
- `outtmpl` truncates titles to 100 bytes and appends the video ID, to avoid Windows' ~260-char path limit (Facebook posts without a title can otherwise use the entire caption as the filename).
- Facebook often serves VP9; the ffmpeg re-encode step normalizes this to H.264 regardless.
- If format resolution ever fails with "Requested format is not available," the fix is almost never to tighten the yt-dlp selector — that looseness is deliberate. Diagnose with `python -m yt_dlp --list-formats "<url>"` instead.
- yt-dlp is frozen into the executable, so YouTube breakage needs a new build and release. CLI users just update the package. Switching the app to drive the standalone `yt-dlp.exe` as a subprocess would make it self-updating, at the cost of parsing its output instead of using the Python API.
