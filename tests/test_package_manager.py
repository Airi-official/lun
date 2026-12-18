import asyncio
import importlib
import json
import shutil
import sys
from pathlib import Path

import pytest

from lun import package_manager
from lun.core import Interpreter, LunRuntimeError
from lun.transpiler import to_python


def _write_plugin_distribution(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    (target / "demo_plugin.py").write_text(
        "def build_module(interp):\n    return {'answer': 42}\n",
        encoding="utf-8",
    )
    dist_info = target / "demo_plugin-1.2.3.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text(
        "Metadata-Version: 2.1\nName: demo-plugin\nVersion: 1.2.3\n",
        encoding="utf-8",
    )
    (dist_info / "entry_points.txt").write_text(
        "[lun.plugins]\ndemo_plugin = demo_plugin:build_module\n",
        encoding="utf-8",
    )


def _forget_plugin_import(target: Path) -> None:
    sys.path[:] = [item for item in sys.path if item != str(target)]
    sys.modules.pop("demo_plugin", None)
    importlib.invalidate_caches()


def test_missing_plugin_installs_once_and_restores_from_hashed_lock(tmp_path, monkeypatch):
    calls = []

    def fake_pip_sync(arguments):
        calls.append(arguments)
        target = Path(arguments[arguments.index("--target") + 1])
        _write_plugin_distribution(target)
        if "--report" in arguments:
            report_path = Path(arguments[arguments.index("--report") + 1])
            report_path.write_text(
                json.dumps({
                    "install": [{
                        "metadata": {"name": "demo-plugin", "version": "1.2.3"},
                        "download_info": {
                            "archive_info": {"hashes": {"sha256": "a" * 64}}
                        },
                    }]
                }),
                encoding="utf-8",
            )
        else:
            requirements = Path(arguments[arguments.index("-r") + 1])
            assert "--require-hashes" in arguments
            assert "demo-plugin==1.2.3 --hash=sha256:" + "a" * 64 in requirements.read_text()

    async def fake_pip(arguments):
        fake_pip_sync(arguments)

    monkeypatch.setattr(package_manager, "_run_pip", fake_pip)
    interp = Interpreter(base_dir=tmp_path)

    async def load_concurrently():
        return await asyncio.gather(
            interp.use_module("demo_plugin"),
            interp.use_module("demo_plugin"),
        )

    modules = asyncio.run(load_concurrently())
    assert [module["answer"] for module in modules] == [42, 42]
    asyncio.run(interp.run("use demo_plugin\nlet value = demo_plugin.answer"))
    assert interp.globals.get("value") == 42
    lock_path = tmp_path / "lun.lock"
    lock = json.loads(lock_path.read_text(encoding="utf-8"))
    record = lock["plugins"]["demo_plugin"]
    assert record["version"] == "1.2.3"
    assert record["packages"][0]["sha256"] == "a" * 64

    site_packages = (tmp_path / record["site_packages"]).resolve()
    _forget_plugin_import(site_packages)
    shutil.rmtree(site_packages)
    try:
        restored = Interpreter(base_dir=tmp_path)
        asyncio.run(restored.run("use demo_plugin\nlet value = demo_plugin.answer"))

        assert restored.globals.get("value") == 42
        assert len(calls) == 2
        assert calls[0][0] == "install"
        assert calls[1][0] == "install"
        assert package_manager.list_project_plugins(tmp_path) == [{
            "name": "demo_plugin",
            "kind": "project_lock",
            "source": "demo-plugin",
            "version": "1.2.3",
            "installed": True,
        }]
        generated = {}
        exec(
            to_python(
                "use demo_plugin\nlet generated_value = demo_plugin.answer",
                standalone=False,
            ),
            generated,
        )
        generated["_interp"].base_dir = tmp_path
        asyncio.run(generated["main"]())
    finally:
        _forget_plugin_import(site_packages)


def test_auto_install_can_be_disabled(tmp_path, monkeypatch):
    monkeypatch.setenv("LUN_NO_AUTO_INSTALL", "1")
    interp = Interpreter(base_dir=tmp_path)

    with pytest.raises(LunRuntimeError, match="automatic installation is disabled"):
        asyncio.run(interp.run("use missing_plugin"))


def test_auto_install_refuses_symlinked_package_cache(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    try:
        (tmp_path / ".lun").symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlinks are unavailable")

    async def fail_if_called(_arguments):
        raise AssertionError("pip must not run through a symlinked cache")

    monkeypatch.setattr(package_manager, "_run_pip", fail_if_called)
    interp = Interpreter(base_dir=tmp_path)
    with pytest.raises(LunRuntimeError, match="symlinked .lun plugin directories"):
        asyncio.run(interp.run("use missing_plugin"))


def test_lockfile_cannot_reference_package_paths_outside_project(tmp_path):
    (tmp_path / "lun.lock").write_text(
        json.dumps({
            "lockfile_version": 1,
            "plugins": {
                "example_plugin": {
                    "distribution": "example-plugin",
                    "version": "1.2.3",
                    "site_packages": ".lun/packages/../../outside",
                    "packages": [],
                }
            },
        }),
        encoding="utf-8",
    )

    with pytest.raises(LunRuntimeError, match="outside .lun/packages"):
        package_manager.list_project_plugins(tmp_path)
