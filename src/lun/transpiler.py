from __future__ import annotations

import builtins
import dataclasses
import json
import keyword
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .core import (
    AssignTarget,
    Binary,
    Break,
    Call,
    CallArg,
    CompoundAssign,
    Continue,
    DictLiteral,
    ExprStmt,
    FnDef,
    FnExpr,
    ForIn,
    If,
    Index,
    Let,
    ListLiteral,
    Literal,
    Member,
    On,
    Param,
    Parser,
    Return,
    TemplateExpr,
    Throw,
    TryCatch,
    Unary,
    Use,
    Var,
    While,
    tokenize,
)

_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_TOKEN_LIKE_RE = re.compile(r"^[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{20,}$")

_BIN_PREC: dict[str, int] = {
    "??": 0,
    "or": 1,
    "and": 2,
    "==": 3,
    "!=": 3,
    "<": 4,
    ">": 4,
    "<=": 4,
    ">=": 4,
    "in": 4,
    "not in": 4,
    "+": 5,
    "-": 5,
    "*": 6,
    "/": 6,
    "//": 6,
    "%": 6,
    "**": 7,
}
_RIGHT_ASSOC_OPS = frozenset({"**", "??"})

_RESERVED_RUNTIME_NAMES = frozenset({
    "asyncio",
    "builtins",
    "inspect",
    "Path",
    "SimpleNamespace",
    "Interpreter",
    "LunRuntimeError",
    "lun_to_str",
    "_interp",
    "_LUN_MISSING",
    "_LUN_RESERVED",
    "main",
})


class TranspileError(Exception):
    """Raised when transpilation, static checks, or generated Python compilation fail."""


@dataclass(frozen=True)
class Diagnostic:
    severity: str  # "error" | "warning"
    kind: str
    message: str
    scope: str = "<module>"

    def to_dict(self) -> dict[str, str]:
        return {
            "severity": self.severity,
            "kind": self.kind,
            "message": self.message,
            "scope": self.scope,
        }


def _safe_mod_ident(module_path: str, *, is_file: bool = True) -> str:
    raw = Path(module_path.replace("\\", "/")).stem if is_file else module_path
    cleaned = re.sub(r"\W+", "_", raw).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"mod_{cleaned}"
    return cleaned


def _py_ident(name: str) -> str:
    return f"{name}_" if keyword.iskeyword(name) else name


def _is_safe_immutable_literal(node: Any) -> bool:
    return isinstance(node, Literal) and (
        node.value is None or isinstance(node.value, (bool, int, float, str))
    )


def _walk_expr_children(node: Any) -> Iterable[Any]:
    if isinstance(node, TemplateExpr):
        for kind, val in node.parts:
            if kind == "expr":
                yield val
    elif isinstance(node, ListLiteral):
        yield from node.elements
    elif isinstance(node, DictLiteral):
        for k, v in node.entries:
            if not isinstance(k, str):
                yield k
            yield v
    elif isinstance(node, Member):
        yield node.obj
    elif isinstance(node, Index):
        yield node.obj
        yield node.key
    elif isinstance(node, Unary):
        yield node.operand
    elif isinstance(node, Binary):
        yield node.left
        yield node.right
    elif isinstance(node, Call):
        yield node.callee
        for arg in node.args:
            yield arg.value


def _collect_all_idents(stmts: list[Any]) -> set[str]:
    """Collect every identifier across the AST so generated names never collide."""
    names: set[str] = set()

    def _visit_expr(node: Any) -> None:
        if isinstance(node, Var):
            names.add(node.name)
        elif isinstance(node, FnExpr):
            for p in node.params:
                names.add(p.name)
                if p.default is not None:
                    _visit_expr(p.default)
            _visit_stmts(node.body)
        else:
            for child in _walk_expr_children(node):
                _visit_expr(child)

    def _visit_stmts(nodes: list[Any]) -> None:
        for node in nodes:
            if isinstance(node, Use):
                bind = node.alias or _safe_mod_ident(node.module, is_file=node.is_file)
                names.add(bind)
            elif isinstance(node, Let):
                names.add(node.name)
                _visit_expr(node.expr)
            elif isinstance(node, AssignTarget):
                _visit_expr(node.target)
                _visit_expr(node.expr)
            elif isinstance(node, CompoundAssign):
                _visit_expr(node.target)
                _visit_expr(node.expr)
            elif isinstance(node, FnDef):
                names.add(node.name)
                for p in node.params:
                    names.add(p.name)
                    if p.default is not None:
                        _visit_expr(p.default)
                _visit_stmts(node.body)
            elif isinstance(node, On):
                for a in node.spec_args:
                    _visit_expr(a)
                for p in node.params:
                    names.add(p.name)
                    if p.default is not None:
                        _visit_expr(p.default)
                _visit_stmts(node.body)
            elif isinstance(node, If):
                _visit_expr(node.cond)
                _visit_stmts(node.then_body)
                _visit_stmts(node.else_body)
            elif isinstance(node, While):
                _visit_expr(node.cond)
                _visit_stmts(node.body)
            elif isinstance(node, ForIn):
                names.update(node.var_names)
                _visit_expr(node.iterable)
                _visit_stmts(node.body)
            elif isinstance(node, TryCatch):
                _visit_stmts(node.try_body)
                if node.err_name:
                    names.add(node.err_name)
                _visit_stmts(node.catch_body)
            elif isinstance(node, (Return, Throw)):
                if node.expr is not None:
                    _visit_expr(node.expr)
            elif isinstance(node, ExprStmt):
                _visit_expr(node.expr)

    _visit_stmts(stmts)
    return names


def _collect_scope_info(stmts: list[Any]) -> tuple[set[str], set[str], set[str]]:
    """Collect (declared_vars, assigned_vars, const_vars) directly in the current scope."""
    declared: set[str] = set()
    assigned: set[str] = set()
    consts: set[str] = set()

    def _walk(nodes: list[Any]) -> None:
        for node in nodes:
            if isinstance(node, Use):
                bind = node.alias or (
                    _safe_mod_ident(node.module, is_file=node.is_file)
                    if node.is_file or not _IDENT_RE.match(node.module)
                    else node.module
                )
                declared.add(bind)
            elif isinstance(node, Let):
                declared.add(node.name)
                if getattr(node, "is_const", False):
                    consts.add(node.name)
            elif isinstance(node, FnDef):
                declared.add(node.name)
            elif isinstance(node, On):
                continue
            elif isinstance(node, (AssignTarget, CompoundAssign)):
                if isinstance(node.target, Var):
                    assigned.add(node.target.name)
            elif isinstance(node, ForIn):
                declared.update(node.var_names)
                _walk(node.body)
            elif isinstance(node, TryCatch):
                _walk(node.try_body)
                if node.err_name:
                    declared.add(node.err_name)
                _walk(node.catch_body)
            elif isinstance(node, If):
                _walk(node.then_body)
                _walk(node.else_body)
            elif isinstance(node, While):
                _walk(node.body)

    _walk(stmts)
    return declared, assigned, consts


