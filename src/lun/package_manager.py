from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import json
import os
import re
import sys
import tempfile
import threading
import time
import weakref
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path
from typing import Any

from .core import LunRuntimeError
from .plugin import PLUGIN_GROUP, load_plugins_into

LOCKFILE_NAME = "lun.lock"
LOCKFILE_VERSION = 1
_MODULE_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_DIST_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
_VERSION_RE = re.compile(r"^[A-Za-z0-9.!+_-]+$")
_SHA256_RE = re.compile(r"^[a-fA-F0-9]{64}$")
_PROJECT_LOCKS_GUARD = threading.Lock()
_PROJECT_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, asyncio.Lock]
] = weakref.WeakKeyDictionary()


def _runtime_error(message: str) -> LunRuntimeError:
    return LunRuntimeError(message, "ImportError")


def _normalized_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _project_root(project_dir: Path) -> Path:
    return project_dir.resolve()


def _project_lock(project_dir: Path) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = str(_project_root(project_dir))
    with _PROJECT_LOCKS_GUARD:
        locks = _PROJECT_LOCKS.setdefault(loop, {})
        return locks.setdefault(key, asyncio.Lock())


def _lock_manager_file(path: Path) -> Any:
    if path.is_symlink():
        raise _runtime_error("Refusing to use a symlinked plugin-manager lock.")
    handle = path.open("a+b")
    try:
        if os.name == "nt":
            import msvcrt

            if path.stat().st_size == 0:
                handle.write(b"\0")
                handle.flush()
            deadline = time.monotonic() + 600
            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    return handle
                except OSError as exc:
                    if time.monotonic() >= deadline:
                        raise _runtime_error(
                            "Timed out waiting for the plugin-manager lock."
                        ) from exc
                    time.sleep(0.1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
            return handle
    except Exception:
        handle.close()
        raise


def _unlock_manager_file(handle: Any) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


@asynccontextmanager
async def _cross_process_lock(project_dir: Path) -> AsyncIterator[None]:
    lock_path = _packages_root(project_dir, create=True) / ".manager.lock"
    handle = await asyncio.to_thread(_lock_manager_file, lock_path)
    try:
        yield
    finally:
        await asyncio.to_thread(_unlock_manager_file, handle)


def _packages_root(project_dir: Path, *, create: bool = False) -> Path:
    root = _project_root(project_dir)
    state_dir = root / ".lun"
    packages_dir = state_dir / "packages"
    if state_dir.is_symlink() or packages_dir.is_symlink():
        raise _runtime_error("Refusing to use symlinked .lun plugin directories.")
    if create:
        packages_dir.mkdir(parents=True, exist_ok=True)
    resolved = packages_dir.resolve()
    if not resolved.is_relative_to(root):
        raise _runtime_error("Plugin package directory resolves outside the project.")
    return resolved


def _empty_lock() -> dict[str, Any]:
    return {"lockfile_version": LOCKFILE_VERSION, "plugins": {}}


def read_lockfile(project_dir: Path) -> dict[str, Any]:
    path = _project_root(project_dir) / LOCKFILE_NAME
    if not path.exists():
        return _empty_lock()
    try:
        lock = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _runtime_error(f"Cannot read {path}: {exc}") from exc
    if (
        not isinstance(lock, dict)
        or lock.get("lockfile_version") != LOCKFILE_VERSION
        or not isinstance(lock.get("plugins"), dict)
    ):
        raise _runtime_error(f"Unsupported or invalid plugin lockfile: {path}")
    return lock


def _write_lockfile(project_dir: Path, lock: dict[str, Any]) -> None:
    path = _project_root(project_dir) / LOCKFILE_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(lock, ensure_ascii=False, indent=2) + "\n"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp.write(payload)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp_path = Path(tmp.name)
        os.replace(tmp_path, path)
    except OSError as exc:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise _runtime_error(f"Cannot update {path}: {exc}") from exc


def _record_site_path(project_dir: Path, record: dict[str, Any]) -> Path:
    relative = record.get("site_packages")
    if not isinstance(relative, str):
        raise _runtime_error("Plugin lock entry is missing its package directory.")
    relative_path = Path(relative)
    root = _project_root(project_dir)
    packages_root = _packages_root(root)
    candidate = root / relative_path
    resolved = candidate.resolve()
    if (
        relative_path.is_absolute()
        or ".." in relative_path.parts
        or relative_path.parts[:2] != (".lun", "packages")
        or candidate.is_symlink()
        or not resolved.is_relative_to(packages_root)
    ):
        raise _runtime_error("Plugin lock entry points outside .lun/packages.")
    return resolved


def _validated_artifacts(record: dict[str, Any]) -> list[dict[str, str]]:
    artifacts = record.get("packages")
    if not isinstance(artifacts, list) or not artifacts:
        raise _runtime_error("Plugin lock entry has no resolved packages.")
    result: list[dict[str, str]] = []
    seen: set[str] = set()
    for item in artifacts:
        if not isinstance(item, dict):
            raise _runtime_error("Plugin lock contains an invalid package record.")
        name, version, digest = item.get("name"), item.get("version"), item.get("sha256")
        if (
            not isinstance(name, str)
            or not _DIST_NAME_RE.fullmatch(name)
            or not isinstance(version, str)
            or not _VERSION_RE.fullmatch(version)
            or not isinstance(digest, str)
            or not _SHA256_RE.fullmatch(digest)
        ):
            raise _runtime_error("Plugin lock contains an invalid name, version, or SHA-256.")
        normalized = _normalized_name(name)
        if normalized in seen:
            raise _runtime_error(f"Plugin lock has duplicate package {name!r}.")
        seen.add(normalized)
        result.append({"name": name, "version": version, "sha256": digest.lower()})
    return result


@contextmanager
def _temporary_import_path(path: Path) -> Iterator[None]:
    path_string = str(path)
    sys.path.insert(0, path_string)
    try:
        yield
    finally:
        try:
            sys.path.remove(path_string)
        except ValueError:
            pass


def _plugin_entry_point(site_packages: Path, plugin_name: str) -> tuple[str, str]:
    try:
        distributions = importlib.metadata.distributions(path=[str(site_packages)])
        for dist in distributions:
            for entry_point in dist.entry_points:
                if entry_point.group != PLUGIN_GROUP or entry_point.name != plugin_name:
                    continue
                with _temporary_import_path(site_packages):
                    try:
                        target = entry_point.load()
                    except Exception as exc:
                        raise _runtime_error(
                            f"Plugin entry point {plugin_name!r} failed to import: "
                            f"{type(exc).__name__}: {exc}"
                        ) from exc
                if not callable(target):
                    raise _runtime_error(
                        f"Plugin entry point {plugin_name!r} must target a callable."
                    )
                dist_name = dist.metadata.get("Name")
                if not dist_name:
                    raise _runtime_error(
                        f"Plugin entry point {plugin_name!r} has no distribution name."
                    )
                return dist_name, dist.version
    except (ImportError, OSError, ValueError) as exc:
        raise _runtime_error(
            f"Cannot load plugin entry point {plugin_name!r}: {type(exc).__name__}: {exc}"
        ) from exc
    raise _runtime_error(
        f"Package for plugin {plugin_name!r} does not expose a "
        f"{PLUGIN_GROUP!r} entry point named {plugin_name!r}."
    )


async def _run_pip(arguments: list[str]) -> None:
    try:
        process = await asyncio.create_subprocess_exec(
            sys.executable,
            "-m",
            "pip",
            *arguments,
        )
    except OSError as exc:
        raise _runtime_error(f"Could not start pip: {exc}") from exc
    return_code = await process.wait()
    if return_code:
        raise _runtime_error(f"pip exited with status {return_code}.")


def _report_artifacts(report_path: Path, requested_name: str) -> tuple[str, list[dict[str, str]]]:
    try:
        report = json.loads(report_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise _runtime_error(f"Could not read pip's installation report: {exc}") from exc
    items = report.get("install") if isinstance(report, dict) else None
    if not isinstance(items, list):
        raise _runtime_error("pip returned an invalid installation report.")

    artifacts: list[dict[str, str]] = []
    seen: set[str] = set()
    direct_version: str | None = None
    for item in items:
        if not isinstance(item, dict):
            raise _runtime_error("pip's report contains an invalid package entry.")
        metadata = item.get("metadata", {})
        if not isinstance(metadata, dict):
            raise _runtime_error("pip's report contains invalid package metadata.")
        name, version = metadata.get("name"), metadata.get("version")
        download = item.get("download_info", {})
        if not isinstance(download, dict):
            raise _runtime_error("pip's report contains invalid download metadata.")
        archive = download.get("archive_info", {})
        hashes = archive.get("hashes", {}) if isinstance(archive, dict) else {}
        digest = hashes.get("sha256") if isinstance(hashes, dict) else None
        if not isinstance(name, str) or not isinstance(version, str) or not isinstance(digest, str):
            raise _runtime_error("pip's report lacks a package version or SHA-256 artifact hash.")
        if not _DIST_NAME_RE.fullmatch(name) or not _VERSION_RE.fullmatch(version):
            raise _runtime_error("pip's report contains an invalid package name or version.")
        if not _SHA256_RE.fullmatch(digest):
            raise _runtime_error(f"pip returned an invalid SHA-256 for {name!r}.")
        normalized = _normalized_name(name)
        if normalized in seen:
            raise _runtime_error(f"pip's report contains duplicate package {name!r}.")
        seen.add(normalized)
        artifacts.append({"name": name, "version": version, "sha256": digest.lower()})
        if normalized == _normalized_name(requested_name):
            direct_version = version
    if direct_version is None:
        raise _runtime_error(
            f"pip did not resolve requested distribution {requested_name!r}."
        )
    artifacts.sort(key=lambda item: _normalized_name(item["name"]))
    return direct_version, artifacts


def _target_relpath(plugin_name: str, artifacts: list[dict[str, str]]) -> str:
    digest = hashlib.sha256(
        json.dumps(artifacts, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:16]
    return f".lun/packages/{plugin_name}-{digest}"


async def _install_latest(project_dir: Path, plugin_name: str) -> dict[str, Any]:
    project_dir = _project_root(project_dir)
    package_root = _packages_root(project_dir, create=True)
    with tempfile.TemporaryDirectory(prefix=".install-", dir=package_root) as temp_dir:
        stage = Path(temp_dir) / "site-packages"
        stage.mkdir()
        report_path = Path(temp_dir) / "pip-report.json"
        await _run_pip([
            "install",
            "--disable-pip-version-check",
            "--ignore-installed",
            "--target",
            str(stage),
            "--report",
            str(report_path),
            plugin_name.replace("_", "-"),
        ])
        version, artifacts = _report_artifacts(report_path, plugin_name.replace("_", "-"))
        distribution, entry_version = _plugin_entry_point(stage, plugin_name)
        if (
            _normalized_name(distribution) != _normalized_name(plugin_name.replace("_", "-"))
            or entry_version != version
        ):
            raise _runtime_error(
                f"Plugin {plugin_name!r} entry point does not belong to the requested "
                "distribution/version."
            )
        relative = _target_relpath(plugin_name, artifacts)
        destination = project_dir / relative
        if destination.exists():
            return {
                "distribution": distribution,
                "version": version,
                "site_packages": relative,
                "packages": artifacts,
            }
        try:
            os.replace(stage, destination)
        except FileExistsError:
            if not destination.is_dir():
                raise
    return {
        "distribution": distribution,
        "version": version,
        "site_packages": relative,
        "packages": artifacts,
    }


async def _install_locked(project_dir: Path, plugin_name: str, record: dict[str, Any]) -> Path:
    artifacts = _validated_artifacts(record)
    target = _record_site_path(project_dir, record)
    package_root = _packages_root(project_dir, create=True)
    with tempfile.TemporaryDirectory(prefix=".restore-", dir=package_root) as temp_dir:
        stage = Path(temp_dir) / "site-packages"
        stage.mkdir()
        requirements = Path(temp_dir) / "requirements.txt"
        requirements.write_text(
            "".join(
                f"{item['name']}=={item['version']} "
                f"--hash=sha256:{item['sha256']}\n"
                for item in artifacts
            ),
            encoding="utf-8",
        )
        await _run_pip([
            "install",
            "--disable-pip-version-check",
            "--target",
            str(stage),
            "--require-hashes",
            "--no-deps",
            "-r",
            str(requirements),
        ])
        distribution, version = _plugin_entry_point(stage, plugin_name)
        expected_distribution = record.get("distribution")
        expected_version = record.get("version")
        if (
            not isinstance(expected_distribution, str)
            or _normalized_name(distribution) != _normalized_name(expected_distribution)
            or version != expected_version
        ):
            raise _runtime_error(
                f"Locked package for plugin {plugin_name!r} resolved a different distribution "
                "or version."
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists():
            try:
                os.replace(stage, target)
            except FileExistsError:
                if not target.is_dir():
                    raise
    return target


def _activate_plugin(interp: Any, site_packages: Path, plugin_name: str) -> bool:
    path = str(site_packages)
    if path not in sys.path:
        sys.path.insert(0, path)
    load_plugins_into(interp)
    return plugin_name in interp.modules


async def ensure_python_plugin(interp: Any, plugin_name: str) -> None:
    if not _MODULE_NAME_RE.fullmatch(plugin_name):
        raise LunRuntimeError(
            f"Automatic plugin installation only accepts Python-style module names: {plugin_name!r}.",
            "ImportError",
        )
    project_dir = _project_root(Path(interp.base_dir))
    async with _project_lock(project_dir):
        async with _cross_process_lock(project_dir):
            await _ensure_python_plugin_locked(interp, project_dir, plugin_name)


async def _ensure_python_plugin_locked(
    interp: Any,
    project_dir: Path,
    plugin_name: str,
) -> None:
    lock = read_lockfile(project_dir)
    record = lock["plugins"].get(plugin_name)
    install_disabled = os.getenv("LUN_NO_AUTO_INSTALL", "").lower() in {
        "1",
        "true",
        "yes",
        "on",
    }

    if record is None:
        if install_disabled:
            raise LunRuntimeError(
                f"Plugin {plugin_name!r} is not installed and automatic installation is disabled "
                "by LUN_NO_AUTO_INSTALL.",
                "ImportError",
            )
        record = await _install_latest(project_dir, plugin_name)
        site_packages = _record_site_path(project_dir, record)
        if not _activate_plugin(interp, site_packages, plugin_name):
            raise LunRuntimeError(
                f"Installed package {record['distribution']!r} but it did not register "
                f"the {plugin_name!r} Lun plugin.",
                "ImportError",
            )
        lock["plugins"][plugin_name] = record
        _write_lockfile(project_dir, lock)
        return

    if not isinstance(record, dict):
        raise LunRuntimeError(f"Invalid lock entry for plugin {plugin_name!r}.", "ImportError")
    site_packages = _record_site_path(project_dir, record)
    if not site_packages.is_dir():
        if install_disabled:
            raise LunRuntimeError(
                f"Locked plugin {plugin_name!r} is not installed locally and automatic "
                "installation is disabled by LUN_NO_AUTO_INSTALL.",
                "ImportError",
            )
        site_packages = await _install_locked(project_dir, plugin_name, record)
    if not _activate_plugin(interp, site_packages, plugin_name):
        raise LunRuntimeError(
            f"Locked package for plugin {plugin_name!r} has no matching Lun entry point.",
            "ImportError",
        )


def list_project_plugins(project_dir: Path) -> list[dict[str, Any]]:
    lock = read_lockfile(project_dir)
    entries = []
    for name, record in sorted(lock["plugins"].items()):
        if not isinstance(record, dict):
            raise _runtime_error(f"Invalid lock entry for plugin {name!r}.")
        site_packages = _record_site_path(project_dir, record)
        entries.append({
            "name": name,
            "kind": "project_lock",
            "source": str(record.get("distribution", "PyPI")),
            "version": record.get("version"),
            "installed": site_packages.is_dir(),
        })
    return entries


async def upgrade_project_plugins(project_dir: Path) -> list[str]:
    project_dir = _project_root(project_dir)
    async with _project_lock(project_dir):
        async with _cross_process_lock(project_dir):
            return await _upgrade_project_plugins_locked(project_dir)


async def _upgrade_project_plugins_locked(project_dir: Path) -> list[str]:
    lock = read_lockfile(project_dir)
    names = sorted(lock["plugins"])
    if not names:
        return []
    updated = _empty_lock()
    for name in names:
        if not _MODULE_NAME_RE.fullmatch(name):
            raise _runtime_error(f"Invalid plugin name in lockfile: {name!r}.")
        record = await _install_latest(project_dir, name)
        updated["plugins"][name] = record
    _write_lockfile(project_dir, updated)
    return names
