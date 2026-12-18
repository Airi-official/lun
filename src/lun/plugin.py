from __future__ import annotations

import asyncio
import hashlib
import importlib.metadata
import importlib.util
import inspect
import os
import re
import sys
import threading
import weakref
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Sequence

if TYPE_CHECKING:
    from .core import Interpreter

PLUGIN_GROUP = "lun.plugins"
ModuleBuilder = Callable[["Interpreter"], dict[str, Any]]
UnloadHook = Callable[[], Any]

_VALID_PLUGIN_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


class PluginError(Exception):
    """Base exception for plugin discovery, validation, and lifecycle errors."""


class PluginLoadError(PluginError):
    """Raised when a plugin fails validation, dependency checks, or execution."""


class PluginConflictError(PluginError):
    """Raised when strict registration detects a conflicting plugin name."""


@dataclass
class PluginSpec:
    name: str
    builder: ModuleBuilder
    kind: str  # "entry_point" | "local_file" | "registered"
    source: str
    override: bool = False
    version: str = "0.1.0"
    description: str = ""
    author: str = ""
    requires: tuple[str, ...] = ()
    on_unload: UnloadHook | None = None
    is_lazy: bool = False


@dataclass
class AttachedBotSession:
    script_path: Path
    interp: Any
    added_listeners: list[tuple[str, Any]] = field(default_factory=list)
    added_cmd_names: list[str] = field(default_factory=list)
    replaced_cmds: dict[str, Any] = field(default_factory=dict)
    added_tree_commands: list[tuple[str, Any, Any]] = field(default_factory=list)
    replaced_tree_commands: dict[tuple[str, Any, Any], Any] = field(default_factory=dict)
    bot_wrappers: list[Any] = field(default_factory=list)


_LOCK = threading.RLock()
_REGISTERED_PLUGINS: dict[str, PluginSpec] = {}
_DISABLED_PLUGINS: set[str] = set()
_PLUGIN_DIRS: list[Path] = []
_ATTACHED_SESSIONS: weakref.WeakKeyDictionary[Any, dict[str, AttachedBotSession]] = (
    weakref.WeakKeyDictionary()
)
# Fallback for non-weak-referenceable mocks/custom bot wrappers in tests
_ATTACHED_SESSIONS_FALLBACK: dict[int, dict[str, AttachedBotSession]] = {}


def _validate_plugin_name(name: str) -> str:
    clean_name = str(name).strip()
    if not clean_name:
        raise ValueError("Plugin name cannot be empty.")
    if not _VALID_PLUGIN_NAME_RE.match(clean_name):
        raise ValueError(
            f"Invalid plugin name {clean_name!r}. "
            "Use letters, digits, '_', '-', or '.', starting with a letter or '_'."
        )
    return clean_name


def _normalize_requires(requires: Iterable[str] | str | None) -> tuple[str, ...]:
    if requires is None:
        return ()
    if isinstance(requires, str):
        return (requires.strip(),) if requires.strip() else ()
    return tuple(str(r).strip() for r in requires if str(r).strip())


def _find_missing_dependencies(requires: Sequence[str]) -> list[str]:
    missing: list[str] = []
    for req in requires:
        # Handle version specifiers like "aiohttp>=3.9" or "Pillow==11.0"
        pkg = re.split(r"[<>=!~;\s\[]", req, maxsplit=1)[0].strip()
        if not pkg:
            continue
        module_name = pkg.replace("-", "_")
        if (
            importlib.util.find_spec(module_name) is None
            and importlib.util.find_spec(pkg) is None
        ):
            missing.append(req)
    return missing


