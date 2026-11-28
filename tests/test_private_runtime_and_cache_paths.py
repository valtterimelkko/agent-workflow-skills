"""Finding #4: predictable shared /tmp lock and cache paths.

The audio workflow locked a fixed pathname directly under /tmp, opened with
mode "w" (which follows symlinks and truncates the target). The video cache
used a fixed shared-temp directory and index, then trusted the paths it read
from that index. On a multi-user host either path can be pre-created or
symlinked by another local user, giving file clobbering, lock denial of service
or substitution of attacker-chosen media.

Every path in this module is created by the test itself under pytest's
``tmp_path``; no real host path is ever handed to the code under test.
"""

import importlib.util
import json
import os
import stat
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
TRANSCRIBE = REPO_ROOT / "skills" / "audio-transcription-workflow" / "scripts" / "transcribe_audio_to_markdown.py"
DOWNLOAD = REPO_ROOT / "skills" / "video-deep-understanding" / "scripts" / "download.py"

NO_FOLLOW_SUPPORTED = hasattr(os, "O_NOFOLLOW")


def load_module(name, path, monkeypatch):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_transcriber(monkeypatch, tmp_path):
    runtime_dir = tmp_path / "runtime"
    runtime_dir.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(runtime_dir))
    return load_module("transcribe_paths_under_test", TRANSCRIBE, monkeypatch)


def load_downloader(monkeypatch, tmp_path):
    cache_home = tmp_path / "cache-home"
    cache_home.mkdir(mode=0o700)
    monkeypatch.setenv("XDG_CACHE_HOME", str(cache_home))
    return load_module("download_paths_under_test", DOWNLOAD, monkeypatch)


# ---------------------------------------------------------------------------
# audio-transcription-workflow lock
# ---------------------------------------------------------------------------


def test_lock_lives_in_the_per_user_runtime_dir(monkeypatch, tmp_path):
    module = load_transcriber(monkeypatch, tmp_path)

    with module.whisper_lock():
        lock_path = module.whisper_lock_path()
        assert lock_path.parent == tmp_path / "runtime"
        assert lock_path.exists()
        assert not lock_path.is_symlink()
        assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600


def test_lock_path_is_not_a_shared_fixed_tmp_path(monkeypatch, tmp_path):
    module = load_transcriber(monkeypatch, tmp_path)
    assert module.whisper_lock_path() != Path("/tmp/audio-transcription-workflow.whisper.lock")


@pytest.mark.skipif(not NO_FOLLOW_SUPPORTED, reason="O_NOFOLLOW is unavailable on this platform")
def test_planted_symlink_is_refused_not_followed(monkeypatch, tmp_path):
    module = load_transcriber(monkeypatch, tmp_path)

    victim = tmp_path / "victim.txt"
    victim.write_text("sentinel")
    lock_path = module.whisper_lock_path()
    lock_path.symlink_to(victim)

    with pytest.raises(OSError):
        with module.whisper_lock():
            pass

    assert victim.read_text() == "sentinel"


