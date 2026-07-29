import yt_dlp
import subprocess
import os
import sys
import argparse

MAX_WIDTH = 1920
MAX_HEIGHT = 1080
MAX_FPS = 30
MAX_BITRATE_BPS = 10_000_000  # 10 Mbps


def download_video(url: str, output_dir: str = "downloads") -> str:
    """
    Download the best available video+audio and mux to mp4.
    Resolution/fps/bitrate/codec enforcement happens later via ffmpeg
    (enforce_spec), not here — this avoids format-selector failures on
    sites like Facebook where height/fps/ext metadata is inconsistent
    or where videos are portrait-oriented (e.g. Reels).
    """
    os.makedirs(output_dir, exist_ok=True)

    ydl_opts = { # type: ignore
        "format": "bestvideo+bestaudio/best",
        "merge_output_format": "mp4",
        "outtmpl": os.path.join(output_dir, "%(title).100B [%(id)s].%(ext)s"),
        "noplaylist": True,
        "remote_components": ["ejs:github"],
    }

    with yt_dlp.YoutubeDL(ydl_opts) as ydl: # type: ignore
        info = ydl.extract_info(url, download=True)
        filepath = ydl.prepare_filename(info)
        base, _ = os.path.splitext(filepath)
        mp4_path = base + ".mp4"
        return mp4_path if os.path.exists(mp4_path) else filepath


def enforce_spec(input_path: str, output_path: str) -> None:
    """
    Re-encode to guarantee H.264, <=1920x1080 (preserving orientation/aspect
    ratio -- portrait sources stay portrait, just scaled down), <=30fps,
    <=10Mbps, regardless of what the source actually was.
    """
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
        output_path,
    ]
    subprocess.run(cmd, check=True)


def read_url_file(path: str) -> list: # type: ignore
    """
    Read URLs from a text file, one per line. Blank lines and lines
    starting with '#' are ignored so lists can be commented.
    """
    with open(path, "r", encoding="utf-8") as f:
        lines = [line.strip() for line in f]
    return [line for line in lines if line and not line.startswith("#")] # type: ignore


def render_progress(done: int, total: int, width: int = 30) -> str:
    """
    Render an overall batch progress bar, e.g. '[######------] 2/5 (40%)'.
    Deliberately ASCII rather than block characters -- output may be piped
    to a file, where a cp1252 console encoding would choke on Unicode.
    """
    filled = round(width * done / total) if total else width
    pct = round(100 * done / total) if total else 100
    return f"[{'#' * filled}{'-' * (width - filled)}] {done}/{total} ({pct}%)"


def process_url(url: str) -> str:
    """
    Download a single URL and re-encode it to spec, then delete the raw
    download so only the spec-compliant file is kept. Returns the path to
    the final file.
    """
    raw_path = download_video(url)
    print(f"Downloaded: {raw_path}")

    base, _ = os.path.splitext(raw_path)
    final_path = base + "_spec.mp4"
    enforce_spec(raw_path, final_path)

    os.remove(raw_path)
    print(f"Spec-compliant output: {final_path}")
    return final_path


def main():
    parser = argparse.ArgumentParser(
        description="Download videos and re-encode them to a consistent spec."
    )
    parser.add_argument(
        "urls",
        nargs="*",
        help="One or more video URLs (always quote them -- '&' breaks unquoted URLs).",
    )
    parser.add_argument(
        "-f", "--file",
        help="Path to a text file containing one URL per line "
             "(blank lines and lines starting with '#' are ignored).",
    )
    args = parser.parse_args()

    urls = list(args.urls)
    if args.file:
        try:
            urls = read_url_file(args.file) + urls # type: ignore
        except OSError as e:
            print(f"Could not read URL file: {e}")
            sys.exit(1)

    if not urls:
        parser.print_help()
        sys.exit(1)

    total = len(urls) # type: ignore
    batch = total > 1
    failures = []

    # The bar is redrawn between items rather than pinned to the bottom of
    # the terminal: yt-dlp and ffmpeg both write their own progress output
    # while an item runs, and would scribble over a persistent line.
    for i, url in enumerate(urls, 1): # type: ignore
        if batch:
            print(f"\n{render_progress(i - 1, total)}  Starting {i}/{total}")
        print(f"=== {url} ===")
        try:
            process_url(url)
        except Exception as e:
            # One bad URL shouldn't abandon the rest of the list.
            print(f"FAILED: {url}\n  {e}")
            failures.append(url) # type: ignore

    done = total - len(failures) # type: ignore
    if batch:
        print(f"\n{render_progress(total, total)}")
    print(f"Finished: {done}/{total} succeeded.") # type: ignore
    if failures:
        print("Failed URLs:")
        for url in failures: # type: ignore
            print(f"  {url}")
        sys.exit(1)


if __name__ == "__main__":
    main()