def _wrap_builder(spec: PluginSpec) -> ModuleBuilder:
    """Guard plugin execution with dependency checks and return-type validation."""

    def _safe_builder(interp: Interpreter) -> dict[str, Any]:
        missing = _find_missing_dependencies(spec.requires)
        if missing:
            raise PluginLoadError(
                f"Plugin {spec.name!r} is missing required packages: {', '.join(missing)}. "
                f"Install via: pip install {' '.join(missing)}"
            )
        try:
            result = spec.builder(interp)
        except PluginLoadError:
            raise
        except Exception as exc:
            raise PluginLoadError(
                f"Plugin {spec.name!r} ({spec.source}) failed while building: "
                f"{type(exc).__name__}: {exc}"
            ) from exc

        if inspect.iscoroutine(result) or inspect.isawaitable(result):
            if inspect.iscoroutine(result):
                result.close()
            raise PluginLoadError(
                f"Plugin builder for {spec.name!r} must be synchronous and return a dict, "
                "not a coroutine/awaitable."
            )
        if not isinstance(result, dict):
            raise PluginLoadError(
                f"Plugin {spec.name!r} must return a dict module namespace, "
                f"got {type(result).__name__}."
            )
        return result

    return _safe_builder


def register_plugin(
    name: str,
    builder: ModuleBuilder,
    *,
    override: bool = False,
    version: str = "0.1.0",
    description: str = "",
    author: str = "",
    requires: Iterable[str] | str | None = None,
    source: str = "runtime",
    on_unload: UnloadHook | None = None,
    strict: bool = False,
) -> PluginSpec:
    """Register a Python module builder exposed in .lun scripts via `use <name>`."""
    clean_name = _validate_plugin_name(name)
    if not callable(builder):
        raise TypeError(f"Plugin builder for {clean_name!r} must be callable.")
    if on_unload is not None and not callable(on_unload):
        raise TypeError(f"on_unload hook for {clean_name!r} must be callable.")

    spec = PluginSpec(
        name=clean_name,
        builder=builder,
        kind="registered",
        source=str(source),
        override=bool(override),
        version=str(version),
        description=str(description),
        author=str(author),
        requires=_normalize_requires(requires),
        on_unload=on_unload,
        is_lazy=False,
    )
    with _LOCK:
        if strict and clean_name in _REGISTERED_PLUGINS:
            raise PluginConflictError(f"Plugin {clean_name!r} is already registered.")
        if clean_name in _REGISTERED_PLUGINS and not override:
            print(f"[lun:warn] Replacing previously registered plugin {clean_name!r}.")
        _REGISTERED_PLUGINS[clean_name] = spec
    return spec


def plugin(
    name: str,
    *,
    override: bool = False,
    version: str = "0.1.0",
    description: str = "",
    author: str = "",
    requires: Iterable[str] | str | None = None,
    on_unload: UnloadHook | None = None,
) -> Callable[[ModuleBuilder], ModuleBuilder]:
    """Decorator shortcut for registering a Lun plugin builder."""

    def _decorator(fn: ModuleBuilder) -> ModuleBuilder:
        register_plugin(
            name,
            fn,
            override=override,
            version=version,
            description=description,
            author=author,
            requires=requires,
            source=f"{fn.__module__}.{fn.__qualname__}",
            on_unload=on_unload,
        )
        return fn

    return _decorator


def _invoke_unload_sync(name: str, hook: UnloadHook | None) -> None:
    if hook is None:
        return
    try:
        res = hook()
        if inspect.iscoroutine(res):
            res.close()
            print(
                f"[lun:warn] Async on_unload hook for {name!r} cannot be awaited "
                "from sync unregister_plugin(); keep it sync or unload via detach_from_bot()."
            )
    except Exception as exc:
        print(f"[lun:warn] on_unload hook for {name!r} raised {type(exc).__name__}: {exc}")


async def _invoke_unload_async(name: str, hook: UnloadHook | None) -> None:
    if hook is None:
        return
    try:
        res = hook()
        if inspect.isawaitable(res):
            await res
    except Exception as exc:
        print(f"[lun:warn] on_unload hook for {name!r} raised {type(exc).__name__}: {exc}")


def unregister_plugin(name: str) -> bool:
    clean_name = str(name).strip()
    with _LOCK:
        spec = _REGISTERED_PLUGINS.pop(clean_name, None)
    if spec is None:
        return False
    _invoke_unload_sync(clean_name, spec.on_unload)
    return True


def disable_plugin(name: str) -> None:
    """Prevent a plugin from being loaded into future interpreters."""
    with _LOCK:
        _DISABLED_PLUGINS.add(str(name).strip())


