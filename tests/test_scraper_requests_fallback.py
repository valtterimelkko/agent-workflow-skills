"""Finding #9: the requests fallback in the Reddit/Twitter scrapers was dead.

Both scrapers set ``self._session = None`` and only built a ``requests.Session``
inside ``_get_client()``, which the ``httpx``-present branch called. When
``httpx`` was absent the request path dereferenced ``self._session`` directly,
so every request failed with ``AttributeError`` and retried uselessly.

Each case runs in a fresh subprocess with ``httpx`` blocked on ``sys.meta_path``,
because a fresh interpreter is the only reliable way to test an import-time
fallback. No network is used: ``requests.Session`` is replaced by a fake.
"""

import json
import os
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]

FAKE_TWITTER_KEY = "sk-test-FAKE-twitterapi-key-0000"

REDDIT_CHILD = r"""
import asyncio
import json
import os
import sys

# Hermetic: no credentials from the environment.
for key in ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_PROXY_URL"):
    os.environ.pop(key, None)


class BlockHttpx:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "httpx" or fullname.startswith("httpx."):
            raise ImportError("httpx blocked for this fallback test")
        return None


sys.meta_path.insert(0, BlockHttpx())


async def _no_sleep(*args, **kwargs):
    return None


asyncio.sleep = _no_sleep

import requests


class FakeResponse:
    status_code = 200
    headers = {"x-ratelimit-remaining": "99"}
    text = ""

    def json(self):
        return {
            "data": {
                "children": [{"kind": "t3", "data": {"id": "abc"}}],
                "after": None,
                "before": None,
            }
        }


calls = []


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.proxies = {}

    def get(self, url, headers=None, timeout=None, params=None):
        calls.append({"url": url, "timeout": timeout})
        return FakeResponse()

    def close(self):
        pass


requests.Session = FakeSession

from scripts.reddit_scraper import HAS_HTTPX, RedditScraper

scraper = RedditScraper(use_oauth2=False, proxy="")
data = asyncio.run(
    scraper._make_request(scraper.BASE_URL + "/r/test/hot.json", max_retries=1)
)
print("RESULT", json.dumps({"has_httpx": HAS_HTTPX, "data": data, "calls": calls}))
"""

TWITTER_CHILD = r"""
import asyncio
import json
import os
import sys

os.environ.pop("TWITTERAPI_KEY", None)


class BlockHttpx:
    def find_spec(self, fullname, path=None, target=None):
        if fullname == "httpx" or fullname.startswith("httpx."):
            raise ImportError("httpx blocked for this fallback test")
        return None


sys.meta_path.insert(0, BlockHttpx())


async def _no_sleep(*args, **kwargs):
    return None


asyncio.sleep = _no_sleep

import requests


class FakeResponse:
    status_code = 200
    headers = {"x-ratelimit-remaining": "99"}
    text = ""

    def json(self):
        return {"tweets": [{"id": "1"}], "has_next_page": False}


calls = []


class FakeSession:
    def __init__(self):
        self.headers = {}
        self.proxies = {}

    def get(self, url, headers=None, timeout=None, params=None):
        calls.append({"url": url, "timeout": timeout, "params": params})
        return FakeResponse()

    def close(self):
        pass


requests.Session = FakeSession

from scripts.twitter_scraper import HAS_HTTPX, TwitterScraper

scraper = TwitterScraper(api_key=%(api_key)r)
data = asyncio.run(
    scraper._make_request("/twitter/tweet/advanced_search", params={"query": "x"}, max_retries=1)
)
print("RESULT", json.dumps({"has_httpx": HAS_HTTPX, "data": data, "calls": calls}))
""" % {"api_key": FAKE_TWITTER_KEY}


def run_child(script, skill_dir, tmp_path):
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    env = dict(os.environ)
    env["HOME"] = str(home)
    env["PYTHONPATH"] = str(skill_dir)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    completed = subprocess.run(
        [sys.executable, "-c", script],
        cwd=str(skill_dir),
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )
    assert completed.returncode == 0, completed.stderr
    for line in completed.stdout.splitlines():
        if line.startswith("RESULT "):
            return json.loads(line[len("RESULT "):])
    raise AssertionError(f"no RESULT line in output: {completed.stdout!r} {completed.stderr!r}")


def test_reddit_scraper_uses_a_requests_session_when_httpx_is_absent(tmp_path):
    result = run_child(REDDIT_CHILD, REPO_ROOT / "skills" / "scraping-reddit", tmp_path)

    assert result["has_httpx"] is False
    assert result["data"] is not None
    assert len(result["calls"]) == 1
    assert result["calls"][0]["timeout"] == 30


def test_twitter_scraper_uses_a_requests_session_when_httpx_is_absent(tmp_path):
    result = run_child(TWITTER_CHILD, REPO_ROOT / "skills" / "scraping-twitter", tmp_path)

    assert result["has_httpx"] is False
    assert result["data"] is not None
    assert len(result["calls"]) == 1
    assert result["calls"][0]["params"] == {"query": "x"}