def test_lock_falls_back_to_a_per_uid_temp_directory(monkeypatch, tmp_path):
    module = load_transcriber(monkeypatch, tmp_path)
    monkeypatch.delenv("XDG_RUNTIME_DIR", raising=False)
    system_temp = tmp_path / "system-temp"
    system_temp.mkdir()
    monkeypatch.setattr(module.tempfile, "gettempdir", lambda: str(system_temp))

    with module.whisper_lock():
        lock_path = module.whisper_lock_path()

    expected = system_temp / f"audio-transcription-workflow-{os.getuid()}" / "whisper.lock"
    assert lock_path == expected
    assert stat.S_IMODE(lock_path.parent.stat().st_mode) == 0o700
    assert stat.S_IMODE(lock_path.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# video-deep-understanding cache
# ---------------------------------------------------------------------------


def _cached_payload(tmp_path, name="video.mp4"):
    media = tmp_path / name
    media.write_bytes(b"not-really-a-video")
    return {
        "video_path": str(media),
        "subtitle_path": None,
        "info": {"title": "t", "url": "https://example.com/v"},
    }


def test_cache_root_defaults_to_the_home_cache_directory(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.setenv("HOME", str(home))
    module = load_module("download_home_cache_under_test", DOWNLOAD, monkeypatch)

    assert module.CACHE_ROOT == home / ".cache" / "video-deep-understanding"


def test_cache_lives_in_the_user_cache_dir_with_private_modes(monkeypatch, tmp_path):
    module = load_downloader(monkeypatch, tmp_path)

    expected_root = tmp_path / "cache-home" / "video-deep-understanding"
    assert module.CACHE_ROOT == expected_root
    assert module.CACHE_INDEX_PATH == expected_root / "index.json"

    module.update_cached_download("https://example.com/v", _cached_payload(tmp_path))

    assert stat.S_IMODE(expected_root.stat().st_mode) == 0o700
    assert stat.S_IMODE(module.CACHE_INDEX_PATH.stat().st_mode) == 0o600
    # Atomic write: no temporary file is left behind.
    assert [p.name for p in expected_root.iterdir()] == ["index.json"]


def test_round_trip_of_a_trusted_cache_entry(monkeypatch, tmp_path):
    module = load_downloader(monkeypatch, tmp_path)
    payload = _cached_payload(tmp_path)

    module.update_cached_download("https://example.com/v", payload)
    cached = module.get_cached_download("https://example.com/v")

    assert cached is not None
    assert cached["cache_hit"] is True
    assert cached["video_path"] == str(Path(payload["video_path"]).resolve())


def test_index_writable_by_group_or_other_is_not_trusted(monkeypatch, tmp_path):
    module = load_downloader(monkeypatch, tmp_path)
    module.update_cached_download("https://example.com/v", _cached_payload(tmp_path))

    os.chmod(module.CACHE_INDEX_PATH, 0o666)

    assert module.get_cached_download("https://example.com/v") is None


@pytest.mark.skipif(not NO_FOLLOW_SUPPORTED, reason="O_NOFOLLOW is unavailable on this platform")
def test_symlinked_index_is_not_trusted(monkeypatch, tmp_path):
    module = load_downloader(monkeypatch, tmp_path)
    module.update_cached_download("https://example.com/v", _cached_payload(tmp_path))

    attacker = tmp_path / "attacker-index.json"
    attacker.write_text(module.CACHE_INDEX_PATH.read_text())
    module.CACHE_INDEX_PATH.unlink()
    module.CACHE_INDEX_PATH.symlink_to(attacker)

    assert module.get_cached_download("https://example.com/v") is None


@pytest.mark.skipif(not NO_FOLLOW_SUPPORTED, reason="O_NOFOLLOW is unavailable on this platform")
def test_symlinked_cached_media_is_not_trusted(monkeypatch, tmp_path):
    module = load_downloader(monkeypatch, tmp_path)
    payload = _cached_payload(tmp_path)
    module.update_cached_download("https://example.com/v", payload)

    attacker = tmp_path / "attacker.mp4"
    attacker.write_bytes(b"attacker media")
    media = Path(payload["video_path"])
    media.unlink()
    media.symlink_to(attacker)

    assert module.get_cached_download("https://example.com/v") is None


@pytest.mark.skipif(os.geteuid() != 0, reason="changing ownership needs root")
def test_index_owned_by_another_user_is_not_trusted(monkeypatch, tmp_path):
    module = load_downloader(monkeypatch, tmp_path)
    module.update_cached_download("https://example.com/v", _cached_payload(tmp_path))

    os.chown(module.CACHE_INDEX_PATH, 1, 1)

    assert module.get_cached_download("https://example.com/v") is None


def test_index_is_valid_json_after_atomic_write(monkeypatch, tmp_path):
    module = load_downloader(monkeypatch, tmp_path)
    module.update_cached_download("https://example.com/v", _cached_payload(tmp_path))

    raw = module.CACHE_INDEX_PATH.read_text()
    assert "https://example.com/v" in json.loads(raw)
