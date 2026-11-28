"""Finding #1: untrusted crawl URLs must never become JavaScript source.

Both Browserless crawlers built the remote program with an f-string and put the
current URL inside a double-quoted JavaScript string (``page.goto("{url}"``).
``normalize_url`` keeps any quote that a crawled page's ``href`` supplies, so a
hostile page could break out of that string and run its own code inside the
Browserless browser context.

The fix validates the URL and encodes it with ``json.dumps`` as a JavaScript
string literal, and refuses unsafe links before they are queued for crawling.
"""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "skills" / "web-crawling" / "scripts"

# Obviously synthetic key; never a real credential.
FAKE_TOKEN = "sk-test-FAKE-browserless-token-0000"

FORBIDDEN_PAYLOADS = [
    # Break out of the double-quoted JavaScript string and run code.
    'https://example.com/"; process.exit(1); //',
    'https://example.com/" + process.version + "',
    # Escape sequences and control characters.
    "https://example.com/x\\",
    'https://example.com/x\\"',
    "https://example.com/x\nprocess.exit(1)",
    "https://example.com/x\rprocess.exit(1)",
    "https://example.com/x\tprocess.exit(1)",
    "https://example.com/x\x00",
    # Not a crawlable HTTP(S) location at all.
    "javascript:alert(1)",
    "file:///etc/passwd",
]


def load_script(filename, monkeypatch):
    """Load a crawler module with a fake token and no side effects."""
    monkeypatch.setenv("BROWSERLESSIO_API_KEY", FAKE_TOKEN)
    monkeypatch.setattr(sys, "argv", [filename])
    spec = importlib.util.spec_from_file_location(
        filename[:-3] + "_interpolation_under_test", SCRIPTS / filename
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeResponse:
    def raise_for_status(self):
        return None

    def json(self):
        # Empty link list on both code paths; no CAPTCHA, no error.
        return {"data": {"title": "t", "text": "body", "links": [], "cookies": [], "status": "success"}}


def install_fake_post(module, monkeypatch):
    """Replace requests.post and return the dict it records requests into."""
    captured = {}

    def fake_post(url, **kwargs):
        captured["url"] = url
        captured["body"] = kwargs.get("data")
        captured["json"] = kwargs.get("json")
        return FakeResponse()

    monkeypatch.setattr(module.requests, "post", fake_post)
    return captured


def call_crawl(module, filename, url):
    """Run the Browserless Function API path that builds JavaScript."""
    if filename == "crawl_browserless.py":
        return module.crawl_page(url)
    return module.crawl_page_function_api(url)


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
def test_url_is_embedded_as_a_json_string_literal(filename, monkeypatch):
    module = load_script(filename, monkeypatch)
    captured = install_fake_post(module, monkeypatch)

    url = "https://example.com/page?query=1#fragment"
    result = call_crawl(module, filename, url)

    assert result["success"] is True
    body = captured["body"]
    assert body is not None, "the Function API request should still be sent for a valid URL"
    # The target is a complete JSON/JavaScript string literal, not raw source text:
    # the literal parses back to exactly the URL that was requested.
    literal = body.split("page.goto(", 1)[1].split(",", 1)[0].strip()
    assert literal.startswith('"') and literal.endswith('"')
    assert json.loads(literal) == url


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
def test_non_ascii_url_is_escaped_in_the_generated_source(filename, monkeypatch):
    module = load_script(filename, monkeypatch)
    captured = install_fake_post(module, monkeypatch)

    url = "https://example.com/über"
    result = call_crawl(module, filename, url)

    assert result["success"] is True
    body = captured["body"]
    literal = body.split("page.goto(", 1)[1].split(",", 1)[0].strip()
    assert "\\u00fc" in literal
    assert json.loads(literal) == url


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
@pytest.mark.parametrize("payload", FORBIDDEN_PAYLOADS)
def test_malicious_href_never_reaches_the_remote_runner(filename, payload, monkeypatch):
    module = load_script(filename, monkeypatch)
    captured = install_fake_post(module, monkeypatch)

    result = call_crawl(module, filename, payload)

    assert result["success"] is False
    assert "Invalid crawl URL" in result["error"]
    # Nothing was generated and nothing was sent for remote execution.
    assert captured == {}


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
@pytest.mark.parametrize("payload", FORBIDDEN_PAYLOADS)
def test_unsafe_link_is_not_queued_for_crawling(filename, payload, monkeypatch):
    module = load_script(filename, monkeypatch)
    assert module.is_safe_crawl_url(payload) is False


@pytest.mark.parametrize("filename", ["crawl_browserless.py", "crawl_browserless_protected.py"])
def test_ordinary_urls_remain_crawlable(filename, monkeypatch):
    module = load_script(filename, monkeypatch)
    for url in (
        "https://example.com/page",
        "https://example.com/a-b_c/d?x=1",
        "https://example.com/it's-fine",
        "https://example.com/%C3%A4",
    ):
        assert module.is_safe_crawl_url(url) is True
