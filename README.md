# VideoScraper

Downloads videos from YouTube and Facebook and re-encodes them to a consistent spec: **MP4 / H.264, max 1920x1080, max 30fps, max 10 Mbps bitrate.**

There are two ways to use it:

- **The app** — a normal Windows program. Nothing to install, nothing to type. [Jump to instructions](#using-the-app).
- **The command line** — for scripting and batch jobs. [Jump to instructions](#using-the-command-line).

---

## Using the app

### 1. Get it

Download **VideoScraper.exe** from the [Releases page](../../releases) and save it anywhere — your Desktop is fine. That single file *is* the whole program; there's no installer.

### 2. Open it

Double-click it.

> **"Windows protected your PC"**
> Windows shows this warning for any program it hasn't seen before. Click **More info**, then **Run anyway**. You only have to do this the first time.

### 3. Use it

1. Paste your video links into the big box — **one link per line**. (Or click **Load list from file...** to pull them from a text file.)
2. Check the **Save videos to** folder, and change it if you'd like them somewhere else.
3. Click **Download**.

The bar shows how it's getting on, and the panel underneath keeps a running commentary. When it's finished it offers to open the folder for you.

**The first time you click Download, it needs to fetch two helper programs** (about 150 MB) and will say so. That happens once — after that it goes straight to downloading.

### Where the videos go

By default: **Videos → VideoScraper** in your user folder. Each video is saved as a single `.mp4` file, already converted to spec.

### If something goes wrong

**One of my links didn't work.**
The app carries on with the rest of the list and shows you which ones failed at the end. Usually it means the video is private, deleted, or region-locked — check that it plays in a normal browser.

**It says it can't set up the helper programs.**
It needs internet access the first time you use it. If you're on a work or school network, a firewall may be blocking the download.

**A YouTube video won't download, but it plays fine in my browser.**
YouTube changes how its site works fairly often, which breaks the downloader until it's updated. That fix needs a new version of the app — see [Keeping it working](#keeping-it-working) below.

**My antivirus is suspicious of it.**
Programs packaged this way are a common false positive, because the file unpacks itself when it runs. The [build workflow](.github/workflows/build-windows.yml) shows exactly how the file was produced from this source code.

---

## Using the command line

Everything the app does is also available as a script.

```powershell
python main.py "<video URL>" ["<video URL>" ...]
python main.py --file urls.txt
python main.py --file urls.txt -o "C:\Videos"
```

Running `python main.py` with **no arguments opens the app window** instead.

**Always quote URLs** — YouTube URLs often contain `&`, which your shell will otherwise interpret as "run in background," silently truncating the URL. URLs inside a `--file` list don't need quoting, since the shell never sees them.

| Option | What it does |
|---|---|
| `-f`, `--file` | Read URLs from a text file, one per line. Blank lines and lines starting with `#` are ignored. |
| `-o`, `--output-dir` | Where to save the videos (default: `downloads`). |
| `--setup` | Download ffmpeg and Deno into the app's own folder, then exit. |

A failed URL doesn't abandon the rest of the list: the run continues, prints a summary of what succeeded, lists the failures, and exits with status 1 if anything failed.

### Output

One file per video: `<name>_spec.mp4`, re-encoded to the target spec. The raw download is deleted once the re-encode succeeds — if the re-encode fails, it's left in place so you can inspect it.

### Requirements

| Tool | Purpose | Install |
|---|---|---|
| Python 3.10+ | Runs the script | Already installed if you're reading this |
| `yt-dlp` 2025.11.12+ | Downloads video/audio | `pip install -r requirements.txt` |
| `ffmpeg` (with `ffprobe`) | Re-encodes to spec; `ffprobe` reads the source frame rate | `python main.py --setup`, or `winget install ffmpeg` |
| Deno | Solves YouTube's JS challenges | `python main.py --setup`, or `winget install DenoLand.Deno` |

`--setup` puts both tools in the app's own folder (`%LOCALAPPDATA%\VideoScraper\bin`) and needs no admin rights. If you install them system-wide with `winget` instead, open a new terminal window afterward — PATH changes don't apply to already-open ones.

Deno is required because YouTube increasingly gates format extraction behind JavaScript challenges. Without it, some or all formats may fail to resolve.

Python 3.10 is the floor because yt-dlp dropped Python 3.9 in its 2025.10.22 release, and yt-dlp 2025.11.12 is the floor because that is the first release with the `remote_components` option this project passes for those challenges — an older yt-dlp accepts the option without complaint and then fails to resolve YouTube formats.

---

## Building the app

The build runs on Windows and produces `dist\VideoScraper.exe`.

**On GitHub** (no Windows machine needed): go to Actions → **Build Windows app** → **Run workflow**, then download the `VideoScraper-windows` artifact when it finishes. Pushing a `v*` tag builds it and attaches it to a release.

**Locally**, on Windows:
```powershell
cd packaging
.\build.ps1
```

ffmpeg and Deno are deliberately *not* bundled — they'd add roughly 150 MB to the file. The app fetches them on first run instead.

### Checks

Linting and type-checking run on every push ([workflow](.github/workflows/checks.yml)), and locally with:

```powershell
python -m pip install -r requirements.txt -r requirements-dev.txt
ruff check .        # add --fix to apply the automatic fixes
mypy                # strict mode; paths come from pyproject.toml
```

Both are configured in `pyproject.toml`. There are no tests.

### Keeping it working

yt-dlp is baked into the executable, so when YouTube breaks it — which happens every few months — fixing it means publishing a new build:

```powershell
python -m pip install -U yt-dlp   # refresh requirements.txt if you pin it
git tag v1.0.1 && git push --tags # CI builds and attaches the new .exe
```

Command-line users don't have this problem; `python -m pip install -U yt-dlp` is enough.

---

## Configuration

The target spec lives at the top of `videoscraper/core.py`:

```python
MAX_WIDTH = 1920
MAX_HEIGHT = 1080
MAX_FPS = 30
MAX_BITRATE_BPS = 10_000_000  # 10 Mbps
QUALITY_CRF = 20              # lower is better quality and a bigger file
```

These are all ceilings. A 720p 24fps clip stays 720p and 24fps; only sources that exceed a limit are brought down to it. `QUALITY_CRF` is what actually decides the bitrate of any given video — 18 is visually lossless, 23 is x264's default — while `MAX_BITRATE_BPS` only clips the peaks.

If a video requires you to be logged in (private/unlisted content), export cookies from your browser (e.g. via the "Get cookies.txt" extension) and add this to `ydl_opts` in `videoscraper/core.py`:
```python
"cookiefile": "cookies.txt",
```

---

## Troubleshooting (command line)

**`ModuleNotFoundError: No module named 'yt_dlp'`**
`pip install` and the `python` command are pointing at different environments. Check with `where python` and `python -m pip show yt-dlp` — reinstall via the same interpreter if they don't match.

**`ModuleNotFoundError: No module named 'tkinter'`**
Only affects the app window, not the command line. On Windows, reinstall Python with the "tcl/tk and IDLE" option ticked; on Linux, install your distribution's `python3-tk` package.

**`Requested format is not available`**
Usually means the format selector was too strict for the source (e.g. Facebook Reels report metadata differently than YouTube, or are portrait rather than landscape). Run `python -m yt_dlp --list-formats "<url>"` to see what's actually available. The current selector (`bestvideo+bestaudio/best`) is intentionally loose — all spec enforcement happens later via ffmpeg — so this shouldn't recur, but if it does, that command is the first diagnostic step.

**`Unable to open file` / `Invalid argument` on the download path**
Windows has a path length limit (~260 characters by default). Some platforms (notably Facebook, for videos without a real title) use the entire post caption as the filename, which can blow past this limit. The current `outtmpl` truncates titles to 100 bytes and appends the video ID to avoid this. If you still hit it, you can enable long path support system-wide:
```powershell
# Run as Administrator, then reboot
New-ItemProperty -Path "HKLM:\SYSTEM\CurrentControlSet\Control\FileSystem" -Name "LongPathsEnabled" -Value 1 -PropertyType DWORD -Force
```

**`This video is not available` (YouTube)**
First, confirm the video actually plays in a normal browser — if it's deleted, private, or region-locked, no configuration will fix that. If it does play fine:
1. Make sure Deno is installed (`python main.py --setup`).
2. Make sure `remote_components: ["ejs:github"]` is set in `ydl_opts` (already included) — this allows yt-dlp to fetch the challenge-solving script it needs.
3. Update yt-dlp, since YouTube's anti-bot measures change frequently:
   ```powershell
   python -m pip install -U yt-dlp
   ```

**yt-dlp extraction errors in general**
YouTube/Facebook change their internal APIs often. Updating yt-dlp usually resolves newly-introduced breakage:
```powershell
python -m pip install -U yt-dlp
```

---

## Notes

- Only use this for content you have the rights to download (your own uploads, licensed content, etc.). Downloading copyrighted material without rights may violate the platform's Terms of Service.
- Bitrate is set with `-crf` constrained by `-maxrate`/`-bufsize`, so each video gets the bitrate it needs and 10 Mbps is a ceiling rather than a target — a short 360p clip comes out a few hundred KB, not 10 Mbps' worth. The ceiling allows some variability; for a hard, consistent bitrate target, a two-pass ffmpeg encode is more precise — not currently implemented here.
- The frame rate is capped, not fixed: `ffprobe` reads the source rate first, and 30fps is only forced on sources faster than that. If `ffprobe` isn't available the cap is applied regardless, which is harmless — it just means a 24fps source comes out at 30fps.
- Facebook often serves video in VP9 rather than H.264; the ffmpeg re-encode step converts this regardless, so the final output is always H.264.
