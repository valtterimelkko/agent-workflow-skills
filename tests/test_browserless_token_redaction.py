"""Finding #2: the Browserless API token must never reach request URLs, logs or output files.

The token is read from BROWSERLESSIO_API_KEY at import time, so every test loads a
fresh copy of the script with a fake key in the environment. The fake value is
obviously synthetic (sk-test-FAKE...) and is never a real credential.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "skills" / "web-crawling" / "scripts"

FAKE_TOKEN = "sk-test-FAKE-browserless-token-0000"
REDACTED = "<redacted>"


def load_script(filename, monkeypatch):
    monkeypatch.setenv("BROWSERLESSIO_API_KEY", FAKE_TOKEN)
    monkeypatch.setattr(sys, "argv", [filename])
    spec = importlib.util.spec_from_file_location(filename[:-3] + "_under_test", SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def fake_response(payload):
    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return payload

    return FakeResponse()


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
def test_token_is_sent_as_an_authorization_header_not_in_the_request_url(filename, monkeypatch):
    module = load_script(filename, monkeypatch)
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["headers"] = kwargs.get("headers") or {}
        if filename == "crawl_browserless.py":
            return fake_response(
                {"data": {"title": "t", "text": "body", "links": [], "status": "success"}}
            )
        return fake_response({"data": {"title": "t", "text": "body", "links": [], "cookies": []}})

    monkeypatch.setattr(module.requests, "post", fake_post)

    url = "https://example.com/page"
    if filename == "crawl_browserless.py":
        module.crawl_page(url)
    else:
        module.crawl_page_function_api(url)

    assert FAKE_TOKEN not in captured["url"]
    assert "token=" not in captured["url"]
    assert captured["headers"].get("Authorization") == f"Bearer {FAKE_TOKEN}"


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
def test_exception_text_is_redacted_and_never_stored_as_page_content(filename, monkeypatch):
    module = load_script(filename, monkeypatch)

    def failing_post(url, **kwargs):
        raise module.requests.exceptions.HTTPError(
            f"500 Server Error: for url: {module.BROWSERLESS_URL}?token={FAKE_TOKEN}"
        )

    monkeypatch.setattr(module.requests, "post", failing_post)

    if filename == "crawl_browserless.py":
        page = module.crawl_page("https://example.com/page")
    else:
        page = module.crawl_page_function_api("https://example.com/page")

    assert page["success"] is False
    assert page["text"] == ""
    assert FAKE_TOKEN not in page["error"]
    assert REDACTED in page["error"]


def test_browserql_error_message_is_redacted(monkeypatch):
    module = load_script("crawl_browserless_protected.py", monkeypatch)

    def fake_post(url, **kwargs):
        return fake_response({"errors": [{"message": f"invalid token {FAKE_TOKEN}"}]})

    monkeypatch.setattr(module.requests, "post", fake_post)

    page = module.crawl_page_browserql("https://example.com/page")

    assert page["success"] is False
    assert page["text"] == ""
    assert FAKE_TOKEN not in page["error"]
    assert REDACTED in page["error"]


def test_redact_secrets_removes_the_configured_token(monkeypatch):
    module = load_script("crawl_browserless.py", monkeypatch)

    message = f"request to https://x/function?token={FAKE_TOKEN} failed"

    assert module.redact_secrets(message) == "request to https://x/function?token=<redacted> failed"


def test_redact_secrets_removes_any_token_query_value(monkeypatch):
    module = load_script("crawl_browserless.py", monkeypatch)

    redacted = module.redact_secrets("GET https://x/function?token=some-other-rotated-key failed")

    assert "some-other-rotated-key" not in redacted
    assert "token=<redacted>" in redacted


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
def test_written_markdown_never_persists_the_token(filename, monkeypatch, tmp_path):
    module = load_script(filename, monkeypatch)
    output = tmp_path / "crawled-content.md"
    crawled = {
        "https://example.com/broken": {
            "url": "https://example.com/broken",
            "text": "",
            "error": f"500 Server Error for url: https://x/function?token={FAKE_TOKEN}",
            "links": set(),
            "success": False,
            "title": "",
        }
    }
    depth_map = {"https://example.com/broken": 0}

    if filename == "crawl_browserless.py":
        module.write_markdown(crawled, depth_map, output)
    else:
        module.write_markdown(crawled, depth_map, output, session_file="session.json")

    written = output.read_text(encoding="utf-8")
    assert FAKE_TOKEN not in written
    assert REDACTED in written
    assert "**Content:**" not in written


def test_written_markdown_keeps_successful_page_content(monkeypatch, tmp_path):
    module = load_script("crawl_browserless.py", monkeypatch)
    output = tmp_path / "crawled-content.md"
    crawled = {
        "https://example.com/page": {
            "url": "https://example.com/page",
            "text": "hello world",
            "links": set(),
            "success": True,
            "title": "Example",
        }
    }

    module.write_markdown(crawled, {"https://example.com/page": 0}, output)

    written = output.read_text(encoding="utf-8")
    assert "hello world" in written
    assert "```" in written
