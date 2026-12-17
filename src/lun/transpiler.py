from __future__ import annotations

import dataclasses
import json
import keyword
import re
from pathlib import Path
from typing import Any

from .core import (
    AssignTarget,
    Binary,
    Break,
    Call,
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
_BIN_PREC: dict[str, int] = {
    "or": 1,
    "and": 2,
    "==": 3,
    "!=": 3,
    "<": 4,
    ">": 4,
    "<=": 4,
    ">=": 4,
    "in": 4,
    "+": 5,
    "-": 5,
    "*": 6,
    "/": 6,
    "%": 6,
}


def _safe_mod_ident(module_path: str) -> str:
    stem = Path(module_path.replace("\\", "/")).stem
    cleaned = re.sub(r"\W+", "_", stem).strip("_")
    if not cleaned or cleaned[0].isdigit():
        cleaned = f"mod_{cleaned}"
    return cleaned


def _py_ident(name: str) -> str:
    return f"{name}_" if keyword.iskeyword(name) else name


def _collect_scope_info(stmts: list[Any]) -> tuple[set[str], set[str]]:
    """Collect (declared_vars, assigned_vars) directly in the current function scope."""
    declared: set[str] = set()
    assigned: set[str] = set()

    def _walk(nodes: list[Any]) -> None:
        for node in nodes:
            if isinstance(node, Use):
                bind = node.alias or (_safe_mod_ident(node.module) if node.is_file else node.module)
                declared.add(bind)
            elif isinstance(node, Let):
                declared.add(node.name)
            elif isinstance(node, FnDef):
                declared.add(node.name)
            elif isinstance(node, On):
                continue
            elif isinstance(node, AssignTarget):
                if isinstance(node.target, Var):
                    assigned.add(node.target.name)
            elif isinstance(node, CompoundAssign):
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
    return declared, assigned


def _contains_fn_expr(node: Any) -> bool:
    if isinstance(node, FnExpr):
        return True
    if isinstance(node, TemplateExpr):
        return any(_contains_fn_expr(v) for k, v in node.parts if k == "expr")
    if isinstance(node, ListLiteral):
        return any(_contains_fn_expr(e) for e in node.elements)
    if isinstance(node, DictLiteral):
        return any(_contains_fn_expr(v) for _, v in node.entries)
    if isinstance(node, Member):
        return _contains_fn_expr(node.obj)
    if isinstance(node, Index):
        return _contains_fn_expr(node.obj) or _contains_fn_expr(node.key)
    if isinstance(node, Unary):
        return _contains_fn_expr(node.operand)
    if isinstance(node, Binary):
        return _contains_fn_expr(node.left) or _contains_fn_expr(node.right)
    if isinstance(node, Call):
        return _contains_fn_expr(node.callee) or any(_contains_fn_expr(a) for a in node.args)
    return False


# ---------- 1. AST -> JSON ----------
def _ast_to_dict(node: Any) -> Any:
    if dataclasses.is_dataclass(node) and not isinstance(node, type):
        data: dict[str, Any] = {"_type": type(node).__name__}
        for f in dataclasses.fields(node):
            data[f.name] = _ast_to_dict(getattr(node, f.name))
        return data
    if isinstance(node, (list, tuple)):
        return [_ast_to_dict(x) for x in node]
    return node


def to_ast_json(source: str) -> str:
    stmts = Parser(tokenize(source)).parse()
    return json.dumps([_ast_to_dict(s) for s in stmts], ensure_ascii=False, indent=2)


# ---------- 2. AST -> Async Python ----------
class PythonTranspiler:
    def __init__(self) -> None:
        self._fn_counter = 0
        self._hoisted_stack: list[list[str]] = [[]]
        self._scope_stack: list[set[str]] = []

    def _next_fn(self) -> str:
        self._fn_counter += 1
        return f"_lun_fn_{self._fn_counter}"

    def _emit_params(self, params: list[Param]) -> str:
        parts: list[str] = []
        for p in params:
            pname = _py_ident(p.name)
            if p.default is not None:
                parts.append(f"{pname}={self._expr(p.default)}")
            else:
                parts.append(pname)
        return ", ".join(parts)

    def _emit_fn_body(self, params: list[Param], body: list[Any], indent: int) -> list[str]:
        declared, assigned = _collect_scope_info(body)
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
        rendered: list[tuple[str, str]] = []
        can_fstring = True
        for kind, val in parts:
            if kind == "str":
                rendered.append(("str", val))
            else:
                expr_code = self._expr(val)
                # Fall back to "".join(...) if expr contains chars unsafe in older f-strings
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
        if isinstance(node, Literal):
            return repr(node.value)
        if isinstance(node, Var):
            return _py_ident(node.name)
        if isinstance(node, TemplateExpr):
            return self._format_template(node.parts)
        if isinstance(node, ListLiteral):
            return "[" + ", ".join(self._expr(e) for e in node.elements) + "]"
        if isinstance(node, DictLiteral):
            return "{" + ", ".join(f"{k!r}: {self._expr(v)}" for k, v in node.entries) + "}"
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
            return f"({self._expr(node.left)} {node.op} {self._expr(node.right)})"
        if isinstance(node, FnExpr):
            name = self._next_fn()
            params_src = self._emit_params(node.params)
            param_names = ", ".join(repr(p.name) for p in node.params)
            body_lines = self._emit_fn_body(node.params, node.body, indent=1)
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
                args = ", ".join(self._expr(a) for a in node.args)
                return f"(await _lun_call_method({obj}, {node.callee.name!r}{', ' + args if args else ''}))"
            callee = self._expr(node.callee)
            args = ", ".join(self._expr(a) for a in node.args)
            return f"(await _lun_call({callee}{', ' + args if args else ''}))"
        raise ValueError(f"Unsupported expression node: {node!r}")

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
                bind = _py_ident(node.alias or _safe_mod_ident(node.module))
                main_lines.append(f"{pad}{bind} = await _interp._load_lun_file_module({node.module!r})")
            else:
                bind = _py_ident(node.alias or node.module)
                main_lines.append(f"{pad}{bind} = _interp.modules[{node.module!r}](_interp)")
        elif isinstance(node, Let):
            main_lines.append(f"{pad}{_py_ident(node.name)} = {self._expr(node.expr)}")
        elif isinstance(node, AssignTarget):
            rhs = self._expr(node.expr)
            if isinstance(node.target, Var):
                main_lines.append(f"{pad}{_py_ident(node.target.name)} = {rhs}")
            elif isinstance(node.target, Member):
                main_lines.append(f"{pad}_lun_set({self._expr(node.target.obj)}, {node.target.name!r}, {rhs})")
            elif isinstance(node.target, Index):
                main_lines.append(f"{pad}{self._expr(node.target.obj)}[{self._expr(node.target.key)}] = {rhs}")
        elif isinstance(node, CompoundAssign):
            rhs = self._expr(node.expr)
            if isinstance(node.target, Var):
                name = _py_ident(node.target.name)
                if node.op == "+":
                    main_lines.append(f"{pad}{name} = _lun_add({name}, {rhs})")
                else:
                    main_lines.append(f"{pad}{name} = ({name} {node.op} {rhs})")
            elif isinstance(node.target, Member):
                obj = self._expr(node.target.obj)
                main_lines.append(f"{pad}_lun_compound_attr({obj}, {node.target.name!r}, {node.op!r}, {rhs})")
            elif isinstance(node.target, Index):
                obj = self._expr(node.target.obj)
                key = self._expr(node.target.key)
                main_lines.append(f"{pad}_lun_compound_item({obj}, {key}, {node.op!r}, {rhs})")
        elif isinstance(node, FnDef):
            param_names = ", ".join(repr(p.name) for p in node.params)
            main_lines.append(f"{pad}@_lun_params({param_names})")
            main_lines.append(f"{pad}async def {_py_ident(node.name)}({self._emit_params(node.params)}):")
            main_lines.extend(self._emit_fn_body(node.params, node.body, indent + 1))
        elif isinstance(node, On):
            h_name = self._next_fn()
            spec = ", ".join(self._expr(a) for a in node.spec_args)
            param_names = ", ".join(repr(p.name) for p in node.params)
            main_lines.append(f"{pad}@_lun_params({param_names})")
            main_lines.append(f"{pad}async def {h_name}({self._emit_params(node.params)}):")
            main_lines.extend(self._emit_fn_body(node.params, node.body, indent + 1))
            main_lines.append(f"{pad}{_py_ident(node.target)}.register_event({node.event!r}, {h_name}, [{spec}])")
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
                main_lines.append(f"{pad}except Exception as _lun_exc:")
                main_lines.append(
                    f"{pad}    {err_id} = _lun_exc if isinstance(_lun_exc, LunRuntimeError) "
                    f"else LunRuntimeError(builtins.str(_lun_exc), builtins.type(_lun_exc).__name__)"
                )
            else:
                main_lines.append(f"{pad}except Exception:")
            main_lines.extend(self._block(node.catch_body, indent + 1))
        elif isinstance(node, If):
            main_lines.extend(self._emit_if(node, indent))
        elif isinstance(node, While):
            main_lines.append(f"{pad}while {self._expr(node.cond)}:")
            main_lines.extend(self._block(node.body, indent + 1))
        elif isinstance(node, ForIn):
            lhs = ", ".join(_py_ident(n) for n in node.var_names)
            it = self._expr(node.iterable)
            if len(node.var_names) == 2:
                it = f"({it}.items() if isinstance({it}, dict) else enumerate({it}))"
            main_lines.append(f"{pad}for {lhs} in {it}:")
            main_lines.extend(self._block(node.body, indent + 1))
        elif isinstance(node, ExprStmt):
            main_lines.append(f"{pad}{self._expr(node.expr)}")

        hoisted = self._hoisted_stack.pop()
        out: list[str] = []
        for fn_code in hoisted:
            out.extend(self._indent_lines(fn_code, indent))
        out.extend(main_lines)
        return out

    def transpile(self, stmts: list[Any]) -> str:
        header = [
            "import asyncio",
            "import builtins",
            "import inspect",
            "from pathlib import Path",
            "from types import SimpleNamespace",
            "from lun.core import Interpreter, LunRuntimeError, lun_to_str",
            "",
            "_interp = Interpreter(base_dir=Path(__file__).resolve().parent)",
            "env = _interp.globals.get('env')",
            "keys = _interp.globals.get('keys')",
            "values = _interp.globals.get('values')",
            "type = _interp.globals.get('type')",
            "str = lun_to_str",
            "range = lambda *a: list(builtins.range(*a))",
            "sleep = lambda s: asyncio.sleep(float(s))",
            "print = lambda *a: builtins.print(*(lun_to_str(x) for x in a))",
            "",
            "def _lun_params(*names):",
            "    def _decorate(fn):",
            "        fn.params = [SimpleNamespace(name=n) for n in names]",
            "        return fn",
            "    return _decorate",
            "",
            "def _lun_add(l, r):",
            "    return f'{lun_to_str(l)}{lun_to_str(r)}' if isinstance(l, builtins.str) or isinstance(r, builtins.str) else l + r",
            "",
            "def _lun_binop(op, l, r):",
            "    if op == '+': return _lun_add(l, r)",
            "    if op == '-': return l - r",
            "    if op == '*': return l * r",
            "    if op == '/': return l / r",
            "    if op == '%': return l % r",
            "    raise LunRuntimeError(f'Unknown compound operator: {op}')",
            "",
            "def _lun_get(obj, name):",
            "    if isinstance(obj, (list, builtins.str)) and name == 'length':",
            "        return builtins.len(obj)",
            "    if isinstance(obj, dict):",
            "        if name in obj:",
            "            return obj[name]",
            "        if name == 'length':",
            "            return builtins.len(obj)",
            "        return None",
            "    return getattr(obj, name)",
            "",
            "def _lun_set(obj, name, value):",
            "    if isinstance(obj, dict):",
            "        obj[name] = value",
            "    else:",
            "        setattr(obj, name, value)",
            "",
            "def _lun_index(obj, key):",
            "    return obj.get(key) if isinstance(obj, dict) else obj[key]",
            "",
            "def _lun_compound_attr(obj, name, op, rhs):",
            "    _lun_set(obj, name, _lun_binop(op, _lun_get(obj, name), rhs))",
            "",
            "def _lun_compound_item(obj, key, op, rhs):",
            "    obj[key] = _lun_binop(op, _lun_index(obj, key), rhs)",
            "",
            "async def _lun_call(fn, *args):",
            "    res = fn(*args)",
            "    return await res if inspect.isawaitable(res) else res",
            "",
            "async def _lun_call_method(obj, name, *args):",
            "    if isinstance(obj, (list, builtins.str)):",
            "        return await _interp._eval_builtin_method(obj, name, list(args))",
            "    if isinstance(obj, dict):",
            "        if name in obj and callable(obj[name]):",
            "            return await _lun_call(obj[name], *args)",
            "        return await _interp._eval_builtin_method(obj, name, list(args))",
            "    return await _lun_call(getattr(obj, name), *args)",
            "",
            "async def main():",
        ]
        main_declared, _ = _collect_scope_info(stmts)
        self._scope_stack = [main_declared]
        body = self._block(stmts, indent=1)
        footer = [
            "",
            "if __name__ == '__main__':",
            "    asyncio.run(main())",
        ]
        return "\n".join(header + body + footer) + "\n"


def to_python(source: str) -> str:
    stmts = Parser(tokenize(source)).parse()
    return PythonTranspiler().transpile(stmts)


# ---------- 3. AST -> Formatted .lun ----------
def _escape_template_text(text: str) -> str:
    return (
        text.replace("\\", "\\\\")
        .replace("`", "\\`")
        .replace("${", "\\${")
        .replace("\r", "\\r")
    )


def _format_dict_key(key: str) -> str:
    if _IDENT_RE.match(key):
        return key
    return json.dumps(key, ensure_ascii=False)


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
        inline_pairs = [f"{_format_dict_key(k)}: {self._expr(v, indent)}" for k, v in node.entries]
        inline = "{ " + ", ".join(inline_pairs) + " }"
        if len(inline) <= self.WRAP_WIDTH and all("\n" not in s for s in inline_pairs):
            return inline
        pad_inner = "    " * (indent + 1)
        pad_outer = "    " * indent
        pairs = [f"{pad_inner}{_format_dict_key(k)}: {self._expr(v, indent + 1)}" for k, v in node.entries]
        return "{\n" + ",\n".join(pairs) + f"\n{pad_outer}}}"

    def _expr(self, node: Any, indent: int = 0) -> str:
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
            if isinstance(node.operand, (Binary, Unary)):
                operand = f"({operand})"
            return f"not {operand}" if node.op == "not" else f"-{operand}"
        if isinstance(node, Binary):
            my_prec = _BIN_PREC.get(node.op, 0)
            left = self._expr(node.left, indent)
            if isinstance(node.left, FnExpr) or (
                isinstance(node.left, Binary) and _BIN_PREC.get(node.left.op, 0) < my_prec
            ):
                left = f"({left})"
            right = self._expr(node.right, indent)
            if isinstance(node.right, FnExpr) or (
                isinstance(node.right, Binary) and _BIN_PREC.get(node.right.op, 0) <= my_prec
            ):
                right = f"({right})"
            return f"{left} {node.op} {right}"
        if isinstance(node, Call):
            callee = self._wrap_atom(node.callee, indent)
            args = ", ".join(self._expr(a, indent) for a in node.args)
            return f"{callee}({args})"
        if isinstance(node, FnExpr):
            params = self._params(node.params, indent)
            if not node.body:
                return f"fn({params}) {{}}"
            if len(node.body) == 1 and not isinstance(node.body[0], (If, While, ForIn, TryCatch, FnDef, On)):
                single = self._stmt(node.body[0], 0).strip()
                if "\n" not in single and len(single) + len(params) <= 50:
                    return f"fn({params}) {{ {single} }}"
            pad = "    " * indent
            inner = "\n".join(self._stmt(s, indent + 1) for s in node.body)
            return f"fn({params}) {{\n{inner}\n{pad}}}"
        return ""

    def _stmt_if(self, node: If, indent: int) -> str:
        pad = "    " * indent
        inner = "\n".join(self._stmt(s, indent + 1) for s in node.then_body)
        out = f"{pad}if ({self._expr(node.cond, indent)}) {{\n{inner}\n{pad}}}"
        cur_else = node.else_body
        while len(cur_else) == 1 and isinstance(cur_else[0], If):
            nxt = cur_else[0]
            eb = "\n".join(self._stmt(s, indent + 1) for s in nxt.then_body)
            out += f" else if ({self._expr(nxt.cond, indent)}) {{\n{eb}\n{pad}}}"
            cur_else = nxt.else_body
        if cur_else:
            eb = "\n".join(self._stmt(s, indent + 1) for s in cur_else)
            out += f" else {{\n{eb}\n{pad}}}"
        return out

    def _stmt(self, node: Any, indent: int) -> str:
        pad = "    " * indent
        if isinstance(node, Use):
            target = json.dumps(node.module, ensure_ascii=False) if node.is_file else node.module
            alias = f" as {node.alias}" if node.alias else ""
            return f"{pad}use {target}{alias}"
        if isinstance(node, Let):
            kw = "const" if node.is_const else "let"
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
            inner = "\n".join(self._stmt(s, indent + 1) for s in node.body)
            return f"{pad}fn {node.name}({self._params(node.params, indent)}) {{\n{inner}\n{pad}}}"
        if isinstance(node, On):
            spec = f"({', '.join(self._expr(a, indent) for a in node.spec_args)}) " if node.spec_args else ""
            inner = "\n".join(self._stmt(s, indent + 1) for s in node.body)
            return f"{pad}on {node.target}.{node.event}{spec}({self._params(node.params, indent)}) {{\n{inner}\n{pad}}}"
        if isinstance(node, If):
            return self._stmt_if(node, indent)
        if isinstance(node, While):
            inner = "\n".join(self._stmt(s, indent + 1) for s in node.body)
            return f"{pad}while ({self._expr(node.cond, indent)}) {{\n{inner}\n{pad}}}"
        if isinstance(node, ForIn):
            inner = "\n".join(self._stmt(s, indent + 1) for s in node.body)
            return f"{pad}for {', '.join(node.var_names)} in {self._expr(node.iterable, indent)} {{\n{inner}\n{pad}}}"
        if isinstance(node, TryCatch):
            tb = "\n".join(self._stmt(s, indent + 1) for s in node.try_body)
            cb = "\n".join(self._stmt(s, indent + 1) for s in node.catch_body)
            err = f" ({node.err_name})" if node.err_name else ""
            return f"{pad}try {{\n{tb}\n{pad}}} catch{err} {{\n{cb}\n{pad}}}"
        return ""

    def format_source(self, source: str) -> str:
        stmts = Parser(tokenize(source)).parse()
        return "\n".join(self._stmt(s, 0) for s in stmts) + "\n"


def to_pretty_lun(source: str) -> str:
    return LunFormatter().format_source(source)
