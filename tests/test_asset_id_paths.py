"""Finding #7: asset IDs from an asset plan must not escape the output root.

Asset IDs become directory names and filename prefixes. A plan with `..`, path
separators or an absolute path could create or overwrite files outside the
requested output directory, so every ID is validated and every output path is
resolved and checked against the resolved output root before anything is created.
"""

import importlib.util
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = REPO_ROOT / "skills" / "web-create-assets" / "scripts"


def load_script(path, name):
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.pop(0)
    return module


def test_validator_accepts_documented_asset_ids():
    asset_paths = load_script(SCRIPTS / "asset_paths.py", "asset_paths_ok_under_test")

    for asset_id in ("dashboard_icon", "homepage_hero", "app_mockup", "icon.v2", "icon-v2"):
        assert asset_paths.validate_asset_id(asset_id) == asset_id


@pytest.mark.parametrize(
    "asset_id",
    [
        "..",
        ".",
        "",
        "../escape",
        "../../etc/passwd",
        "/etc/passwd",
        "nested/asset",
        "nested\\asset",
        "asset..name",
        "name with space",
    ],
)
def test_validator_rejects_unsafe_asset_ids(asset_id):
    asset_paths = load_script(SCRIPTS / "asset_paths.py", "asset_paths_bad_under_test")

    with pytest.raises(ValueError):
        asset_paths.validate_asset_id(asset_id)


def test_output_path_cannot_escape_the_resolved_root(tmp_path):
    asset_paths = load_script(SCRIPTS / "asset_paths.py", "asset_paths_root_under_test")
    root = tmp_path / "generated_assets"
    root.mkdir()

    safe_path = asset_paths.ensure_within_root(root, "icon", "icon_iter1_var1.png")
    assert safe_path.resolve().is_relative_to(root.resolve())

    with pytest.raises(ValueError):
        asset_paths.ensure_within_root(root, "..", "escaped.png")


def test_create_asset_plan_rejects_a_traversal_asset_name(tmp_path):
    module = load_script(SCRIPTS / "create_asset_plan.py", "asset_plan_under_test")
    requirements = {
        "assets": [
            {
                "type": "icon",
                "name": "../../escape",
                "concept": "evil",
            }
        ]
    }

    with pytest.raises(ValueError):
        module.create_asset_plan({}, requirements)


def test_create_asset_plan_still_builds_documented_assets():
    module = load_script(SCRIPTS / "create_asset_plan.py", "asset_plan_ok_under_test")
    requirements = {
        "assets": [
            {
                "type": "icon",
                "name": "dashboard_icon",
                "concept": "analytics dashboard",
                "size": 24,
                "transparent": True,
            }
        ]
    }

    plan = module.create_asset_plan({"style_summary": "minimal"}, requirements)

    assert plan["assets"][0]["id"] == "dashboard_icon"
    assert plan["total_assets"] == 1


def test_generate_assets_refuses_a_traversal_asset_id_before_creating_directories(
    tmp_path, monkeypatch
):
    module = load_script(SCRIPTS / "generate_assets.py", "generate_assets_bad_under_test")
    output_root = tmp_path / "generated_assets"

    def exploding_generate_image(**kwargs):
        raise AssertionError("API must not be called for an invalid asset id")

    monkeypatch.setattr(module, "generate_image", exploding_generate_image)

    with pytest.raises(ValueError):
        module.generate_asset_variations(
            asset_id="../../escape",
            asset_name="escape",
            prompt="p",
            width=1024,
            height=1024,
            model=module.NANO_BANANA_2_MODEL,
            transparent=False,
            output_folder=str(output_root),
            max_iterations=1,
            variations_per_iter=1,
        )

    assert not (tmp_path / "escape").exists()
    assert not output_root.exists()


def test_generate_assets_writes_only_inside_the_output_root(tmp_path, monkeypatch):
    module = load_script(SCRIPTS / "generate_assets.py", "generate_assets_ok_under_test")
    output_root = tmp_path / "generated_assets"

    def fake_generate_image(**kwargs):
        return [
            {
                "imageURL": "https://example.invalid/image.png",
                "imageUUID": "uuid-1",
                "cost": 0,
            }
        ]

    downloaded = []

    def fake_download_image(url, filepath):
        Path(filepath).parent.mkdir(parents=True, exist_ok=True)
        Path(filepath).write_bytes(b"image")
        downloaded.append(filepath)

    monkeypatch.setattr(module, "generate_image", fake_generate_image)
    monkeypatch.setattr(module, "download_image", fake_download_image)
    monkeypatch.setattr(module.time, "sleep", lambda seconds: None)

    result = module.generate_asset_variations(
        asset_id="dashboard_icon",
        asset_name="Dashboard Icon",
        prompt="p",
        width=1024,
        height=1024,
        model=module.NANO_BANANA_2_MODEL,
        transparent=False,
        output_folder=str(output_root),
        max_iterations=1,
        variations_per_iter=1,
    )

    for path in downloaded:
        assert Path(path).resolve().is_relative_to(output_root.resolve())
    assert (output_root / "dashboard_icon").is_dir()
    assert result["total_generated"] == 1
