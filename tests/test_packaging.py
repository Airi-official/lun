import json
import shutil
import subprocess
from pathlib import Path

import pytest

import lun
from lun.cli import LUN_VERSION

ROOT = Path(__file__).parents[1]


def test_python_distribution_version_is_centralized():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert lun.__version__ == "2.3.5.0.2-alpha"
    assert LUN_VERSION == lun.__version__
    assert 'name = "lun-lang"' in pyproject
    assert 'dynamic = ["version"]' in pyproject
    assert 'path = "src/lun/__init__.py"' in pyproject


def test_npm_manifest_exposes_lun_and_valid_release_version():
    manifest = json.loads((ROOT / "packaging/npm/package.json").read_text(encoding="utf-8"))
    assert manifest["name"] == "lun-lang"
    assert manifest["version"] == "2.3.5-alpha.0.2"
    assert manifest["bin"]["lun"] == "bin/lun.js"
    assert "LICENSE" in manifest["files"]
    assert manifest.get("dependencies", {}) == {}


def test_npm_launcher_has_valid_javascript_syntax():
    node = shutil.which("node")
    if node is None:
        pytest.skip("Node.js is not installed")
    subprocess.run(
        [node, "--check", str(ROOT / "packaging/npm/bin/lun.js")],
        check=True,
        capture_output=True,
        text=True,
    )


def test_termux_builder_creates_installable_deb(tmp_path):
    bash = shutil.which("bash")
    dpkg_deb = shutil.which("dpkg-deb")
    if bash is None or dpkg_deb is None:
        pytest.skip("bash and dpkg-deb are required for this packaging test")

    output_dir = tmp_path / "debs"
    subprocess.run(
        [bash, str(ROOT / "packaging/termux/build.sh"), str(output_dir)],
        check=True,
        capture_output=True,
        text=True,
    )
    package = output_dir / "lun-lang_2.3.5.0.2-alpha_all.deb"
    assert package.is_file()
    control = subprocess.run(
        [dpkg_deb, "--field", str(package)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "Package: lun-lang" in control
    assert "Version: 2.3.5.0.2-alpha" in control
    assert "Architecture: all" in control
    contents = subprocess.run(
        [dpkg_deb, "--contents", str(package)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    assert "/bin/lun" in contents
    assert "__pycache__" not in contents and ".pyc" not in contents