def enable_plugin(name: str) -> None:
    """Re-enable a previously disabled plugin."""
    with _LOCK:
        _DISABLED_PLUGINS.discard(str(name).strip())


def is_plugin_enabled(name: str) -> bool:
    with _LOCK:
        return str(name).strip() not in _DISABLED_PLUGINS


def add_plugin_dir(path: str | Path) -> Path:
    """Register a directory to scan for local `.py` plugins."""
    resolved = Path(path).expanduser().resolve()
    with _LOCK:
        if resolved not in _PLUGIN_DIRS:
            _PLUGIN_DIRS.append(resolved)
    return resolved


def remove_plugin_dir(path: str | Path) -> bool:
    resolved = Path(path).expanduser().resolve()
    with _LOCK:
        if resolved in _PLUGIN_DIRS:
            _PLUGIN_DIRS.remove(resolved)
            return True
    return False


def clear_plugin_dirs() -> None:
    with _LOCK:
        _PLUGIN_DIRS.clear()


def _get_entry_points() -> list[importlib.metadata.EntryPoint]:
    try:
        return list(importlib.metadata.entry_points(group=PLUGIN_GROUP))
    except TypeError:
        # Python 3.9 compatibility fallback
        all_eps = importlib.metadata.entry_points()
        if hasattr(all_eps, "select"):
            return list(all_eps.select(group=PLUGIN_GROUP))
        if isinstance(all_eps, dict):
            return list(all_eps.get(PLUGIN_GROUP, ()))
        return []


def _make_lazy_entry_point_builder(ep: importlib.metadata.EntryPoint) -> ModuleBuilder:
    cached: dict[str, ModuleBuilder] = {}

    def _lazy_builder(interp: Interpreter) -> dict[str, Any]:
        if "fn" not in cached:
            loaded = ep.load()
            if not callable(loaded):
                raise PluginLoadError(
                    f"Entry point plugin {ep.name!r} ({ep.value}) is not callable."
                )
            cached["fn"] = loaded
        return cached["fn"](interp)

    return _lazy_builder


def _discover_entry_point_specs(*, resolve: bool = False) -> tuple[dict[str, PluginSpec], dict[str, str]]:
    found: dict[str, PluginSpec] = {}
    errors: dict[str, str] = {}
    try:
        eps = _get_entry_points()
    except Exception as exc:
        print(f"[lun:warn] Could not scan plugin entry points: {exc}")
        return found, errors

    for ep in eps:
        dist = getattr(ep, "dist", None)
        dist_name = getattr(dist, "name", None) if dist else None
        dist_version = getattr(dist, "version", "0.1.0") if dist else "0.1.0"
        source = f"{dist_name} ({ep.value})" if dist_name else str(ep.value)

        try:
            clean_name = _validate_plugin_name(ep.name)
        except ValueError as exc:
            errors[ep.name] = str(exc)
            continue

        if resolve:
            try:
                loaded = ep.load()
                if not callable(loaded):
                    errors[clean_name] = "Entry point target is not callable."
                    continue
                builder: ModuleBuilder = loaded
                is_lazy = False
            except Exception as exc:
                errors[clean_name] = f"{type(exc).__name__}: {exc}"
                print(f"[lun:warn] Failed to load plugin {clean_name!r}: {errors[clean_name]}")
                continue
        else:
            builder = _make_lazy_entry_point_builder(ep)
            is_lazy = True

        found[clean_name] = PluginSpec(
            name=clean_name,
            builder=builder,
            kind="entry_point",
            source=source,
            override=False,
            version=str(dist_version),
            is_lazy=is_lazy,
        )
    return found, errors