def _contains_fn_expr(node: Any) -> bool:
    if isinstance(node, FnExpr):
        return True
    return any(_contains_fn_expr(child) for child in _walk_expr_children(node))


def _is_terminating_stmt(node: Any) -> bool:
    return isinstance(node, (Return, Break, Continue, Throw))


# ---------- 1. Static Analysis & Diagnostics ----------
def analyze_ast(stmts: list[Any], *, source_name: str = "<input>") -> list[Diagnostic]:
    """Run lightweight static checks on a parsed `.lun` AST."""
    diags: list[Diagnostic] = []

    def _check_params(params: list[Param], scope: str) -> set[str]:
        seen: set[str] = set()
        for p in params:
            if p.name in seen:
                diags.append(Diagnostic("error", "duplicate_param", f"Duplicate parameter '{p.name}'.", scope))
            seen.add(p.name)
            if p.default is not None:
                _check_expr(p.default, scope, in_fn=True, loop_depth=0, const_scopes=[])
        return seen

    def _is_const_in_scopes(name: str, const_scopes: list[tuple[set[str], set[str]]]) -> bool:
        for declared, consts in reversed(const_scopes):
            if name in declared:
                return name in consts
        return False

    def _check_expr(
        node: Any,
        scope: str,
        *,
        in_fn: bool,
        loop_depth: int,
        const_scopes: list[tuple[set[str], set[str]]],
    ) -> None:
        if isinstance(node, FnExpr):
            fn_scope = f"{scope}::<fn>"
            param_names = _check_params(node.params, fn_scope)
            _check_block(node.body, fn_scope, in_fn=True, loop_depth=0, const_scopes=const_scopes, extra_declared=param_names)
            return

        if isinstance(node, Call) and isinstance(node.callee, Member) and node.callee.name == "start":
            first = node.args[0].value if node.args else None
            if isinstance(first, Literal) and isinstance(first.value, str):
                token_str = first.value.strip()
                if token_str and (_TOKEN_LIKE_RE.match(token_str) or len(token_str) >= 50):
                    diags.append(
                        Diagnostic(
                            "warning",
                            "hardcoded_secret",
                            "Possible hardcoded token passed to .start(...). Use env.get('DISCORD_TOKEN') instead.",
                            scope,
                        )
                    )

        for child in _walk_expr_children(node):
            _check_expr(child, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=const_scopes)

    def _check_block(
        nodes: list[Any],
        scope: str,
        *,
        in_fn: bool,
        loop_depth: int,
        const_scopes: list[tuple[set[str], set[str]]],
        extra_declared: set[str] | None = None,
        is_new_scope: bool = True,
    ) -> None:
        if is_new_scope:
            declared, _assigned, consts = _collect_scope_info(nodes)
            if extra_declared:
                declared = declared | extra_declared
            cur_scopes = [*const_scopes, (declared, consts)]
        else:
            cur_scopes = const_scopes

        seen_names: set[str] = set()
        terminated = False
        for node in nodes:
            if terminated:
                diags.append(
                    Diagnostic("warning", "unreachable_code", f"Unreachable statement after control-flow exit ({type(node).__name__}).", scope)
                )
                terminated = False

            if isinstance(node, Use):
                bind = node.alias or _safe_mod_ident(node.module, is_file=node.is_file)
                if bind in seen_names:
                    diags.append(Diagnostic("warning", "duplicate_binding", f"Duplicate binding '{bind}' in same block.", scope))
                seen_names.add(bind)
            elif isinstance(node, Let):
                if node.name in seen_names:
                    diags.append(Diagnostic("warning", "duplicate_binding", f"Variable '{node.name}' redeclared in same block.", scope))
                seen_names.add(node.name)
                if node.name in _RESERVED_RUNTIME_NAMES or node.name.startswith("_lun_"):
                    diags.append(Diagnostic("warning", "reserved_name", f"Identifier '{node.name}' uses a reserved transpiler name.", scope))
                _check_expr(node.expr, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
            elif isinstance(node, (AssignTarget, CompoundAssign)):
                if isinstance(node.target, Var) and _is_const_in_scopes(node.target.name, cur_scopes):
                    diags.append(Diagnostic("error", "const_reassign", f"Cannot reassign const variable '{node.target.name}'.", scope))
                _check_expr(node.target, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
                _check_expr(node.expr, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
            elif isinstance(node, FnDef):
                fn_scope = f"{scope}::{node.name}" if scope != "<module>" else node.name
                param_names = _check_params(node.params, fn_scope)
                _check_block(node.body, fn_scope, in_fn=True, loop_depth=0, const_scopes=cur_scopes, extra_declared=param_names)
            elif isinstance(node, On):
                on_scope = f"on {node.target}.{node.event}"
                for a in node.spec_args:
                    _check_expr(a, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
                param_names = _check_params(node.params, on_scope)
                _check_block(node.body, on_scope, in_fn=True, loop_depth=0, const_scopes=cur_scopes, extra_declared=param_names)
            elif isinstance(node, Return):
                if not in_fn:
                    diags.append(Diagnostic("error", "invalid_return", "'return' cannot be used outside a function or 'on' handler.", scope))
                if node.expr is not None:
                    _check_expr(node.expr, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
            elif isinstance(node, (Break, Continue)):
                if loop_depth <= 0:
                    kw = "break" if isinstance(node, Break) else "continue"
                    diags.append(Diagnostic("error", "invalid_loop_ctl", f"'{kw}' cannot be used outside a loop.", scope))
            elif isinstance(node, Throw):
                _check_expr(node.expr, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
            elif isinstance(node, If):
                _check_expr(node.cond, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
                _check_block(node.then_body, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes, is_new_scope=False)
                _check_block(node.else_body, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes, is_new_scope=False)
            elif isinstance(node, While):
                _check_expr(node.cond, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
                _check_block(node.body, scope, in_fn=in_fn, loop_depth=loop_depth + 1, const_scopes=cur_scopes, is_new_scope=False)
            elif isinstance(node, ForIn):
                _check_expr(node.iterable, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)
                _check_block(node.body, scope, in_fn=in_fn, loop_depth=loop_depth + 1, const_scopes=cur_scopes, is_new_scope=False)
            elif isinstance(node, TryCatch):
                _check_block(node.try_body, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes, is_new_scope=False)
                _check_block(node.catch_body, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes, is_new_scope=False)
            elif isinstance(node, ExprStmt):
                _check_expr(node.expr, scope, in_fn=in_fn, loop_depth=loop_depth, const_scopes=cur_scopes)

            if _is_terminating_stmt(node):
                terminated = True

    _check_block(stmts, source_name, in_fn=False, loop_depth=0, const_scopes=[])
    return diags


def analyze_source(source: str, *, source_name: str = "<input>") -> list[Diagnostic]:
    """Parse and statically analyze `.lun` source code."""
    stmts = Parser(tokenize(source)).parse()
    return analyze_ast(stmts, source_name=source_name)


# ---------- 2. AST -> JSON ----------
def _ast_to_dict(node: Any) -> Any:
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        data: dict[str, Any] = {"_type": type(node).__name__}
        for f in dataclasses.fields(node):
            data[f.name] = _ast_to_dict(getattr(node, f.name))
        return data
    if isinstance(node, (list, tuple)):
        return [_ast_to_dict(x) for x in node]
    return node


def _ast_stats(stmts: list[Any]) -> dict[str, int]:
    counts: dict[str, int] = {"statements": len(stmts)}

    def _visit(node: Any) -> None:
        if dataclasses.is_dataclass(node) and not isinstance(node, type):
            tname = type(node).__name__
            counts[tname] = counts.get(tname, 0) + 1
            for f in dataclasses.fields(node):
                _visit(getattr(node, f.name))
        elif isinstance(node, (list, tuple)):
            for x in node:
                _visit(x)

    for s in stmts:
        _visit(s)
    return counts


def to_ast_json(
    source: str,
    *,
    compact: bool = False,
    include_stats: bool = False,
) -> str:
    stmts = Parser(tokenize(source)).parse()
    ast_data = [_ast_to_dict(s) for s in stmts]
    payload: Any = {"stats": _ast_stats(stmts), "ast": ast_data} if include_stats else ast_data
    if compact:
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=2)


# ---------- 3. AST -> Async Python ----------
class PythonTranspiler:
    def __init__(
        self,
        *,
        source_name: str | None = None,
        plugin_dirs: Iterable[str | Path] | None = None,
        standalone: bool = True,
    ) -> None:
        self.source_name = source_name
        self.plugin_dirs = [str(Path(d)) for d in plugin_dirs] if plugin_dirs else []
        self.standalone = standalone
        self._fn_counter = 0
        self._tmp_counter = 0
        self._used_idents: set[str] = set()
        self._hoisted_stack: list[list[str]] = [[]]
        self._scope_stack: list[set[str]] = []

    def _next_fn(self) -> str:
        while True:
            self._fn_counter += 1
            candidate = f"_lun_fn_{self._fn_counter}"
            if candidate not in self._used_idents:
                self._used_idents.add(candidate)
                return candidate

    def _next_tmp(self) -> str:
        while True:
            self._tmp_counter += 1
            candidate = f"_lun_tmp_{self._tmp_counter}"
            if candidate not in self._used_idents:
                self._used_idents.add(candidate)
                return candidate

    def _prepare_params(
        self, params: list[Param]
    ) -> tuple[str, list[tuple[str, Any]], list[str]]:
        """Build safe Python parameter list, deferring dynamic/mutable defaults into body."""
        parts: list[str] = []
        deferred_defaults: list[tuple[str, Any]] = []
        required_after_default: list[str] = []
        seen_default = False

        for p in params:
            pname = _py_ident(p.name)
            if p.default is not None:
                seen_default = True
                if _is_safe_immutable_literal(p.default):
                    parts.append(f"{pname}={repr(p.default.value)}")
                else:
                    parts.append(f"{pname}=_LUN_MISSING")
                    deferred_defaults.append((p.name, p.default))
            elif seen_default:
                # Keep Python signature valid if a required param follows an optional param
                parts.append(f"{pname}=_LUN_MISSING")
                required_after_default.append(p.name)
            else:
                parts.append(pname)

        return ", ".join(parts), deferred_defaults, required_after_default

    def _emit_fn_body(
        self,
        params: list[Param],
        body: list[Any],
        indent: int,
        deferred_defaults: list[tuple[str, Any]],
        required_after_default: list[str],
    ) -> list[str]:
        declared, assigned, _consts = _collect_scope_info(body)
        declared.update(p.name for p in params)
        outer_vars: set[str] = set()
        for scope in self._scope_stack:
            outer_vars.update(scope)

        nonlocals = sorted((assigned - declared) & outer_vars)
        lines: list[str] = []
        pad = "    " * indent
        if nonlocals:
            names = ", ".join(_py_ident(n) for n in nonlocals)
            lines.append(f"{pad}nonlocal {names}")

        # Emit deferred default evaluations inside the async body so await/mutable defaults work
        for raw_name in required_after_default:
            pname = _py_ident(raw_name)
            lines.append(f"{pad}if {pname} is _LUN_MISSING:")
            lines.append(
                f"{pad}    raise LunRuntimeError({f'Missing required argument: {raw_name}'!r}, 'TypeError')"
            )

        for raw_name, default_node in deferred_defaults:
            pname = _py_ident(raw_name)
            self._hoisted_stack.append([])
            expr_code = self._expr(default_node)
            hoisted = self._hoisted_stack.pop()
            lines.append(f"{pad}if {pname} is _LUN_MISSING:")
            for fn_code in hoisted:
                lines.extend(self._indent_lines(fn_code, indent + 1))
            lines.append(f"{pad}    {pname} = {expr_code}")

        self._scope_stack.append(declared)
        try:
            body_lines = self._block(body, indent=indent)
        finally:
            self._scope_stack.pop()

        if len(body_lines) == 1 and body_lines[0].strip() == "pass" and lines:
            return lines
        lines.extend(body_lines)
        return lines

    def _format_template(self, parts: list[tuple[str, Any]]) -> str:
        if not parts:
            return "''"
        if len(parts) == 1 and parts[0][0] == "str":
            return repr(parts[0][1])

        rendered: list[tuple[str, str]] = []
        can_fstring = True
        for kind, val in parts:
            if kind == "str":
                rendered.append(("str", val))
            else:
                expr_code = self._expr(val)
                # Fall back to "".join(...) if expr contains chars unsafe in Python <3.12 f-strings
                if any(ch in expr_code for ch in ('"', "\\", "\n", "\r", "{", "}")):
                    can_fstring = False
                rendered.append(("expr", expr_code))

        if can_fstring:
            chunks: list[str] = []
            for kind, val in rendered:
                if kind == "str":
                    escaped = (
                        val.replace("\\", "\\\\")
                        .replace('"', '\\"')
                        .replace("\n", "\\n")
                        .replace("\r", "\\r")
                        .replace("\t", "\\t")
                        .replace("{", "{{")
                        .replace("}", "}}")
                    )
                    chunks.append(escaped)
                else:
                    chunks.append(f"{{lun_to_str({val})}}")
            return 'f"' + "".join(chunks) + '"'

        join_parts = [
            repr(val) if kind == "str" else f"lun_to_str({val})"
            for kind, val in rendered
        ]
        return '"".join([' + ", ".join(join_parts) + "])"

    def _expr(self, node: Any) -> str:
        if isinstance(node, CallArg):
            return self._expr(node.value)
        if isinstance(node, Literal):
            return repr(node.value)
        if isinstance(node, Var):
            return _py_ident(node.name)
        if isinstance(node, TemplateExpr):
            return self._format_template(node.parts)
        if isinstance(node, ListLiteral):
            return "[" + ", ".join(self._expr(e) for e in node.elements) + "]"
        if isinstance(node, DictLiteral):
            entries = [
                f"{k!r}: {self._expr(v)}" if isinstance(k, str) else f"{self._expr(k)}: {self._expr(v)}"
                for k, v in node.entries
            ]
            return "{" + ", ".join(entries) + "}"
        if isinstance(node, Member):
            return f"_lun_get({self._expr(node.obj)}, {node.name!r})"
        if isinstance(node, Index):
            return f"_lun_index({self._expr(node.obj)}, {self._expr(node.key)})"
        if isinstance(node, Unary):
            op = "not " if node.op == "not" else "-"
            return f"({op}{self._expr(node.operand)})"
        if isinstance(node, Binary):
            if node.op == "+":
                return f"_lun_add({self._expr(node.left)}, {self._expr(node.right)})"
            if node.op == "??":
                tmp = self._next_tmp()
                left_code = self._expr(node.left)
                right_code = self._expr(node.right)
                # Python evaluates ternary condition BEFORE either branch
                return f"({right_code} if ({tmp} := {left_code}) is None else {tmp})"
            if node.op not in _BIN_PREC:
                raise TranspileError(f"Unsupported binary operator: {node.op!r}")
            return f"({self._expr(node.left)} {node.op} {self._expr(node.right)})"
        if isinstance(node, FnExpr):
            name = self._next_fn()
            params_src, deferred, req_after = self._prepare_params(node.params)
            param_names = ", ".join(repr(p.name) for p in node.params)
            body_lines = self._emit_fn_body(node.params, node.body, 1, deferred, req_after)
            code = "\n".join([
                f"@_lun_params({param_names})",
                f"async def {name}({params_src}):",
                *body_lines,
            ])
            self._hoisted_stack[-1].append(code)
            return name
        if isinstance(node, Call):
            if isinstance(node.callee, Member):
                obj = self._expr(node.callee.obj)
                args = ", ".join(
                    f"{_py_ident(arg.name)}={self._expr(arg.value)}"
                    if arg.name is not None
                    else self._expr(arg.value)
                    for arg in node.args
                )
                if args:
                    return f"(await _lun_call_method({obj}, {node.callee.name!r}, {args}))"
                return f"(await _lun_call_method({obj}, {node.callee.name!r}))"
            callee = self._expr(node.callee)
            args = ", ".join(
                f"{_py_ident(arg.name)}={self._expr(arg.value)}"
                if arg.name is not None
                else self._expr(arg.value)
                for arg in node.args
            )
            if args:
                return f"(await _lun_call({callee}, {args}))"
            return f"(await _lun_call({callee}))"
        raise TranspileError(f"Unsupported expression node: {node!r}")

    def _indent_lines(self, text: str, indent: int) -> list[str]:
        pad = "    " * indent
        return [pad + line if line else "" for line in text.splitlines()]

    def _block(self, stmts: list[Any], indent: int) -> list[str]:
        lines: list[str] = []
        for s in stmts:
            lines.extend(self._stmt(s, indent))
        if not lines:
            lines.append("    " * indent + "pass")
        return lines

    def _emit_if(self, node: If, indent: int) -> list[str]:
        pad = "    " * indent
        lines = [f"{pad}if {self._expr(node.cond)}:"]
        lines.extend(self._block(node.then_body, indent + 1))

        cur_else = node.else_body
        while len(cur_else) == 1 and isinstance(cur_else[0], If):
            nxt = cur_else[0]
            if _contains_fn_expr(nxt.cond):
                lines.append(f"{pad}else:")
                lines.extend(self._stmt(nxt, indent + 1))
                return lines
            lines.append(f"{pad}elif {self._expr(nxt.cond)}:")
            lines.extend(self._block(nxt.then_body, indent + 1))
            cur_else = nxt.else_body

        if cur_else:
            lines.append(f"{pad}else:")
            lines.extend(self._block(cur_else, indent + 1))
        return lines

    def _stmt(self, node: Any, indent: int) -> list[str]:
        pad = "    " * indent
        self._hoisted_stack.append([])
        main_lines: list[str] = []

        if isinstance(node, Use):
            if node.is_file:
                bind = _py_ident(node.alias or _safe_mod_ident(node.module, is_file=True))
                main_lines.append(f"{pad}{bind} = await _interp._load_lun_file_module({node.module!r})")
            else:
                default_bind = (
                    _safe_mod_ident(node.module, is_file=False)
                    if not _IDENT_RE.match(node.module)
                    else node.module
                )
                bind = _py_ident(node.alias or default_bind)
                main_lines.append(f"{pad}{bind} = await _lun_use_module({node.module!r})")
        elif isinstance(node, Let):
            main_lines.append(f"{pad}{_py_ident(node.name)} = {self._expr(node.expr)}")
        elif isinstance(node, AssignTarget):
            rhs = self._expr(node.expr)
            if isinstance(node.target, Var):
                main_lines.append(f"{pad}{_py_ident(node.target.name)} = {rhs}")
            elif isinstance(node.target, Member):
                main_lines.append(f"{pad}_lun_set({self._expr(node.target.obj)}, {node.target.name!r}, {rhs})")
            elif isinstance(node.target, Index):
                main_lines.append(f"{pad}_lun_set_item({self._expr(node.target.obj)}, {self._expr(node.target.key)}, {rhs})")
            else:
                raise TranspileError(f"Unsupported assignment target: {node.target!r}")
        elif isinstance(node, CompoundAssign):
            rhs = self._expr(node.expr)
            if isinstance(node.target, Var):
                name = _py_ident(node.target.name)
                if node.op == "+":
                    main_lines.append(f"{pad}{name} = _lun_add({name}, {rhs})")
                else:
                    main_lines.append(f"{pad}{name} = _lun_binop({node.op!r}, {name}, {rhs})")
            elif isinstance(node.target, Member):
                obj = self._expr(node.target.obj)
                main_lines.append(f"{pad}_lun_compound_attr({obj}, {node.target.name!r}, {node.op!r}, {rhs})")
            elif isinstance(node.target, Index):
                obj = self._expr(node.target.obj)
                key = self._expr(node.target.key)
                main_lines.append(f"{pad}_lun_compound_item({obj}, {key}, {node.op!r}, {rhs})")
            else:
                raise TranspileError(f"Unsupported compound assignment target: {node.target!r}")
        elif isinstance(node, FnDef):
            params_src, deferred, req_after = self._prepare_params(node.params)
            param_names = ", ".join(repr(p.name) for p in node.params)
            main_lines.append(f"{pad}@_lun_params({param_names})")
            main_lines.append(f"{pad}async def {_py_ident(node.name)}({params_src}):")
            main_lines.extend(self._emit_fn_body(node.params, node.body, indent + 1, deferred, req_after))
        elif isinstance(node, On):
            h_name = self._next_fn()
            spec = ", ".join(self._expr(a) for a in node.spec_args)
            params_src, deferred, req_after = self._prepare_params(node.params)
            param_names = ", ".join(repr(p.name) for p in node.params)
            main_lines.append(f"{pad}@_lun_params({param_names})")
            main_lines.append(f"{pad}async def {h_name}({params_src}):")
            main_lines.extend(self._emit_fn_body(node.params, node.body, indent + 1, deferred, req_after))
            target_code = _py_ident(node.target) if isinstance(node.target, str) else self._expr(node.target)
            main_lines.append(f"{pad}{target_code}.register_event({node.event!r}, {h_name}, [{spec}])")
        elif isinstance(node, Return):
            val = self._expr(node.expr) if node.expr is not None else "None"
            main_lines.append(f"{pad}return {val}")
        elif isinstance(node, Break):
            main_lines.append(f"{pad}break")
        elif isinstance(node, Continue):
            main_lines.append(f"{pad}continue")
        elif isinstance(node, Throw):
            main_lines.append(f"{pad}raise LunRuntimeError(lun_to_str({self._expr(node.expr)}), 'UserError')")
        elif isinstance(node, TryCatch):
            main_lines.append(f"{pad}try:")
            main_lines.extend(self._block(node.try_body, indent + 1))
            if node.err_name:
                err_id = _py_ident(node.err_name)
                main_lines.append(f"{pad}except _b_Exception as _lun_exc:")
                main_lines.append(
                    f"{pad}    {err_id} = _lun_exc if _b_isinstance(_lun_exc, LunRuntimeError) "
                    f"else LunRuntimeError(_b_str(_lun_exc), _b_type(_lun_exc).__name__)"
                )
            else:
                main_lines.append(f"{pad}except _b_Exception:")
            main_lines.extend(self._block(node.catch_body, indent + 1))
        elif isinstance(node, If):
            main_lines.extend(self._emit_if(node, indent))
        elif isinstance(node, While):
            main_lines.append(f"{pad}while {self._expr(node.cond)}:")
            main_lines.extend(self._block(node.body, indent + 1))
        elif isinstance(node, ForIn):
            lhs = ", ".join(_py_ident(n) for n in node.var_names)
            it = self._expr(node.iterable)
            # Evaluate iterable strictly once via helper functions
            if len(node.var_names) == 2:
                it = f"_lun_iter_pairs({it})"
            else:
                it = f"_lun_iter({it})"
            main_lines.append(f"{pad}for {lhs} in {it}:")
            main_lines.extend(self._block(node.body, indent + 1))
        elif isinstance(node, ExprStmt):
            main_lines.append(f"{pad}{self._expr(node.expr)}")
        else:
            raise TranspileError(f"Unsupported statement node: {node!r}")

        hoisted = self._hoisted_stack.pop()
        out: list[str] = []
        for fn_code in hoisted:
            out.extend(self._indent_lines(fn_code, indent))
        out.extend(main_lines)
        return out

    def transpile(self, stmts: list[Any]) -> str:
        self._fn_counter = 0
        self._tmp_counter = 0
        self._used_idents = _collect_all_idents(stmts)
        self._hoisted_stack = [[]]

        banner = (
            f"# Auto-generated from {self.source_name} by lun transpiler"
            if self.source_name
            else "# Auto-generated by lun transpiler"
        )
        header = [
            banner,
            "import asyncio",
            "import builtins",
            "import inspect",
            "import keyword as _lun_kw",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "from lun.core import Interpreter, LunFunction, LunRuntimeError, lun_to_str",
        ]
        if self.plugin_dirs:
            header.append("from lun.plugin import load_plugins_into as _lun_load_plugins")

        header.extend([
            "",
            "# Snapshot Python builtins so user identifiers cannot corrupt runtime helpers",
            "_b_dict = builtins.dict",
            "_b_list = builtins.list",
            "_b_str = builtins.str",
            "_b_len = builtins.len",
            "_b_isinstance = builtins.isinstance",
            "_b_getattr = builtins.getattr",
            "_b_setattr = builtins.setattr",
            "_b_callable = builtins.callable",
            "_b_type = builtins.type",
            "_b_print = builtins.print",
            "_b_range = builtins.range",
            "_b_enumerate = builtins.enumerate",
            "_b_iter = builtins.iter",
            "_b_float = builtins.float",
            "_b_Exception = builtins.Exception",
            "_LUN_MISSING = builtins.object()",
            "_LUN_RESERVED = builtins.frozenset({",
            "    'asyncio', 'builtins', 'inspect', 'Path', 'SimpleNamespace',",
            "    'Interpreter', 'LunRuntimeError', 'lun_to_str', '_interp',",
            "    '_LUN_MISSING', '_LUN_RESERVED', '_lun_kw', 'main',",
            "})",
            "",
            "_base_dir = Path(__file__).resolve().parent if '__file__' in globals() else Path.cwd()",
            "_interp = Interpreter(base_dir=_base_dir)",
        ])
        if self.plugin_dirs:
            header.append(f"_lun_load_plugins(_interp, plugin_dirs={self.plugin_dirs!r})")

        header.extend([
            "",
            "# Export all Lun globals first, then lock Lun-compatible stdlib wrappers",
            "for _lun_gk, _lun_gv in _interp.globals.items():",
            "    if (",
            "        _lun_gk.isidentifier()",
            "        and not _lun_kw.iskeyword(_lun_gk)",
            "        and _lun_gk not in _LUN_RESERVED",
            "        and not _lun_gk.startswith(('_lun_', '_b_'))",
            "    ):",
            "        globals()[_lun_gk] = _lun_gv",
            "",
            "str = lun_to_str",
            "range = lambda *a: _b_list(_b_range(*a))",
            "sleep = lambda s: asyncio.sleep(_b_float(s))",
            "print = lambda *a: _b_print(*(lun_to_str(x) for x in a))",
            "",
            "def _lun_params(*names):",
            "    def _decorate(fn):",
            "        fn.params = [SimpleNamespace(name=n) for n in names]",
            "        return fn",
            "    return _decorate",
            "",
            "async def _lun_use_module(name):",
            "    return await _interp.use_module(name)",
            "",
            "def _lun_add(l, r):",
            "    return f'{lun_to_str(l)}{lun_to_str(r)}' if _b_isinstance(l, _b_str) or _b_isinstance(r, _b_str) else l + r",
            "",
            "def _lun_binop(op, l, r):",
            "    if op == '+': return _lun_add(l, r)",
            "    if op == '-': return l - r",
            "    if op == '*': return l * r",
            "    if op == '/': return l / r",
            "    if op == '//': return l // r",
            "    if op == '%': return l % r",
            "    if op == '**': return l ** r",
            "    raise LunRuntimeError(f'Unknown compound operator: {op}', 'SyntaxError')",
            "",
            "def _lun_get(obj, name):",
            "    if obj is None:",
            "        raise LunRuntimeError(f\"Cannot read property '{name}' of null\", 'TypeError')",
            "    if _b_isinstance(obj, (_b_list, _b_str)) and name == 'length':",
            "        return _b_len(obj)",
            "    if _b_isinstance(obj, _b_dict):",
            "        if name in obj:",
            "            return obj[name]",
            "        if name == 'length':",
            "            return _b_len(obj)",
            "        return None",
            "    return _b_getattr(obj, name)",
            "",
            "def _lun_set(obj, name, value):",
            "    if obj is None:",
            "        raise LunRuntimeError(f\"Cannot set property '{name}' on null\", 'TypeError')",
            "    if _b_isinstance(obj, _b_dict):",
            "        obj[name] = value",
            "    else:",
            "        _b_setattr(obj, name, value)",
            "",
            "def _lun_index(obj, key):",
            "    if obj is None:",
            "        raise LunRuntimeError('Cannot index into null', 'TypeError')",
            "    return obj.get(key) if _b_isinstance(obj, _b_dict) else obj[key]",
            "",
            "def _lun_set_item(obj, key, value):",
            "    if obj is None:",
            "        raise LunRuntimeError('Cannot assign index on null', 'TypeError')",
            "    obj[key] = value",
            "",
            "def _lun_iter(obj):",
            "    if obj is None:",
            "        raise LunRuntimeError('Cannot iterate over null', 'TypeError')",
            "    try:",
            "        _b_iter(obj)",
            "    except _b_Exception as exc:",
            "        raise LunRuntimeError(f'Cannot iterate over {_b_type(obj).__name__}: {exc}', 'TypeError')",
            "    return obj",
            "",
            "def _lun_iter_pairs(obj):",
            "    if obj is None:",
            "        raise LunRuntimeError('Cannot iterate over null', 'TypeError')",
            "    if _b_isinstance(obj, _b_dict):",
            "        return obj.items()",
            "    try:",
            "        return _b_enumerate(obj)",
            "    except _b_Exception as exc:",
            "        raise LunRuntimeError(f'Cannot iterate over {_b_type(obj).__name__}: {exc}', 'TypeError')",
            "",
            "def _lun_compound_attr(obj, name, op, rhs):",
            "    _lun_set(obj, name, _lun_binop(op, _lun_get(obj, name), rhs))",
            "",
            "def _lun_compound_item(obj, key, op, rhs):",
            "    _lun_set_item(obj, key, _lun_binop(op, _lun_index(obj, key), rhs))",
            "",
            "async def _lun_call(fn, *args, **kwargs):",
            "    if isinstance(fn, LunFunction):",
            "        return await fn.call(_interp, _b_list(args), kwargs)",
            "    if not _b_callable(fn):",
            "        raise LunRuntimeError(f'Cannot call non-callable value of type {_b_type(fn).__name__}', 'TypeError')",
            "    try:",
            "        bound = inspect.signature(fn).bind(*args, **kwargs)",
            "    except (TypeError, ValueError) as exc:",
            "        raise LunRuntimeError(f'Invalid arguments: {exc}', 'ArgumentError') from exc",
            "    res = fn(*bound.args, **bound.kwargs)",
            "    return await res if inspect.isawaitable(res) else res",
            "",
            "async def _lun_call_method(obj, name, *args, **kwargs):",
            "    if obj is None:",
            "        raise LunRuntimeError(f\"Cannot call method '{name}' on null\", 'TypeError')",
            "    if _b_isinstance(obj, (_b_list, _b_str)):",
            "        return await _interp._eval_builtin_method(obj, name, _b_list(args), kwargs)",
            "    if _b_isinstance(obj, _b_dict):",
            "        if name in obj and (_b_callable(obj[name]) or isinstance(obj[name], LunFunction)):",
            "            return await _lun_call(obj[name], *args, **kwargs)",
            "        return await _interp._eval_builtin_method(obj, name, _b_list(args), kwargs)",
            "    return await _lun_call(_b_getattr(obj, name), *args, **kwargs)",
            "",
            "async def main(attached_bot=None):",
            "    if attached_bot is not None:",
            "        _interp._attached_discord_bot = attached_bot",
        ])

        main_declared, main_assigned, _main_consts = _collect_scope_info(stmts)
        self._scope_stack = [main_declared | main_assigned]
        body = self._block(stmts, indent=1)
        footer: list[str] = []
        if self.standalone:
            footer = [
                "",
                "if __name__ == '__main__':",
                "    asyncio.run(main())",
            ]
        return "\n".join(header + body + footer) + "\n"


def _verify_python_syntax(code: str, filename: str) -> None:
    try:
        builtins.compile(code, filename, "exec")
    except SyntaxError as exc:
        lines = code.splitlines()
        line_no = exc.lineno or 0
        snippet = lines[line_no - 1] if 1 <= line_no <= len(lines) else ""
        raise TranspileError(
            f"Generated Python failed syntax check at {filename}:{line_no}: {exc.msg}\n  {snippet}"
        ) from exc


def to_python(
    source: str,
    *,
    source_name: str | None = None,
    verify: bool = True,
    strict_const: bool = False,
    plugin_dirs: Iterable[str | Path] | None = None,
    standalone: bool = True,
) -> str:
    stmts = Parser(tokenize(source)).parse()
    if strict_const:
        errors = [
            d for d in analyze_ast(stmts, source_name=source_name or "<input>")
            if d.severity == "error" and d.kind == "const_reassign"
        ]
        if errors:
            raise TranspileError("\n".join(f"[{d.scope}] {d.message}" for d in errors))

    code = PythonTranspiler(
        source_name=source_name,
        plugin_dirs=plugin_dirs,
        standalone=standalone,
    ).transpile(stmts)
    if verify:
        _verify_python_syntax(code, source_name or "<lun_transpiled>")
    return code


def transpile_file(
    src_path: str | Path,
    dst_path: str | Path | None = None,
    *,
    verify: bool = True,
    strict_const: bool = False,
    plugin_dirs: Iterable[str | Path] | None = None,
    standalone: bool = True,
) -> Path:
    """Transpile a `.lun` file into an async Python `.py` file."""
    src = Path(src_path).expanduser().resolve()
    dst = Path(dst_path).expanduser().resolve() if dst_path else src.with_suffix(".py")
    source = src.read_text(encoding="utf-8")
    py_code = to_python(
        source,
        source_name=src.name,
        verify=verify,
        strict_const=strict_const,
        plugin_dirs=plugin_dirs,
        standalone=standalone,
    )
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_text(py_code, encoding="utf-8")
    return dst


# ---------- 4. AST -> Formatted .lun ----------
def _escape_template_text(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("`", "\\`")
        .replace("${", "\\${")
        .replace("\r", "\\r")
    )


def _format_dict_key(key: Any) -> str:
    if isinstance(key, str):
        if _IDENT_RE.match(key):
            return key
        return json.dumps(key, ensure_ascii=False)
    return str(key)


class LunFormatter:
    WRAP_WIDTH = 72

    def _params(self, params: list[Param], indent: int = 0) -> str:
        return ", ".join(
            f"{p.name} = {self._expr(p.default, indent)}" if p.default is not None else p.name
            for p in params
        )

    def _wrap_atom(self, node: Any, indent: int) -> str:
        text = self._expr(node, indent)
        if isinstance(node, (Binary, Unary, FnExpr)):
            return f"({text})"
        return text

    def _format_block(self, stmts: list[Any], indent: int) -> str:
        if not stmts:
            return "{}"
        pad = "    " * indent
        inner = "\n".join(self._stmt(s, indent + 1) for s in stmts)
        return f"{{\n{inner}\n{pad}}}"

    def _format_list(self, node: ListLiteral, indent: int) -> str:
        if not node.elements:
            return "[]"
        inline_items = [self._expr(e, indent) for e in node.elements]
        inline = "[" + ", ".join(inline_items) + "]"
        if len(inline) <= self.WRAP_WIDTH and all("\n" not in s for s in inline_items):
            return inline
        pad_inner = "    " * (indent + 1)
        pad_outer = "    " * indent
        items = [f"{pad_inner}{self._expr(e, indent + 1)}" for e in node.elements]
        return "[\n" + ",\n".join(items) + f"\n{pad_outer}]"

    def _format_dict(self, node: DictLiteral, indent: int) -> str:
        if not node.entries:
            return "{}"
        inline_pairs = [
            f"{_format_dict_key(k) if isinstance(k, str) else f'[{self._expr(k, indent)}]'}: {self._expr(v, indent)}"
            for k, v in node.entries
        ]
        inline = "{ " + ", ".join(inline_pairs) + " }"
        if len(inline) <= self.WRAP_WIDTH and all("\n" not in s for s in inline_pairs):
            return inline
        pad_inner = "    " * (indent + 1)
        pad_outer = "    " * indent
        pairs = [
            f"{pad_inner}{_format_dict_key(k) if isinstance(k, str) else f'[{self._expr(k, indent + 1)}]'}: {self._expr(v, indent + 1)}"
            for k, v in node.entries
        ]
        return "{\n" + ",\n".join(pairs) + f"\n{pad_outer}}}"

    def _expr(self, node: Any, indent: int = 0) -> str:
        if isinstance(node, CallArg):
            return self._expr(node.value, indent)
        if isinstance(node, Literal):
            if node.value is None:
                return "null"
            if isinstance(node.value, bool):
                return "true" if node.value else "false"
            if isinstance(node.value, str):
                return json.dumps(node.value, ensure_ascii=False)
            return str(node.value)
        if isinstance(node, TemplateExpr):
            out = "".join(
                _escape_template_text(v) if k == "str" else f"${{{self._expr(v, indent)}}}"
                for k, v in node.parts
            )
            return f"`{out}`"
        if isinstance(node, ListLiteral):
            return self._format_list(node, indent)
        if isinstance(node, DictLiteral):
            return self._format_dict(node, indent)
        if isinstance(node, Var):
            return node.name
        if isinstance(node, Member):
            return f"{self._wrap_atom(node.obj, indent)}.{node.name}"
        if isinstance(node, Index):
            return f"{self._wrap_atom(node.obj, indent)}[{self._expr(node.key, indent)}]"
        if isinstance(node, Unary):
            operand = self._expr(node.operand, indent)
            if isinstance(node.operand, (Binary, Unary, FnExpr)):
                operand = f"({operand})"
            return f"not {operand}" if node.op == "not" else f"-{operand}"
        if isinstance(node, Binary):
            my_prec = _BIN_PREC.get(node.op, 0)
            right_assoc = node.op in _RIGHT_ASSOC_OPS
            left = self._expr(node.left, indent)
            if isinstance(node.left, FnExpr) or (
                isinstance(node.left, Binary)
                and (
                    _BIN_PREC.get(node.left.op, 0) <= my_prec
                    if right_assoc
                    else _BIN_PREC.get(node.left.op, 0) < my_prec
                )
            ):
                left = f"({left})"
            right = self._expr(node.right, indent)
            if isinstance(node.right, FnExpr) or (
                isinstance(node.right, Binary)
                and (
                    _BIN_PREC.get(node.right.op, 0) < my_prec
                    if right_assoc
                    else _BIN_PREC.get(node.right.op, 0) <= my_prec
                )
            ):
                right = f"({right})"
            return f"{left} {node.op} {right}"
        if isinstance(node, Call):
            callee = self._wrap_atom(node.callee, indent)
            args = ", ".join(
                f"{arg.name} = {self._expr(arg.value, indent)}"
                if arg.name is not None
                else self._expr(arg.value, indent)
                for arg in node.args
            )
            return f"{callee}({args})"
        if isinstance(node, FnExpr):
            params = self._params(node.params, indent)
            if not node.body:
                return f"fn({params}) {{}}"
            if len(node.body) == 1 and not isinstance(node.body[0], (If, While, ForIn, TryCatch, FnDef, On)):
                single = self._stmt(node.body[0], 0).strip()
                if "\n" not in single and len(single) + len(params) <= 50:
                    return f"fn({params}) {{ {single} }}"
            return f"fn({params}) {self._format_block(node.body, indent)}"
        raise TranspileError(f"Unsupported expression node in formatter: {node!r}")

    def _stmt_if(self, node: If, indent: int) -> str:
        pad = "    " * indent
        out = f"{pad}if ({self._expr(node.cond, indent)}) {self._format_block(node.then_body, indent)}"
        cur_else = node.else_body
        while len(cur_else) == 1 and isinstance(cur_else[0], If):
            nxt = cur_else[0]
            out += f" else if ({self._expr(nxt.cond, indent)}) {self._format_block(nxt.then_body, indent)}"
            cur_else = nxt.else_body
        if cur_else:
            out += f" else {self._format_block(cur_else, indent)}"
        return out

    def _stmt(self, node: Any, indent: int) -> str:
        pad = "    " * indent
        if isinstance(node, Use):
            target = json.dumps(node.module, ensure_ascii=False) if node.is_file else node.module
            alias = f" as {node.alias}" if node.alias else ""
            return f"{pad}use {target}{alias}"
        if isinstance(node, Let):
            kw = "const" if getattr(node, "is_const", False) else "let"
            return f"{pad}{kw} {node.name} = {self._expr(node.expr, indent)}"
        if isinstance(node, AssignTarget):
            return f"{pad}{self._expr(node.target, indent)} = {self._expr(node.expr, indent)}"
        if isinstance(node, CompoundAssign):
            return f"{pad}{self._expr(node.target, indent)} {node.op}= {self._expr(node.expr, indent)}"
        if isinstance(node, Return):
            return f"{pad}return {self._expr(node.expr, indent)}" if node.expr is not None else f"{pad}return"
        if isinstance(node, Break):
            return f"{pad}break"
        if isinstance(node, Continue):
            return f"{pad}continue"
        if isinstance(node, Throw):
            return f"{pad}throw {self._expr(node.expr, indent)}"
        if isinstance(node, ExprStmt):
            return f"{pad}{self._expr(node.expr, indent)}"
        if isinstance(node, FnDef):
            return f"{pad}fn {node.name}({self._params(node.params, indent)}) {self._format_block(node.body, indent)}"
        if isinstance(node, On):
            spec = f"({', '.join(self._expr(a, indent) for a in node.spec_args)}) " if node.spec_args else ""
            target = node.target if isinstance(node.target, str) else self._expr(node.target, indent)
            return f"{pad}on {target}.{node.event}{spec}({self._params(node.params, indent)}) {self._format_block(node.body, indent)}"
        if isinstance(node, If):
            return self._stmt_if(node, indent)
        if isinstance(node, While):
            return f"{pad}while ({self._expr(node.cond, indent)}) {self._format_block(node.body, indent)}"
        if isinstance(node, ForIn):
            return f"{pad}for {', '.join(node.var_names)} in {self._expr(node.iterable, indent)} {self._format_block(node.body, indent)}"
        if isinstance(node, TryCatch):
            err = f" ({node.err_name})" if node.err_name else ""
            return f"{pad}try {self._format_block(node.try_body, indent)} catch{err} {self._format_block(node.catch_body, indent)}"
        raise TranspileError(f"Unsupported statement node in formatter: {node!r}")

    def format_source(self, source: str, *, verify: bool = True) -> str:
        stmts = Parser(tokenize(source)).parse()
        if not stmts:
            return ""
        formatted = "\n".join(self._stmt(s, 0) for s in stmts) + "\n"
        if verify:
            # Confirm formatted output re-parses cleanly before returning/writing
            Parser(tokenize(formatted)).parse()
        return formatted


def to_pretty_lun(source: str, *, verify: bool = True) -> str:
    return LunFormatter().format_source(source, verify=verify)


def format_file(path: str | Path, *, write: bool = False, verify: bool = True) -> str:
    """Format a `.lun` file, optionally writing changes back in place."""
    target = Path(path).expanduser().resolve()
    original = target.read_text(encoding="utf-8")
    formatted = to_pretty_lun(original, verify=verify)
    if write and formatted != original:
        target.write_text(formatted, encoding="utf-8")
    return formatted
