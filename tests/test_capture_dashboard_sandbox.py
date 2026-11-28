"""Finding #6: capture-dashboard disabled Chromium's sandbox by default.

``capture.js`` launched Chromium with ``--no-sandbox`` and
``--disable-setuid-sandbox`` while visiting arbitrary authenticated dashboard
pages, so a hostile page's renderer exploit had a much easier path to the
adopter's account. The sandbox now stays on, running as root is refused, and
the escape hatch is an explicit, loudly warned ``CAPTURE_ALLOW_NO_SANDBOX=1``.

The tests stub ``puppeteer`` on ``NODE_PATH`` so no browser is ever started:
the stub records the launch options and then throws.
"""

import json
import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CAPTURE_JS = REPO_ROOT / "skills" / "capture-dashboard" / "scripts" / "capture.js"

SANDBOX_FLAGS = ("--no-sandbox", "--disable-setuid-sandbox")
OPT_IN = "CAPTURE_ALLOW_NO_SANDBOX"

STUB = """
const fs = require('fs');

async function launch(options) {
  if (process.env.CAPTURE_TEST_RECORD) {
    fs.writeFileSync(process.env.CAPTURE_TEST_RECORD, JSON.stringify(options));
  }
  throw new Error('stub puppeteer: launch recorded, no browser started');
}

module.exports = { launch, default: { launch } };
"""


def stub_node_env(tmp_path, base=None):
    """A node environment whose ``require('puppeteer')`` resolves to the stub."""
    pkg_dir = tmp_path / "stubs" / "node_modules" / "puppeteer"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    (pkg_dir / "package.json").write_text(
        json.dumps({"name": "puppeteer", "version": "0.0.0", "main": "index.js"}),
        encoding="utf-8",
    )
    (pkg_dir / "index.js").write_text(STUB, encoding="utf-8")

    env = {k: v for k, v in os.environ.items() if not k.startswith("CAPTURE_")}
    env.update(base or {})
    env["NODE_PATH"] = str(tmp_path / "stubs" / "node_modules")
    env["CAPTURE_TEST_RECORD"] = str(tmp_path / "launch-options.json")
    return env


def run_probe(tmp_path, probe_source, env_extra=None):
    """Run a tiny node probe against the real capture.js with the stub loaded."""
    probe = tmp_path / "probe.js"
    probe.write_text(probe_source, encoding="utf-8")
    return subprocess.run(
        ["node", str(probe)],
        cwd=tmp_path,
        env=stub_node_env(tmp_path, env_extra),
        capture_output=True,
        text=True,
        timeout=120,
    )


def launch_plan(tmp_path, env_values, uid):
    """Call the script's own launch-plan helper for a given environment and uid."""
    result = run_probe(
        tmp_path,
        f"""
const capture = require({json.dumps(str(CAPTURE_JS))});
const plan = capture.browserLaunchPlan({{
  env: {json.dumps(env_values)},
  uid: {uid},
}});
console.log(JSON.stringify(plan));
""",
    )
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_chromium_sandbox_stays_on_by_default(tmp_path):
    plan = launch_plan(tmp_path, {}, 1000)

    assert "refusal" not in plan
    assert plan["allowNoSandbox"] is False
    assert not any(flag in plan["args"] for flag in SANDBOX_FLAGS)
    assert "--disable-dev-shm-usage" in plan["args"]
    assert not plan.get("warning")


def test_running_as_root_is_refused_rather_than_silently_unsandboxed(tmp_path):
    plan = launch_plan(tmp_path, {}, 0)

    refusal = plan["refusal"]
    assert "root" in refusal
    assert "non-root" in refusal
    assert f"{OPT_IN}=1" in refusal


def test_no_sandbox_is_an_explicit_loud_opt_in(tmp_path):
    plan = launch_plan(tmp_path, {OPT_IN: "1"}, 0)

    assert "refusal" not in plan
    assert plan["allowNoSandbox"] is True
    for flag in SANDBOX_FLAGS:
        assert flag in plan["args"]
    assert "WARNING" in plan["warning"]
    assert "sandbox" in plan["warning"].lower()
    assert OPT_IN in plan["warning"]


def test_only_the_exact_value_enables_the_escape_hatch(tmp_path):
    for value in ("true", "yes", "0", ""):
        non_root = launch_plan(tmp_path, {OPT_IN: value}, 1000)
        assert non_root["allowNoSandbox"] is False
        assert not any(flag in non_root["args"] for flag in SANDBOX_FLAGS)

        root = launch_plan(tmp_path, {OPT_IN: value}, 0)
        assert "refusal" in root


def test_script_refuses_to_start_a_browser_as_root_without_the_opt_in(tmp_path):
    result = subprocess.run(
        [
            "node",
            str(CAPTURE_JS),
            "--cookies",
            str(tmp_path / "cookies.json"),
            "--url",
            "https://dashboard.example.com",
            "--no-crawl",
            "--output",
            str(tmp_path / "out"),
        ],
        cwd=tmp_path,
        env=stub_node_env(tmp_path),
        capture_output=True,
        text=True,
        timeout=120,
    )

    recorded = tmp_path / "launch-options.json"
    if os.geteuid() == 0:
        # Root cannot keep Chromium's sandbox: refuse instead of launching.
        assert result.returncode != 0
        assert "non-root" in result.stderr
        assert f"{OPT_IN}=1" in result.stderr
        assert not recorded.exists()
    else:
        # An unprivileged run does launch, and launches sandboxed.
        assert recorded.is_file(), result.stderr
        args = json.loads(recorded.read_text(encoding="utf-8"))["args"]
        assert not any(flag in args for flag in SANDBOX_FLAGS)


def test_opt_in_launches_unsandboxed_only_with_a_loud_warning(tmp_path):
    result = subprocess.run(
        [
            "node",
            str(CAPTURE_JS),
            "--cookies",
            str(tmp_path / "cookies.json"),
            "--url",
            "https://dashboard.example.com",
            "--no-crawl",
            "--output",
            str(tmp_path / "out"),
        ],
        cwd=tmp_path,
        env=stub_node_env(tmp_path, {OPT_IN: "1"}),
        capture_output=True,
        text=True,
        timeout=120,
    )

    recorded = tmp_path / "launch-options.json"
    assert recorded.is_file(), result.stderr
    options = json.loads(recorded.read_text(encoding="utf-8"))
    for flag in SANDBOX_FLAGS:
        assert flag in options["args"]

    # The browser launch was attempted and then the stub threw; the loud
    # warning must have reached stderr before that.
    assert "WARNING" in result.stderr
    assert OPT_IN in result.stderr