def _import_local_module(path: Path) -> Any:
    resolved = path.resolve()
    digest = hashlib.sha1(str(resolved).encode("utf-8")).hexdigest()[:12]
    mod_name = f"_lun_local_plugin_{digest}"
    spec = importlib.util.spec_from_file_location(mod_name, resolved)
    if spec is None or spec.loader is None:
        raise PluginLoadError(f"Could not create import spec for plugin file: {resolved}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return module


def load_plugin_file(path: str | Path) -> list[PluginSpec]:
    """Load one local Python plugin file without mutating global registered plugins.

    Supported file conventions:
      1. `PLUGIN_NAME = "foo"` and `def build_plugin(interp): return {...}`
         (aliases: `build`, `setup`), with optional `PLUGIN_META`, `PLUGIN_VERSION`,
         `PLUGIN_DESCRIPTION`, `PLUGIN_AUTHOR`, `PLUGIN_REQUIRES`, `PLUGIN_OVERRIDE`, `on_unload`.
      2. `def register(register_fn): register_fn("foo", build_fn, ...)`
         or zero-arg `def register(): ...` (scoped helper).
    """
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise FileNotFoundError(f"Plugin file not found: {resolved}")

    mod = _import_local_module(resolved)
    discovered: list[PluginSpec] = []

    reg_fn = getattr(mod, "register", None)
    if callable(reg_fn):
        def _scoped_register(name: str, builder: ModuleBuilder, **kwargs: Any) -> PluginSpec:
            clean_name = _validate_plugin_name(name)
            if not callable(builder):
                raise TypeError(f"Plugin builder for {clean_name!r} must be callable.")
            spec = PluginSpec(
                name=clean_name,
                builder=builder,
                kind="local_file",
                source=str(resolved),
                override=bool(kwargs.get("override", False)),
                version=str(kwargs.get("version", "0.1.0")),
                description=str(kwargs.get("description", "")),
                author=str(kwargs.get("author", "")),
                requires=_normalize_requires(kwargs.get("requires")),
                on_unload=kwargs.get("on_unload"),
            )
            discovered.append(spec)
            return spec

        sig = inspect.signature(reg_fn)
        if len(sig.parameters) >= 1:
            reg_fn(_scoped_register)
        else:
            reg_fn()
        return discovered

    builder = getattr(mod, "build_plugin", None) or getattr(mod, "build", None) or getattr(mod, "setup", None)
    if not callable(builder):
        return discovered

    meta = getattr(mod, "PLUGIN_META", None)
    meta_dict = dict(meta) if isinstance(meta, dict) else {}
    raw_name = getattr(mod, "PLUGIN_NAME", None) or meta_dict.get("name") or resolved.stem
    clean_name = _validate_plugin_name(str(raw_name))
    discovered.append(
        PluginSpec(
            name=clean_name,
            builder=builder,
            kind="local_file",
            source=str(resolved),
            override=bool(getattr(mod, "PLUGIN_OVERRIDE", meta_dict.get("override", False))),
            version=str(getattr(mod, "PLUGIN_VERSION", meta_dict.get("version", "0.1.0"))),
            description=str(getattr(mod, "PLUGIN_DESCRIPTION", meta_dict.get("description", ""))),
            author=str(getattr(mod, "PLUGIN_AUTHOR", meta_dict.get("author", ""))),
            requires=_normalize_requires(getattr(mod, "PLUGIN_REQUIRES", meta_dict.get("requires"))),
            on_unload=getattr(mod, "on_unload", None),
        )
    )
    return discovered


def _resolve_scan_dirs(plugin_dirs: Iterable[str | Path] | None) -> list[Path]:
    with _LOCK:
        dirs = list(_PLUGIN_DIRS)
    env_dirs = os.getenv("LUN_PLUGIN_DIRS", "").strip()
    if env_dirs:
        for chunk in env_dirs.split(os.pathsep):
            if chunk.strip():
                dirs.append(Path(chunk.strip()).expanduser().resolve())
    if plugin_dirs is not None:
        for d in plugin_dirs:
            dirs.append(Path(d).expanduser().resolve())

    # Deduplicate while preserving order
    unique: list[Path] = []
    for d in dirs:
        if d not in unique:
            unique.append(d)
    return unique


def _discover_local_dir_specs(
    plugin_dirs: Iterable[str | Path] | None = None,
    *,
    strict: bool = False,
) -> tuple[dict[str, PluginSpec], dict[str, str]]:
    found: dict[str, PluginSpec] = {}
    errors: dict[str, str] = {}
    for directory in _resolve_scan_dirs(plugin_dirs):
        if not directory.is_dir():
            continue
        for py_file in sorted(directory.glob("*.py")):
            if py_file.name.startswith("_"):
                continue
            try:
                for spec in load_plugin_file(py_file):
                    found[spec.name] = spec
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                errors[str(py_file)] = msg
                if strict:
                    raise PluginLoadError(f"Failed loading local plugin {py_file}: {msg}") from exc
                print(f"[lun:warn] Failed loading local plugin {py_file}: {msg}")
    return found, errors


def list_lun_plugin_files(plugin_dirs: Iterable[str | Path] | None = None) -> list[Path]:
    """Discover sibling `.lun` library files (e.g., `discord.lun`) in plugin directories."""
    files: list[Path] = []
    for directory in _resolve_scan_dirs(plugin_dirs):
        if not directory.is_dir():
            continue
        for lun_file in sorted(directory.glob("*.lun")):
            if lun_file.name.startswith("_"):
                continue
            files.append(lun_file)
    return files


def _collect_all_specs(
    *,
    plugin_dirs: Iterable[str | Path] | None = None,
    include_entry_points: bool = True,
    resolve: bool = False,
    strict: bool = False,
) -> tuple[list[PluginSpec], dict[str, str]]:
    specs: list[PluginSpec] = []
    errors: dict[str, str] = {}

    if include_entry_points:
        ep_specs, ep_errors = _discover_entry_point_specs(resolve=resolve)
        specs.extend(ep_specs.values())
        errors.update(ep_errors)

    local_specs, local_errors = _discover_local_dir_specs(plugin_dirs, strict=strict)
    specs.extend(local_specs.values())
    errors.update(local_errors)

    with _LOCK:
        specs.extend(_REGISTERED_PLUGINS.values())

    return specs, errors


def load_plugins_into(
    interp: Interpreter,
    *,
    plugin_dirs: Iterable[str | Path] | None = None,
    include_entry_points: bool = True,
    eager: bool = False,
    strict: bool = False,
) -> list[str]:
    """Attach entry-point, local-directory, and runtime-registered plugins to `interp`.

    Priority (lowest -> highest):
      1. Built-in modules already present in `interp.modules`
      2. Entry-point plugins (`lun.plugins`) — never overwrite built-ins
      3. Local directory `.py` plugins — respect `PLUGIN_OVERRIDE`
      4. Runtime-registered plugins (`register_plugin`) — respect `override`

    Returns the list of plugin names actually attached.
    """
    specs, _errors = _collect_all_specs(
        plugin_dirs=plugin_dirs,
        include_entry_points=include_entry_points,
        resolve=eager,
        strict=strict,
    )
    attached: list[str] = []
    for spec in specs:
        if not is_plugin_enabled(spec.name):
            continue
        wrapped = _wrap_builder(spec)
        if spec.kind == "entry_point":
            if spec.name not in interp.modules:
                interp.modules[spec.name] = wrapped
                attached.append(spec.name)
        else:
            if spec.override or spec.name not in interp.modules:
                interp.modules[spec.name] = wrapped
                attached.append(spec.name)

    if eager:
        for name in list(attached):
            try:
                interp.modules[name](interp)
            except Exception as exc:
                if strict:
                    raise
                print(f"[lun:warn] Eager init failed for plugin {name!r}: {type(exc).__name__}: {exc}")
    return attached


def list_plugins(
    *,
    plugin_dirs: Iterable[str | Path] | None = None,
    include_entry_points: bool = True,
    resolve: bool = False,
    interp: Interpreter | None = None,
) -> list[dict[str, Any]]:
    """List discovered entry-point, local-file, and runtime plugins without eager imports."""
    specs, errors = _collect_all_specs(
        plugin_dirs=plugin_dirs,
        include_entry_points=include_entry_points,
        resolve=resolve,
    )

    builtin_names: set[str] = set(interp.modules.keys()) if interp is not None else set()
    # Compute effective winner per plugin name using the same rules as load_plugins_into()
    winner_by_name: dict[str, tuple[int, str]] = {}
    for idx, spec in enumerate(specs):
        if not is_plugin_enabled(spec.name):
            continue
        if spec.name in builtin_names and not (spec.kind != "entry_point" and spec.override):
            winner_by_name[spec.name] = (-1, "builtin")
            continue
        if spec.name not in winner_by_name:
            winner_by_name[spec.name] = (idx, spec.kind)
        elif spec.kind != "entry_point" and spec.override:
            winner_by_name[spec.name] = (idx, spec.kind)

    items: list[dict[str, Any]] = []
    for idx, spec in enumerate(specs):
        enabled = is_plugin_enabled(spec.name)
        winner = winner_by_name.get(spec.name)
        active = bool(enabled and winner is not None and winner[0] == idx)
        shadowed_by = None
        if enabled and winner is not None and winner[0] != idx:
            shadowed_by = winner[1]
        missing = _find_missing_dependencies(spec.requires)
        items.append({
            "name": spec.name,
            "kind": spec.kind,
            "source": spec.source,
            "version": spec.version,
            "description": spec.description,
            "author": spec.author,
            "override": spec.override,
            "enabled": enabled,
            "active": active,
            "shadowed_by": shadowed_by,
            "lazy": spec.is_lazy,
            "requires": list(spec.requires),
            "missing_requires": missing,
            "error": errors.get(spec.name),
        })

    items.sort(key=lambda d: (d["name"], d["kind"]))
    return items


# ---------- discord.py Bot Attachment & Lifecycle Management ----------
def _get_session_map(discord_bot: Any, *, create: bool = True) -> dict[str, AttachedBotSession]:
    with _LOCK:
        try:
            sessions = _ATTACHED_SESSIONS.get(discord_bot)
            if sessions is None and create:
                sessions = {}
                _ATTACHED_SESSIONS[discord_bot] = sessions
            return sessions if sessions is not None else {}
        except TypeError:
            key = id(discord_bot)
            if create:
                return _ATTACHED_SESSIONS_FALLBACK.setdefault(key, {})
            return _ATTACHED_SESSIONS_FALLBACK.get(key, {})


def _snapshot_tree(tree: Any) -> dict[tuple[str, Any, Any], Any]:
    snap: dict[tuple[str, Any, Any], Any] = {}
    if tree is None or not hasattr(tree, "get_commands"):
        return snap
    for cmd in tree.get_commands():
        snap[(cmd.name, getattr(cmd, "type", None), None)] = cmd
    guild_cmds = getattr(tree, "_guild_commands", None)
    if isinstance(guild_cmds, dict):
        for gid, mapping in guild_cmds.items():
            if isinstance(mapping, dict):
                for cmd in mapping.values():
                    snap[(cmd.name, getattr(cmd, "type", None), gid)] = cmd
    return snap


def _snapshot_bot_state(
    discord_bot: Any,
) -> tuple[dict[str, dict[int, Any]], dict[str, Any], dict[tuple[str, Any, Any], Any]]:
    extra_events = getattr(discord_bot, "extra_events", {})
    before_events = {
        ev_name: {id(fn): fn for fn in funcs}
        for ev_name, funcs in extra_events.items()
    }
    before_cmds = dict(getattr(discord_bot, "all_commands", {}))
    before_tree = _snapshot_tree(getattr(discord_bot, "tree", None))
    return before_events, before_cmds, before_tree


def _diff_bot_state(
    discord_bot: Any,
    script_path: Path,
    interp: Any,
    before_events: dict[str, dict[int, Any]],
    before_cmds: dict[str, Any],
    before_tree: dict[tuple[str, Any, Any], Any],
) -> AttachedBotSession:
    added_listeners: list[tuple[str, Any]] = []
    for ev_name, funcs in getattr(discord_bot, "extra_events", {}).items():
        old_ids = before_events.get(ev_name, {})
        for fn in funcs:
            if id(fn) not in old_ids:
                added_listeners.append((ev_name, fn))

    added_cmd_names: list[str] = []
    replaced_cmds: dict[str, Any] = {}
    for key, cmd_obj in getattr(discord_bot, "all_commands", {}).items():
        if key not in before_cmds:
            added_cmd_names.append(key)
        elif before_cmds[key] is not cmd_obj:
            replaced_cmds[key] = before_cmds[key]

    after_tree = _snapshot_tree(getattr(discord_bot, "tree", None))
    added_tree_commands = [k for k in after_tree if k not in before_tree]
    replaced_tree_commands = {
        k: before_tree[k] for k in after_tree if k in before_tree and after_tree[k] is not before_tree[k]
    }
    bot_wrappers = list(getattr(interp, "_lun_bot_wrappers", ()))

    return AttachedBotSession(
        script_path=script_path,
        interp=interp,
        added_listeners=added_listeners,
        added_cmd_names=added_cmd_names,
        replaced_cmds=replaced_cmds,
        added_tree_commands=added_tree_commands,
        replaced_tree_commands=replaced_tree_commands,
        bot_wrappers=bot_wrappers,
    )


async def _cleanup_session(discord_bot: Any, session: AttachedBotSession) -> None:
    # 1. Cancel any background loop tasks created by attached BotWrappers
    tasks_to_wait: list[asyncio.Task[Any]] = []
    for wrapper in session.bot_wrappers:
        for task in getattr(wrapper, "_loop_tasks", ()):
            task.cancel()
            tasks_to_wait.append(task)
    if tasks_to_wait:
        await asyncio.gather(*tasks_to_wait, return_exceptions=True)

    # 2. Remove listeners registered by the script
    for ev_name, fn in session.added_listeners:
        try:
            if hasattr(discord_bot, "remove_listener"):
                discord_bot.remove_listener(fn, ev_name)
            elif ev_name in getattr(discord_bot, "extra_events", {}):
                discord_bot.extra_events[ev_name].remove(fn)
        except Exception:
            pass

    # 3. Remove prefix commands (and restore any host command replaced)
    all_cmds = getattr(discord_bot, "all_commands", None)
    if isinstance(all_cmds, dict):
        seen_ids: set[int] = set()
        for key in session.added_cmd_names:
            cmd_obj = all_cmds.get(key)
            if cmd_obj is None or id(cmd_obj) in seen_ids:
                continue
            seen_ids.add(id(cmd_obj))
            cmd_name = getattr(cmd_obj, "name", key)
            try:
                if hasattr(discord_bot, "remove_command"):
                    discord_bot.remove_command(cmd_name)
            except Exception:
                pass
        for key, old_cmd in session.replaced_cmds.items():
            all_cmds[key] = old_cmd

    # 4. Remove slash commands & context menus (and restore any overwritten)
    tree = getattr(discord_bot, "tree", None)
    if tree is not None:
        try:
            import discord
        except Exception:
            discord = None  # type: ignore[assignment]

        for cmd_name, cmd_type, gid in session.added_tree_commands:
            try:
                kwargs: dict[str, Any] = {}
                if cmd_type is not None:
                    kwargs["type"] = cmd_type
                if gid is not None and discord is not None:
                    kwargs["guild"] = discord.Object(id=int(gid))
                tree.remove_command(cmd_name, **kwargs)
            except Exception:
                pass

        for (_name, _ctype, gid), old_cmd in session.replaced_tree_commands.items():
            try:
                kwargs = {"override": True}
                if gid is not None and discord is not None:
                    kwargs["guild"] = discord.Object(id=int(gid))
                tree.add_command(old_cmd, **kwargs)
            except Exception:
                pass

    # 5. Invoke optional cleanup hooks attached to the interpreter
    for hook in getattr(session.interp, "_lun_cleanup_hooks", ()):
        await _invoke_unload_async(str(session.script_path.name), hook)


async def detach_from_bot(discord_bot: Any, script_path: str | Path | None = None) -> int:
    """Detach one (or all) attached `.lun` scripts from a running `discord.py` bot."""
    sessions = _get_session_map(discord_bot, create=False)
    if not sessions:
        return 0

    if script_path is None:
        targets = list(sessions.values())
        sessions.clear()
        with _LOCK:
            _ATTACHED_SESSIONS_FALLBACK.pop(id(discord_bot), None)
    else:
        key = str(Path(script_path).expanduser().resolve())
        target = sessions.pop(key, None)
        targets = [target] if target is not None else []
        if not sessions:
            with _LOCK:
                _ATTACHED_SESSIONS_FALLBACK.pop(id(discord_bot), None)

    for session in targets:
        await _cleanup_session(discord_bot, session)
    return len(targets)


def list_attached_scripts(discord_bot: Any) -> list[str]:
    """Return resolved paths of `.lun` scripts currently attached to `discord_bot`."""
    sessions = _get_session_map(discord_bot, create=False)
    return sorted(sessions.keys())


async def attach_to_bot(
    discord_bot: Any,
    script_path: str | Path,
    *,
    plugin_dirs: Iterable[str | Path] | None = None,
    replace_existing: bool = True,
    strict_plugins: bool = False,
    sync_commands: bool = False,
    sync_guild_id: str | int | None = None,
    start_loops_if_ready: bool = True,
) -> Interpreter:
    """Load a `.lun` script directly onto an existing `discord.py` `commands.Bot`.

    Call inside `setup_hook()`, before `bot.start()` / `bot.run()`, or live for hot-reload.
    Automatically rolls back listeners/commands if execution fails halfway through.
    """
    from .core import Interpreter

    resolved_path = Path(script_path).expanduser().resolve()
    if not resolved_path.is_file():
        raise FileNotFoundError(f"Lun script not found: {resolved_path}")

    key = str(resolved_path)
    sessions = _get_session_map(discord_bot, create=True)
    if replace_existing and key in sessions:
        await detach_from_bot(discord_bot, resolved_path)

    before_events, before_cmds, before_tree = _snapshot_bot_state(discord_bot)

    interp = Interpreter()
    interp._attached_discord_bot = discord_bot  # type: ignore[attr-defined]
    interp._lun_bot_wrappers = []  # type: ignore[attr-defined]
    interp._lun_cleanup_hooks = []  # type: ignore[attr-defined]
    if hasattr(interp, "base_dir"):
        interp.base_dir = resolved_path.parent  # type: ignore[attr-defined]

    # Ensure plugin dirs / latest registered plugins are available after attaching the bot ref
    if plugin_dirs is not None or strict_plugins:
        load_plugins_into(interp, plugin_dirs=plugin_dirs, strict=strict_plugins)

    try:
        await interp.run_file(resolved_path)
    except Exception:
        # Roll back partial listeners/commands so the host bot remains healthy
        partial_session = _diff_bot_state(
            discord_bot, resolved_path, interp, before_events, before_cmds, before_tree
        )
        await _cleanup_session(discord_bot, partial_session)
        raise

    session = _diff_bot_state(
        discord_bot, resolved_path, interp, before_events, before_cmds, before_tree
    )
    sessions[key] = session

    # Start `on loop` tasks immediately when hot-reloading onto an already-ready bot
    if start_loops_if_ready and callable(getattr(discord_bot, "is_ready", None)):
        if discord_bot.is_ready():
            for wrapper in session.bot_wrappers:
                if not getattr(wrapper, "_loops_started", False):
                    wrapper._loops_started = True
                    for interval, fn in getattr(wrapper, "_loop_specs", ()):
                        wrapper._loop_tasks.append(
                            asyncio.create_task(wrapper._run_loop(interval, fn))
                        )

    if sync_commands and hasattr(discord_bot, "tree"):
        if sync_guild_id is not None:
            import discord
            guild_obj = discord.Object(id=int(sync_guild_id))
            discord_bot.tree.copy_global_to(guild=guild_obj)
            await discord_bot.tree.sync(guild=guild_obj)
        else:
            await discord_bot.tree.sync()

    return interp


async def reload_attached_script(
    discord_bot: Any,
    script_path: str | Path,
    **kwargs: Any,
) -> Interpreter:
    """Atomically detach an attached `.lun` script (if present) and reload it."""
    kwargs.setdefault("replace_existing", True)
    return await attach_to_bot(discord_bot, script_path, **kwargs)
