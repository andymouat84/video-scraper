# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A single-file Python script (`main.py`) that downloads videos from YouTube/Facebook and re-encodes them to a consistent spec: MP4/H.264, max 1920x1080, max 30fps, max 10 Mbps bitrate.

## Running

```powershell
python main.py "<video URL>" ["<video URL>" ...]
python main.py --file urls.txt
```

Always quote URLs passed on the command line — unquoted URLs containing `&` get mangled by the shell. `--file` takes one URL per line; blank lines and `#` comments are skipped.

Dependencies: `yt-dlp` (pip package), `ffmpeg` (must be on PATH), and Deno (required for `yt-dlp` to solve YouTube's JS challenges via `remote_components: ["ejs:github"]`). There is no requirements.txt/pyproject.toml — dependencies are installed ad hoc per the README.

There are no tests, lint config, or build steps in this repo.

## Architecture

The script is a strict two-stage pipeline, and this separation is intentional — don't collapse it:

1. **`download_video()`** — uses `yt-dlp` with a deliberately loose format selector (`bestvideo+bestaudio/best`). It does **not** attempt to enforce resolution/fps/bitrate/codec at download time, because strict format selectors fail unpredictably on sites like Facebook where height/fps/ext metadata is inconsistent or videos are portrait (Reels).
2. **`enforce_spec()`** — takes whatever `download_video()` produced and re-encodes with `ffmpeg` to guarantee the target spec (H.264, capped resolution preserving aspect ratio/orientation, capped fps, capped bitrate via `-maxrate`/`-bufsize`). This runs regardless of what the source format actually was.

`process_url()` chains the two: download → `<name>.mp4`, then enforce → `<name>_spec.mp4`, then delete the raw download so only the spec file remains in `downloads/`. The raw file is deliberately only removed after `enforce_spec()` returns successfully — a failed encode leaves it behind for inspection.

`main()` parses args (positional URLs and/or `--file`) and loops over `process_url()`, catching per-URL exceptions so one bad URL doesn't abandon the rest of the batch. It prints a summary and exits 1 if any URL failed.

`render_progress()` builds the batch progress bar, printed by `main()` as each video starts (and once at the end), only when there's more than one URL. Two things there are deliberate: it's ASCII rather than block characters, because redirected output on Windows can hit a cp1252 encode error on Unicode; and it's reprinted between items rather than held on one line with `\r`, because `yt-dlp` and `ffmpeg` write their own progress output while an item is running and would overwrite a pinned bar.

The `MAX_WIDTH` / `MAX_HEIGHT` / `MAX_FPS` / `MAX_BITRATE_BPS` constants at the top of `main.py` are the single source of truth for the target spec — change them there, not per-call.

## Known constraints (don't "fix" these without reading the README first)

- The `-maxrate`/`-bufsize` bitrate cap is not a hard/precise limit; a two-pass encode would be more precise but is intentionally not implemented.
- `outtmpl` truncates titles to 100 bytes and appends the video ID, to avoid Windows' ~260-char path limit (Facebook posts without a title can otherwise use the entire caption as the filename).
- Facebook often serves VP9; the ffmpeg re-encode step normalizes this to H.264 regardless.
- If format resolution ever fails with "Requested format is not available," the fix is almost never to tighten the yt-dlp selector — that looseness is deliberate. Diagnose with `python -m yt_dlp --list-formats "<url>"` instead.
