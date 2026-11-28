"""Finding #5: secrets and credentialed proxy URLs must not travel on command lines.

- video-deep-understanding/download.py put the residential proxy URL into the
  yt-dlp argv even though it already exported HTTP_PROXY/HTTPS_PROXY.
- youtube-search accepted --api-key and amazon-uk-scraper accepted --proxy-url,
  both of which expose the secret in process listings and shell history. The
  flags stay working (deprecation, not removal) but must warn loudly and point
  at the environment/config route plus key rotation.
"""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE_PROXY = "http://fake-user:fake-pass@proxy.example:8000"
FAKE_KEY = "sk-test-FAKE-youtube-key-0000"


def load_script(path, name):
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


def test_yt_dlp_receives_the_proxy_from_the_environment_not_the_argument_vector(monkeypatch, tmp_path):
    module = load_script(
        REPO_ROOT / "skills" / "video-deep-understanding" / "scripts" / "download.py",
        "vdu_download_under_test",
    )
    out_dir = tmp_path / "out"
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = list(cmd)
        captured["env"] = dict(kwargs.get("env") or {})
        (out_dir / "video.mp4").write_bytes(b"video")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(module.shutil, "which", lambda name: "/usr/bin/yt-dlp")
    monkeypatch.setattr(module, "get_cached_download", lambda url: None)
    monkeypatch.setattr(module, "_get_proxy_url", lambda: FAKE_PROXY)
    monkeypatch.setattr(module, "CACHE_ROOT", tmp_path / "cache")
    monkeypatch.setattr(module, "CACHE_INDEX_PATH", tmp_path / "cache" / "index.json")
    monkeypatch.setattr(module.subprocess, "run", fake_run)

    module.download_url("https://example.com/watch", out_dir)

    assert "--proxy" not in captured["cmd"]
    assert FAKE_PROXY not in captured["cmd"]
    assert captured["env"].get("HTTP_PROXY") == FAKE_PROXY
    assert captured["env"].get("HTTPS_PROXY") == FAKE_PROXY


def test_youtube_api_key_flag_warns_about_exposure_and_rotation(monkeypatch, capsys):
    module = load_script(
        REPO_ROOT / "skills" / "youtube-search" / "scripts" / "youtube_search.py",
        "youtube_search_under_test",
    )
    monkeypatch.setattr(sys, "argv", ["youtube_search.py", "-q", "cats", "--api-key", FAKE_KEY])

    class FakeSearcher:
        def __init__(self, api_key=None):
            self.api_key = api_key

        def search(self, **kwargs):
            return {"success": True, "results": [], "query": kwargs.get("query")}

    monkeypatch.setattr(module, "YouTubeSearcher", FakeSearcher)

    assert module.main() == 0
    warning = capsys.readouterr().err.lower()
    assert "deprecated" in warning
    assert "rotate" in warning


def test_youtube_api_key_flag_is_still_accepted(monkeypatch, capsys):
    module = load_script(
        REPO_ROOT / "skills" / "youtube-search" / "scripts" / "youtube_search.py",
        "youtube_search_flag_under_test",
    )
    args = module.build_parser().parse_args(["-q", "cats", "--api-key", FAKE_KEY])

    assert args.api_key == FAKE_KEY


def test_amazon_proxy_url_flag_warns_about_exposure_and_rotation(capsys):
    module = load_script(
        REPO_ROOT / "skills" / "amazon-uk-scraper" / "scripts" / "scrape_amazon_uk.py",
        "amazon_scraper_under_test",
    )
    args = module.build_parser().parse_args(["--asins", "B000000001", "--proxy-url", FAKE_PROXY])

    proxy_url = module.resolve_proxy_url(args)
    warning = capsys.readouterr().err.lower()

    assert proxy_url == FAKE_PROXY
    assert "deprecated" in warning
    assert "rotate" in warning


def test_amazon_environment_proxy_does_not_warn(capsys):
    module = load_script(
        REPO_ROOT / "skills" / "amazon-uk-scraper" / "scripts" / "scrape_amazon_uk.py",
        "amazon_scraper_env_under_test",
    )
    args = module.build_parser().parse_args(["--asins", "B000000001"])

    module.resolve_proxy_url(args)

    assert capsys.readouterr().err == ""


def test_amazon_with_no_arguments_prints_help_instead_of_crashing(monkeypatch, capsys):
    module = load_script(
        REPO_ROOT / "skills" / "amazon-uk-scraper" / "scripts" / "scrape_amazon_uk.py",
        "amazon_scraper_noargs_under_test",
    )
    monkeypatch.setattr(sys, "argv", ["scrape_amazon_uk.py"])

    with pytest.raises(SystemExit) as exit_info:
        module.main()

    assert exit_info.value.code == 1
    assert "usage:" in capsys.readouterr().out
