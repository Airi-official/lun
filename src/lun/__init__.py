from __future__ import annotations

from pathlib import Path
from typing import Any

from .core import Interpreter, LunRuntimeError, LunSyntaxError, lun_to_str
from .plugin import (
    PLUGIN_GROUP,
    attach_to_bot,
    list_plugins,
    register_plugin,
    unregister_plugin,
)
from .transpiler import to_ast_json, to_pretty_lun, to_python

__version__ = "2.3.5.0.2-alpha"


async def run_file(path: str | Path, *, interp: Interpreter | None = None) -> Interpreter:
    runtime = interp or Interpreter()
    await runtime.run_file(Path(path))
    return runtime


async def run_code(source: str, *, interp: Interpreter | None = None) -> Interpreter:
    runtime = interp or Interpreter()
    await runtime.run(source)
    return runtime


def check_file(path: str | Path) -> tuple[list[Path], int, list[tuple[Path, str]]]:
    from .cli import check_project
    return check_project(Path(path))


__all__ = [
    "__version__",
    "PLUGIN_GROUP",
    "Interpreter",
    "LunRuntimeError",
    "LunSyntaxError",
    "lun_to_str",
    "run_file",
    "run_code",
    "check_file",
    "to_python",
    "to_ast_json",
    "to_pretty_lun",
    "register_plugin",
    "unregister_plugin",
    "list_plugins",
    "attach_to_bot",
]
