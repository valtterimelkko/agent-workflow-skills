"""Finding #3: persisted Browserless cookies must be opt-in, private and atomic.

The protected crawler used to write `.browserless_session.json` into the caller's
current directory with process-default permissions. Sessions carry authenticated
cookies, so persistence now needs an explicit opt-in and a user-private location.
"""

import importlib.util
import os
import stat
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "skills" / "web-crawling" / "scripts"

FAKE_TOKEN = "sk-test-FAKE-browserless-token-0000"

COOKIES = [
    {
        "name": "session",
        "value": "fake-cookie-value",
        "domain": "example.com",
        "path": "/",
    }
]


def load_script(monkeypatch, argv=None, env=None):
    monkeypatch.setenv("BROWSERLESSIO_API_KEY", FAKE_TOKEN)
    for name in ("BROWSERLESS_SESSION_SAVE", "BROWSERLESS_SESSION_FILE", "XDG_STATE_HOME"):
        monkeypatch.delenv(name, raising=False)
    for name, value in (env or {}).items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(sys, "argv", argv or ["crawl_browserless_protected.py"])
    spec = importlib.util.spec_from_file_location(
        "crawl_browserless_protected_under_test", SCRIPTS / "crawl_browserless_protected.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_default_session_path_is_a_user_state_file_not_the_cwd(monkeypatch, tmp_path):
    state_home = tmp_path / "state"
    module = load_script(monkeypatch, env={"XDG_STATE_HOME": str(state_home)})

    session_path = Path(module.SESSION_FILE)

    assert session_path == state_home / "browserless-crawler" / "session.json"
    assert session_path.name != ".browserless_session.json"


def test_session_is_not_persisted_without_an_explicit_opt_in(monkeypatch, tmp_path):
    session_file = tmp_path / "state" / "session.json"
    module = load_script(monkeypatch)
    monkeypatch.setattr(module, "SESSION_FILE", str(session_file))

    written = module.save_session(COOKIES)

    assert written is False
    assert not session_file.exists()


def test_opted_in_session_is_written_with_private_permissions(monkeypatch, tmp_path):
    session_file = tmp_path / "state" / "session.json"
    module = load_script(monkeypatch, env={"BROWSERLESS_SESSION_SAVE": "1"})
    monkeypatch.setattr(module, "SESSION_FILE", str(session_file))

    written = module.save_session(COOKIES)

    assert written is True
    assert session_file.exists()
    assert stat.S_IMODE(os.stat(session_file).st_mode) == 0o600
    assert "fake-cookie-value" in session_file.read_text(encoding="utf-8")


def test_session_write_replaces_a_symlink_instead_of_following_it(monkeypatch, tmp_path):
    target = tmp_path / "unrelated-target.txt"
    target.write_text("leave me alone", encoding="utf-8")
    session_file = tmp_path / "session.json"
    session_file.symlink_to(target)

    module = load_script(monkeypatch, env={"BROWSERLESS_SESSION_SAVE": "1"})
    monkeypatch.setattr(module, "SESSION_FILE", str(session_file))

    written = module.save_session(COOKIES)

    assert written is True
    assert target.read_text(encoding="utf-8") == "leave me alone"
    assert session_file.is_file() and not session_file.is_symlink()
    assert "fake-cookie-value" in session_file.read_text(encoding="utf-8")


def test_explicit_session_path_enables_persistence(monkeypatch, tmp_path):
    session_file = tmp_path / "chosen-session.json"
    module = load_script(
        monkeypatch,
        argv=["crawl_browserless_protected.py", "https://example.com", "1", "out.md", str(session_file)],
    )

    written = module.save_session(COOKIES)

    assert written is True
    assert session_file.exists()


def test_stored_session_is_only_loaded_when_persistence_is_enabled(monkeypatch, tmp_path):
    session_file = tmp_path / "session.json"
    session_file.write_text('{"cookies": []}', encoding="utf-8")
    module = load_script(monkeypatch)
    monkeypatch.setattr(module, "SESSION_FILE", str(session_file))

    assert module.load_session() == {}


def test_stored_session_is_loaded_when_persistence_is_enabled(monkeypatch, tmp_path):
    session_file = tmp_path / "session.json"
    session_file.write_text('{"cookies": []}', encoding="utf-8")
    module = load_script(monkeypatch, env={"BROWSERLESS_SESSION_SAVE": "yes"})
    monkeypatch.setattr(module, "SESSION_FILE", str(session_file))

    assert module.load_session() == {"cookies": []}
