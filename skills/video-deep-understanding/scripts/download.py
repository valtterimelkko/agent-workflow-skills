#!/usr/bin/env python3
"""Download a video via yt-dlp, or resolve a local file path.

Also fetches subtitles (manual first, then auto-generated) in VTT format so
transcribe.py can parse them without needing Whisper.

Uses a residential proxy (REDDIT_PROXY_URL) when available to bypass YouTube
bot detection, loading credentials via the shared credential hierarchy.

Successful URL downloads are cached in the per-user cache directory
($XDG_CACHE_HOME or ~/.cache/video-deep-understanding) so focused follow-up runs
can reuse the local file instead of re-downloading the source. The index is
written atomically with 0600 permissions and only trusted when it is a regular
file owned by the current user.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.parse import urlparse

# Load shared credential helper (env var → per-skill .env → ~/.bashrc fallback)
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / 'shared'))
from credentials import load_credential  # type: ignore


def video_config_file() -> Path:
    """The per-skill config file that scripts/setup.py scaffolds and README documents."""
    return Path.home() / ".config" / "video-deep-understanding" / ".env"


VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".m4v", ".avi", ".flv", ".wmv"}


def _cache_root() -> Path:
    """Per-user cache directory (``$XDG_CACHE_HOME`` or ``~/.cache``).

    A fixed directory under the shared temp dir would let another local user
    pre-create the index or symlink it, poisoning later downloads.
    """
    base = os.environ.get("XDG_CACHE_HOME")
    root = Path(base) if base else Path.home() / ".cache"
    return root / "video-deep-understanding"


CACHE_ROOT = _cache_root()
CACHE_INDEX_PATH = CACHE_ROOT / "index.json"


def is_url(source: str) -> bool:
    parsed = urlparse(source)
    return parsed.scheme in ("http", "https")


def resolve_local(path: str) -> dict:
    p = Path(path).expanduser().resolve()
    if not p.exists():
        raise SystemExit(f"File not found: {p}")
    if p.suffix.lower() not in VIDEO_EXTS:
        print(
            f"[vdu] warning: {p.suffix} is not a known video extension, proceeding anyway",
            file=sys.stderr,
        )
    # Discover subtitle files next to the video (same basename, .vtt/.srt)
    subtitle: str | None = None
    for ext in (".vtt", ".en.vtt", ".srt", ".en.srt"):
        candidate = p.with_suffix(ext)
        if candidate.exists():
            subtitle = str(candidate)
            break
    return {
        "video_path": str(p),
        "subtitle_path": subtitle,
        "info": {"title": p.name, "url": str(p)},
        "downloaded": False,
        "cache_hit": False,
    }


def _pick_subtitle(out_dir: Path) -> Path | None:
    candidates = sorted(out_dir.glob("video*.vtt"))
    if not candidates:
        return None
    preferred = [c for c in candidates if ".en" in c.name]
    return preferred[0] if preferred else candidates[0]


def _pick_video(out_dir: Path) -> Path | None:
    for ext in (".mp4", ".mkv", ".webm", ".mov"):
        for candidate in out_dir.glob(f"video*{ext}"):
            return candidate
    for candidate in out_dir.glob("video.*"):
        if candidate.suffix.lower() in VIDEO_EXTS:
            return candidate
    return None


def _get_proxy_url() -> str | None:
    """Load residential proxy URL via shared credential loader."""
    config_file = video_config_file()
    try:
        return load_credential('VIDEO_PROXY_URL', required=False, config_file=config_file) or load_credential('REDDIT_PROXY_URL', required=False, config_file=config_file)  # type: ignore
    except Exception:
        return None


def _read_cache_index() -> dict[str, dict]:
    """Read the cache index, failing closed on untrusted file metadata.

    The index is only trusted when it is a regular file (never a symlink),
    owned by the current user and not writable by group or other. Anything
    unexpected is treated as an empty cache.
    """
    flags = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(CACHE_INDEX_PATH, flags)
    except OSError:
        return {}
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            return {}
        if st.st_uid != os.getuid() or st.st_mode & 0o022:
            return {}
        with os.fdopen(fd, encoding="utf-8") as handle:
            fd = -1
            loaded = json.load(handle)
        return loaded if isinstance(loaded, dict) else {}
    except (OSError, ValueError):
        return {}
    finally:
        if fd >= 0:
            os.close(fd)


def _write_cache_index(index: dict[str, dict]) -> None:
    """Write the index atomically with 0600 permissions in a 0700 directory."""
    CACHE_ROOT.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".index-", dir=CACHE_ROOT)
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            fd = -1
            json.dump(index, handle, indent=2)
        # os.replace swaps the directory entry itself, so a pre-planted symlink
        # at the index path is replaced rather than followed.
        os.replace(tmp_path, CACHE_INDEX_PATH)
        tmp_path = None
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp_path is not None and os.path.exists(tmp_path):
            os.unlink(tmp_path)


def _trusted_cached_file(path: str | None) -> Path | None:
    """Return the path only when it is a regular file the current user owns."""
    if not path:
        return None
    try:
        candidate = Path(path)
        st = candidate.lstat()
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        return None
    if st.st_mode & 0o022:
        return None
    return candidate


def get_cached_download(url: str) -> dict | None:
    entry = _read_cache_index().get(url)
    if not isinstance(entry, dict):
        return None

    video = _trusted_cached_file(entry.get("video_path"))
    subtitle = _trusted_cached_file(entry.get("subtitle_path"))
    if video is None:
        return None

    info = entry.get("info") or {"url": url}
    return {
        "video_path": str(video.resolve()),
        "subtitle_path": str(subtitle.resolve()) if subtitle else None,
        "info": info,
        "downloaded": False,
        "cache_hit": True,
    }


def update_cached_download(url: str, payload: dict) -> None:
    index = _read_cache_index()
    index[url] = {
        "video_path": payload["video_path"],
        "subtitle_path": payload.get("subtitle_path"),
        "info": payload.get("info") or {"url": url},
    }
    _write_cache_index(index)


def classify_yt_dlp_failure(log_text: str) -> str:
    lower = log_text.lower()
    if "sign in to confirm you’re not a bot" in lower or "sign in to confirm you're not a bot" in lower:
        return (
            "yt-dlp hit a YouTube bot challenge. Reuse a previously cached local copy if available, "
            "or configure cookies / a residential proxy before retrying."
        )
    if "http error 403" in lower or "forbidden" in lower:
        return (
            "yt-dlp was denied the media download (HTTP 403). This often happens on repeated YouTube reruns; "
            "prefer a cached local copy, or retry with cookies / proxy support."
        )
    if "no supported javascript runtime" in lower:
        return (
            "yt-dlp could not find a supported JavaScript runtime. Install node, bun, or deno to improve "
            "YouTube extraction reliability."
        )
    if "cookies" in lower and "browser" in lower:
        return "yt-dlp appears to need browser cookies for this source. Export cookies or use --cookies-from-browser."
    return "yt-dlp failed before producing a local video file. Review the stderr above for source-specific details."


def _emit_process_output(result: subprocess.CompletedProcess[str]) -> None:
    if result.stdout:
        print(result.stdout, file=sys.stderr, end="" if result.stdout.endswith("\n") else "\n")
    if result.stderr:
        print(result.stderr, file=sys.stderr, end="" if result.stderr.endswith("\n") else "\n")


def download_url(url: str, out_dir: Path) -> dict:
    if shutil.which("yt-dlp") is None:
        raise SystemExit("yt-dlp is not installed. Install with: brew install yt-dlp")

    cached = get_cached_download(url)
    if cached is not None:
        print(f"[vdu] reusing cached local download for {url}", file=sys.stderr)
        return cached

    out_dir.mkdir(parents=True, exist_ok=True)
    output_template = str(out_dir / "video.%(ext)s")

    cmd = [
        "yt-dlp",
        "-N", "8",
        "-f", "bv*[height<=720]+ba/b[height<=720]/bv+ba/b",
        "--merge-output-format", "mp4",
        "--write-info-json",
        "--write-subs",
        "--write-auto-subs",
        "--sub-langs", "en,en-US,en-GB,en-orig",
        "--sub-format", "vtt",
        "--convert-subs", "vtt",
        "--no-playlist",
        "--ignore-errors",
        "-o", output_template,
        url,
    ]

    env = dict(subprocess.os.environ)
    proxy_url = _get_proxy_url()
    if proxy_url:
        # The proxy URL usually embeds user:password, so it travels only in the
        # environment (yt-dlp honours HTTP_PROXY/HTTPS_PROXY) and never on the
        # command line, where other local users could read it from /proc.
        env["HTTP_PROXY"] = proxy_url
        env["HTTPS_PROXY"] = proxy_url
        print(f"[vdu] using residential proxy for download", file=sys.stderr)

    result = subprocess.run(cmd, capture_output=True, text=True, env=env)
    _emit_process_output(result)

    video = _pick_video(out_dir)
    if video is None:
        combined_log = "\n".join(part for part in (result.stdout, result.stderr) if part)
        raise SystemExit(
            f"{classify_yt_dlp_failure(combined_log)} "
            f"(yt-dlp exit {result.returncode}; no video file in {out_dir})"
        )

    subtitle = _pick_subtitle(out_dir)
    info_path = out_dir / "video.info.json"
    info: dict = {}
    if info_path.exists():
        try:
            raw = json.loads(info_path.read_text())
            info = {
                "title": raw.get("title"),
                "uploader": raw.get("uploader") or raw.get("channel"),
                "duration": raw.get("duration"),
                "url": raw.get("webpage_url") or url,
            }
        except Exception:
            info = {"url": url}

    payload = {
        "video_path": str(video.resolve()),
        "subtitle_path": str(subtitle.resolve()) if subtitle else None,
        "info": info or {"url": url},
        "downloaded": True,
        "cache_hit": False,
    }
    update_cached_download(url, payload)
    return payload


def download(source: str, out_dir: Path) -> dict:
    if is_url(source):
        return download_url(source, out_dir)
    return resolve_local(source)


if __name__ == "__main__":
    if len(sys.argv) < 3:
        print("usage: download.py <url-or-path> <out-dir>", file=sys.stderr)
        raise SystemExit(2)
    result = download(sys.argv[1], Path(sys.argv[2]))
    print(json.dumps(result, indent=2))
