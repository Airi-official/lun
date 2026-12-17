from __future__ import annotations

import importlib.metadata
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

if TYPE_CHECKING:
    from .core import Interpreter

PLUGIN_GROUP = "lun.plugins"
ModuleBuilder = Callable[["Interpreter"], dict[str, Any]]

_REGISTERED_PLUGINS: dict[str, tuple[ModuleBuilder, bool]] = {}


def register_plugin(name: str, builder: ModuleBuilder, *, override: bool = False) -> None:
    """Register a Python module builder exposed in .lun scripts via `use <name>`."""
    clean_name = str(name).strip()
    if not clean_name:
        raise ValueError("Plugin name cannot be empty.")
    if not callable(builder):
        raise TypeError(f"Plugin builder for {clean_name!r} must be callable.")
    _REGISTERED_PLUGINS[clean_name] = (builder, bool(override))


def unregister_plugin(name: str) -> bool:
    return _REGISTERED_PLUGINS.pop(str(name).strip(), None) is not None


def _discover_entry_point_plugins() -> dict[str, tuple[ModuleBuilder, str]]:
    found: dict[str, tuple[ModuleBuilder, str]] = {}
    try:
        eps = importlib.metadata.entry_points(group=PLUGIN_GROUP)
    except Exception as exc:
        print(f"[lun:warn] Could not scan plugin entry points: {exc}")
        return found

    for ep in eps:
        try:
            loaded = ep.load()
            if callable(loaded):
                source = f"{ep.dist.name} ({ep.value})" if getattr(ep, "dist", None) else str(ep.value)
                found[ep.name] = (loaded, source)
            else:
                print(f"[lun:warn] Entry point plugin {ep.name!r} is not callable (skipped).")
        except Exception as exc:
            print(f"[lun:warn] Failed to load plugin {ep.name!r}: {type(exc).__name__}: {exc}")
    return found


def load_plugins_into(interp: Interpreter) -> None:
    """Attach installed entry-point plugins and in-memory registered plugins."""
    for name, (builder, _src) in _discover_entry_point_plugins().items():
        # Built-in modules stay protected from accidental overwrite
        interp.modules.setdefault(name, builder)

    for name, (builder, override) in _REGISTERED_PLUGINS.items():
        if override or name not in interp.modules:
            interp.modules[name] = builder


def list_plugins() -> list[dict[str, str]]:
    """List all discovered entry-point and runtime-registered plugins."""
    items: list[dict[str, str]] = []
    for name, (_builder, source) in sorted(_discover_entry_point_plugins().items()):
        items.append({"name": name, "kind": "entry_point", "source": source})
    for name in sorted(_REGISTERED_PLUGINS):
        items.append({"name": name, "kind": "registered", "source": "runtime"})
    return items


async def attach_to_bot(discord_bot: Any, script_path: str | Path) -> Interpreter:
    """Load a .lun script directly onto an existing discord.py commands.Bot instance.

    Call this inside setup_hook() or before bot.start()/bot.run().
    Any `bot.start(...)` call inside the .lun file is automatically skipped.
    """
    from .core import Interpreter

    interp = Interpreter()
    interp._attached_discord_bot = discord_bot  # type: ignore[attr-defined]
    await interp.run_file(Path(script_path))
    return interp
