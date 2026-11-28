"""Finding #10: the documented per-skill .env file was never read.

``video-deep-understanding/README.md`` and ``scripts/setup.py`` told adopters
that ``~/.config/video-deep-understanding/.env`` is a supported credential
source, but the runtime loader only looked at the environment and
``~/.bashrc``. Someone could follow the setup exactly and still fail.

The shared loader now accepts an explicit ``config_file`` and the skill passes
its documented path, read before the ``~/.bashrc`` fallback.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SHARED_CREDENTIALS = REPO_ROOT / "shared" / "credentials.py"
VDU_SCRIPTS = REPO_ROOT / "skills" / "video-deep-understanding" / "scripts"

FAKE_KEY = "sk-test-FAKE-vdu-env-file"
FAKE_PROXY = "http://test-FAKE-user:test-FAKE-pass@proxy.example.invalid:8080"


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_shared_credentials():
    return load_module("shared_credentials_under_test", SHARED_CREDENTIALS)


def load_vdu_script(filename):
    spec = importlib.util.spec_from_file_location(filename[:-3] + "_config_under_test", VDU_SCRIPTS / filename)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def hermetic_env(monkeypatch, tmp_path):
    """No credential from the real environment or the real ~/.bashrc."""
    for key in ("OPENAI_API_KEY", "VIDEO_PROXY_URL", "REDDIT_PROXY_URL"):
        monkeypatch.delenv(key, raising=False)
    home = tmp_path / "hermetic-home"
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("HOME", str(home))


def write_config(home: Path, body: str) -> Path:
    config_dir = home / ".config" / "video-deep-understanding"
    config_dir.mkdir(parents=True, exist_ok=True)
    config_file = config_dir / ".env"
    config_file.write_text(body)
    return config_file


# ---------------------------------------------------------------------------
# shared loader
# ---------------------------------------------------------------------------


def test_config_file_value_is_read_when_the_environment_is_empty(tmp_path):
    credentials = load_shared_credentials()
    config_file = tmp_path / ".env"
    config_file.write_text(f"OPENAI_API_KEY={FAKE_KEY}\n")

    value = credentials.load_credential("OPENAI_API_KEY", required=False, config_file=config_file)

    assert value == FAKE_KEY


def test_environment_variable_still_wins(tmp_path, monkeypatch):
    credentials = load_shared_credentials()
    config_file = tmp_path / ".env"
    config_file.write_text(f"OPENAI_API_KEY={FAKE_KEY}\n")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-FAKE-from-environment")

    value = credentials.load_credential("OPENAI_API_KEY", required=False, config_file=config_file)

    assert value == "sk-test-FAKE-from-environment"


def test_config_file_accepts_export_quotes_and_inline_comments(tmp_path):
    credentials = load_shared_credentials()
    config_file = tmp_path / ".env"
    config_file.write_text(
        "# comment line\n"
        f'export OPENAI_API_KEY="{FAKE_KEY}"  # rotated monthly\n'
        "\n"
    )

    value = credentials.load_credential("OPENAI_API_KEY", required=False, config_file=config_file)

    assert value == FAKE_KEY


def test_bashrc_is_still_the_last_fallback(tmp_path, monkeypatch):
    credentials = load_shared_credentials()
    config_file = tmp_path / ".env"
    config_file.write_text("# no key here\n")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("export OPENAI_API_KEY='sk-test-FAKE-from-bashrc'\n")
    monkeypatch.setenv("HOME", str(home))

    value = credentials.load_credential("OPENAI_API_KEY", required=False, config_file=config_file)

    assert value == "sk-test-FAKE-from-bashrc"


def test_config_file_wins_over_bashrc(tmp_path, monkeypatch):
    credentials = load_shared_credentials()
    config_file = tmp_path / ".env"
    config_file.write_text(f"OPENAI_API_KEY={FAKE_KEY}\n")
    home = tmp_path / "home"
    home.mkdir()
    (home / ".bashrc").write_text("export OPENAI_API_KEY='sk-test-FAKE-from-bashrc'\n")
    monkeypatch.setenv("HOME", str(home))

    value = credentials.load_credential("OPENAI_API_KEY", required=False, config_file=config_file)

    assert value == FAKE_KEY


def test_missing_config_file_falls_through_without_raising(tmp_path):
    credentials = load_shared_credentials()

    value = credentials.load_credential(
        "OPENAI_API_KEY", required=False, config_file=tmp_path / "absent" / ".env"
    )

    assert value is None


def test_config_file_is_only_read_when_explicitly_requested(tmp_path, monkeypatch):
    credentials = load_shared_credentials()
    home = tmp_path / "home"
    write_config(home, f"OPENAI_API_KEY={FAKE_KEY}\n")
    monkeypatch.setenv("HOME", str(home))

    value = credentials.load_credential("OPENAI_API_KEY", required=False)

    assert value is None


# ---------------------------------------------------------------------------
# the skill actually uses its documented file
# ---------------------------------------------------------------------------


def test_whisper_reads_the_documented_config_file(tmp_path, monkeypatch):
    home = tmp_path / "home"
    write_config(home, f"OPENAI_API_KEY={FAKE_KEY}\n")
    monkeypatch.setenv("HOME", str(home))
    whisper = load_vdu_script("whisper.py")

    assert whisper.load_api_key() == FAKE_KEY


def test_download_reads_the_documented_config_file_for_the_proxy(tmp_path, monkeypatch):
    home = tmp_path / "home"
    write_config(home, f"VIDEO_PROXY_URL={FAKE_PROXY}\n")
    monkeypatch.setenv("HOME", str(home))
    download = load_vdu_script("download.py")

    assert download._get_proxy_url() == FAKE_PROXY


def test_config_file_path_matches_the_one_setup_scaffolds(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    setup = load_vdu_script("setup.py")
    whisper = load_vdu_script("whisper.py")

    assert whisper.video_config_file() == setup.CONFIG_FILE == write_config(
        home, "OPENAI_API_KEY=\n"
    )
