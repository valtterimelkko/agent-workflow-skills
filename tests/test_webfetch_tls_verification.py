"""Finding #8: the general web-fetch helper disabled TLS verification by default.

``requests.get(..., verify=False)`` accepted any certificate, so a
network-positioned attacker could rewrite the HTTPS content handed to the
agent. Verification is now on by default; the insecure mode exists only as an
explicit per-run flag that warns.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
WEBFETCH = REPO_ROOT / "skills" / "webfetch-skill" / "scripts" / "webfetch.py"

FAKE_HTML = "<html><body><h1>Test</h1><p>Body</p></body></html>"


def load_webfetch(monkeypatch):
    monkeypatch.setattr(sys, "argv", ["webfetch.py"])
    spec = importlib.util.spec_from_file_location("webfetch_tls_under_test", WEBFETCH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    status_code = 200
    text = FAKE_HTML
    url = "https://example.com/"

    def raise_for_status(self):
        return None


def capture_requests_get(module, monkeypatch):
    captured = {}

    def fake_get(url, **kwargs):
        captured["url"] = url
        captured.update(kwargs)
        return FakeResponse()

    monkeypatch.setattr(module.requests, "get", fake_get)
    return captured


def test_verification_is_on_by_default(monkeypatch):
    module = load_webfetch(monkeypatch)
    captured = capture_requests_get(module, monkeypatch)

    module.WebFetcher(use_cache=False)._fetch_html("https://example.com/")

    assert captured["verify"] is True


def test_insecure_mode_is_an_explicit_opt_in(monkeypatch):
    module = load_webfetch(monkeypatch)
    captured = capture_requests_get(module, monkeypatch)

    module.WebFetcher(use_cache=False, verify=False)._fetch_html("https://example.com/")

    assert captured["verify"] is False


def test_insecure_cli_flag_warns(monkeypatch, tmp_path, capsys):
    module = load_webfetch(monkeypatch)
    captured = capture_requests_get(module, monkeypatch)
    monkeypatch.setattr(module, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(module.trafilatura, "fetch_url", lambda url: FAKE_HTML)
    monkeypatch.setattr(module.trafilatura, "extract", lambda *a, **k: "content")
    monkeypatch.setattr(
        sys,
        "argv",
        ["webfetch.py", "--url", "https://example.com/", "--no-cache", "--insecure"],
    )

    module.main()

    assert captured["verify"] is False
    assert "insecure" in capsys.readouterr().err.lower()


def test_default_cli_run_verifies_certificates(monkeypatch, tmp_path):
    module = load_webfetch(monkeypatch)
    captured = capture_requests_get(module, monkeypatch)
    monkeypatch.setattr(module, "CACHE_DIR", tmp_path / "cache")
    monkeypatch.setattr(module.trafilatura, "fetch_url", lambda url: FAKE_HTML)
    monkeypatch.setattr(module.trafilatura, "extract", lambda *a, **k: "content")
    monkeypatch.setattr(sys, "argv", ["webfetch.py", "--url", "https://example.com/", "--no-cache"])

    module.main()

    assert captured["verify"] is True
