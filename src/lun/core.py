from __future__ import annotations

import asyncio
import contextvars
import copy
import hashlib
import inspect
import json
import math
import mimetypes
import os
import random
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

_DOTENV_ESCAPE_RE = re.compile(r'\\([nrt"\\])')
_DOTENV_ESCAPE_MAP = {"n": "\n", "r": "\r", "t": "\t", '"': '"', "\\": "\\"}
_IMPORT_DIR: contextvars.ContextVar[Path | None] = contextvars.ContextVar("_lun_import_dir", default=None)
_COLOR_MODE: contextvars.ContextVar[str] = contextvars.ContextVar("lun_color_mode", default="auto")


def _set_color_mode(mode: str) -> contextvars.Token[str]:
    if mode not in {"auto", "always", "never"}:
        raise ValueError(f"Unsupported color mode: {mode}")
    return _COLOR_MODE.set(mode)


def _reset_color_mode(token: contextvars.Token[str]) -> None:
    _COLOR_MODE.reset(token)


def _load_dotenv_fallback(env_path: Path) -> None:
    """Load KEY=VALUE entries from a .env file without overriding existing env vars."""
    if not env_path.is_file():
        return
    try:
        lines = env_path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ('"', "'"):
            quote = val[0]
            inner = val[1:-1]
            if quote == '"':
                inner = _DOTENV_ESCAPE_RE.sub(lambda m: _DOTENV_ESCAPE_MAP[m.group(1)], inner)
            val = inner
        elif " #" in val:
            val = val.split(" #", 1)[0].rstrip()
        os.environ.setdefault(key, val)


_load_dotenv_fallback(Path.cwd() / ".env")


# ---------- Lexer ----------
KEYWORDS = {
    "let", "const", "fn", "return", "if", "else", "while", "for", "in",
    "break", "continue", "try", "catch", "throw", "true", "false", "null",
    "and", "or", "not", "use", "as", "on",
}
THREE_CHAR_OPS = {"**="}
TWO_CHAR_OPS = {"==", "!=", "<=", ">=", "&&", "||", "+=", "-=", "*=", "/=", "%=", "??", "**"}
ONE_CHAR_TOKENS = {
    "+", "-", "*", "/", "%", "=", "<", ">", "!",
    "(", ")", "{", "}", "[", "]", ",", ".", ";", ":",
}
ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "0": "\0", '"': '"', "'": "'", "\\": "\\", "`": "`"}
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")


@dataclass
class Token:
    kind: str
    value: Any
    line: int
    col: int


class LunSyntaxError(SyntaxError):
    pass


class LunRuntimeError(RuntimeError):
    def __init__(self, message: str, error_type: str = "RuntimeError") -> None:
        super().__init__(message)
        self.message = message
        self.error_type = error_type

    def __str__(self) -> str:
        return self.message


def _scan_template(source: str, start_idx: int, line: int, col: int) -> tuple[list[tuple[str, str]], int, int, int]:
    """Scan a backtick template string like `Hello ${name}!`, supporting nested templates."""
    parts: list[tuple[str, str]] = []
    buf: list[str] = []
    i = start_idx + 1  # skip opening `
    col += 1
    n = len(source)

    while i < n:
        ch = source[i]
        if ch == "`":
            if buf:
                parts.append(("str", "".join(buf)))
            return parts, i + 1, line, col + 1
        if ch == "\\" and i + 1 < n:
            nxt = source[i + 1]
            if nxt == "$" and i + 2 < n and source[i + 2] == "{":
                buf.append("${")
                i += 3
                col += 3
                continue
            buf.append(ESCAPES.get(nxt, nxt))
            if nxt == "\n":
                line += 1
                col = 1
            else:
                col += 2
            i += 2
            continue
        if ch == "$" and i + 1 < n and source[i + 1] == "{":
            if buf:
                parts.append(("str", "".join(buf)))
                buf = []
            i += 2
            col += 2
            expr_chars: list[str] = []
            depth = 1
            while i < n and depth > 0:
                c = source[i]
                if c in ('"', "'"):
                    quote = c
                    q_line, q_col = line, col
                    expr_chars.append(c)
                    i += 1
                    col += 1
                    closed_quote = False
                    while i < n:
                        ec = source[i]
                        expr_chars.append(ec)
                        if ec == "\n":
                            line += 1
                            col = 1
                        else:
                            col += 1
                        i += 1
                        if ec == "\\" and i < n:
                            nxt_ec = source[i]
                            expr_chars.append(nxt_ec)
                            if nxt_ec == "\n":
                                line += 1
                                col = 1
                            else:
                                col += 1
                            i += 1
                            continue
                        if ec == quote:
                            closed_quote = True
                            break
                    if not closed_quote:
                        raise LunSyntaxError(f"[line {q_line}:{q_col}] Unterminated string literal in template expression")
                    continue
                if c == "`":
                    _, end_i, line, col = _scan_template(source, i, line, col)
                    expr_chars.append(source[i:end_i])
                    i = end_i
                    continue
                if source[i : i + 2] == "//":
                    while i < n and source[i] != "\n":
                        expr_chars.append(source[i])
                        i += 1
                        col += 1
                    continue
                if source[i : i + 2] == "/*":
                    c_line, c_col = line, col
                    expr_chars.append("/*")
                    i += 2
                    col += 2
                    closed = False
                    while i < n:
                        if source[i : i + 2] == "*/":
                            expr_chars.append("*/")
                            i += 2
                            col += 2
                            closed = True
                            break
                        ch2 = source[i]
                        expr_chars.append(ch2)
                        if ch2 == "\n":
                            line += 1
                            col = 1
                        else:
                            col += 1
                        i += 1
                    if not closed:
                        raise LunSyntaxError(f"[line {c_line}:{c_col}] Unterminated block comment in template expression")
                    continue
                if c == "{":
                    depth += 1
                elif c == "}":
                    depth -= 1
                    if depth == 0:
                        i += 1
                        col += 1
                        break
                if c == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                expr_chars.append(c)
                i += 1
            if depth != 0:
                raise LunSyntaxError(f"[line {line}:{col}] Unterminated template expression '${{...}}'")
            parts.append(("expr", "".join(expr_chars)))
            continue

        buf.append(ch)
        if ch == "\n":
            line += 1
            col = 1
        else:
            col += 1
        i += 1

    raise LunSyntaxError(f"[line {line}:{col}] Unterminated template string")


def tokenize(source: str) -> list[Token]:
    tokens: list[Token] = []
    i, n = 0, len(source)
    line, col = 1, 1

    while i < n:
        ch = source[i]
        if ch.isspace():
            if ch == "\n":
                line += 1
                col = 1
            else:
                col += 1
            i += 1
        elif source[i : i + 2] == "//":
            while i < n and source[i] != "\n":
                i += 1
                col += 1
        elif source[i : i + 2] == "/*":
            start_line, start_col = line, col
            i += 2
            col += 2
            closed = False
            while i < n:
                if source[i : i + 2] == "*/":
                    i += 2
                    col += 2
                    closed = True
                    break
                if source[i] == "\n":
                    line += 1
                    col = 1
                else:
                    col += 1
                i += 1
            if not closed:
                raise LunSyntaxError(f"[line {start_line}:{start_col}] Unterminated block comment")
        elif ch == "`":
            s_line, s_col = line, col
            parts, i, line, col = _scan_template(source, i, line, col)
            tokens.append(Token("TEMPLATE", parts, s_line, s_col))
        elif ch in ('"', "'"):
            s_line, s_col = line, col
            quote = ch
            i += 1
            col += 1
            chars: list[str] = []
            while i < n and source[i] != quote:
                if source[i] == "\\" and i + 1 < n:
                    nxt = source[i + 1]
                    chars.append(ESCAPES.get(nxt, nxt))
                    if nxt == "\n":
                        line += 1
                        col = 1
                    else:
                        col += 2
                    i += 2
                else:
                    if source[i] == "\n":
                        line += 1
                        col = 1
                    else:
                        col += 1
                    chars.append(source[i])
                    i += 1
            if i >= n:
                raise LunSyntaxError(f"[line {s_line}:{s_col}] Unterminated string literal")
            i += 1
            col += 1
            tokens.append(Token("STRING", "".join(chars), s_line, s_col))
        elif ch == "0" and i + 1 < n and source[i + 1] in ("x", "X"):
            s_line, s_col = line, col
            i += 2
            col += 2
            start = i
            while i < n and source[i] in _HEX_DIGITS:
                i += 1
                col += 1
            if i == start:
                raise LunSyntaxError(f"[line {s_line}:{s_col}] Invalid hexadecimal literal")
            tokens.append(Token("NUMBER", int(source[start:i], 16), s_line, s_col))
        elif ch.isdigit():
            s_line, s_col = line, col
            start = i
            is_float = False
            while i < n and (
                source[i].isdigit()
                or (source[i] == "." and not is_float and i + 1 < n and source[i + 1].isdigit())
            ):
                if source[i] == ".":
                    is_float = True
                i += 1
                col += 1
            raw = source[start:i]
            tokens.append(Token("NUMBER", float(raw) if is_float else int(raw), s_line, s_col))
        elif ch.isalpha() or ch == "_":
            s_line, s_col = line, col
            start = i
            while i < n and (source[i].isalnum() or source[i] == "_"):
                i += 1
                col += 1
            word = source[start:i]
            tokens.append(Token(word if word in KEYWORDS else "IDENT", word, s_line, s_col))
        elif source[i : i + 3] in THREE_CHAR_OPS:
            op = source[i : i + 3]
            tokens.append(Token(op, op, line, col))
            i += 3
            col += 3
        elif source[i : i + 2] in TWO_CHAR_OPS:
            op = source[i : i + 2]
            tokens.append(Token(op, op, line, col))
            i += 2
            col += 2
        elif ch in ONE_CHAR_TOKENS:
            tokens.append(Token(ch, ch, line, col))
            i += 1
            col += 1
        else:
            raise LunSyntaxError(f"[line {line}:{col}] Unexpected character: {ch!r}")

    tokens.append(Token("EOF", None, line, col))
    return tokens


# ---------- AST Nodes ----------
@dataclass
class Literal:
    value: Any

@dataclass
class TemplateExpr:
    parts: list[tuple[str, Any]]  # ("str", text) | ("expr", ast_node)

@dataclass
class ListLiteral:
    elements: list[Any]

@dataclass
class DictLiteral:
    entries: list[tuple[str, Any]]

@dataclass
class Var:
    name: str

@dataclass
class Member:
    obj: Any
    name: str

@dataclass
class Index:
    obj: Any
    key: Any

@dataclass
class Unary:
    op: str
    operand: Any

@dataclass
class Binary:
    op: str
    left: Any
    right: Any

@dataclass
class CallArg:
    name: str | None
    value: Any

@dataclass
class Call:
    callee: Any
    args: list[CallArg]

@dataclass
class Param:
    name: str
    default: Any | None = None

@dataclass
class FnExpr:
    params: list[Param]
    body: list[Any]

@dataclass
class Let:
    name: str
    expr: Any
    is_const: bool = False

@dataclass
class AssignTarget:
    target: Any
    expr: Any

@dataclass
class CompoundAssign:
    target: Any
    op: str
    expr: Any

@dataclass
class Return:
    expr: Any | None

@dataclass
class Break:
    pass

@dataclass
class Continue:
    pass

@dataclass
class Throw:
    expr: Any

@dataclass
class TryCatch:
    try_body: list[Any]
    err_name: str | None
    catch_body: list[Any]

@dataclass
class ExprStmt:
    expr: Any

@dataclass
class If:
    cond: Any
    then_body: list[Any]
    else_body: list[Any]

@dataclass
class While:
    cond: Any
    body: list[Any]

@dataclass
class ForIn:
    var_names: list[str]
    iterable: Any
    body: list[Any]

@dataclass
class FnDef:
    name: str
    params: list[Param]
    body: list[Any]

@dataclass
class Use:
    module: str
    is_file: bool = False
    alias: str | None = None

@dataclass
class On:
    target: str
    event: str
    spec_args: list[Any]
    params: list[Param]
    body: list[Any]


# ---------- Parser ----------
class Parser:
    def __init__(self, tokens: list[Token]) -> None:
        self.tokens = tokens
        self.pos = 0

    def peek(self, offset: int = 0) -> Token:
        idx = self.pos + offset
        return self.tokens[idx] if idx < len(self.tokens) else self.tokens[-1]

    def advance(self) -> Token:
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def match(self, *kinds: str) -> Token | None:
        if self.peek().kind in kinds:
            return self.advance()
        return None

    def expect(self, kind: str) -> Token:
        tok = self.peek()
        if tok.kind != kind:
            raise LunSyntaxError(f"[line {tok.line}:{tok.col}] Expected {kind!r}, got {tok.kind!r} ({tok.value!r})")
        return self.advance()

    def expect_name(self) -> Token:
        tok = self.peek()
        if tok.kind == "IDENT" or tok.kind in KEYWORDS:
            return self.advance()
        raise LunSyntaxError(f"[line {tok.line}:{tok.col}] Expected identifier, got {tok.kind!r} ({tok.value!r})")

    def skip_semis(self) -> None:
        while self.match(";"):
            pass

    def parse(self) -> list[Any]:
        stmts: list[Any] = []
        self.skip_semis()
        while self.peek().kind != "EOF":
            stmts.append(self.stmt())
            self.skip_semis()
        return stmts

    def block(self) -> list[Any]:
        self.expect("{")
        stmts: list[Any] = []
        self.skip_semis()
        while self.peek().kind not in ("}", "EOF"):
            stmts.append(self.stmt())
            self.skip_semis()
        self.expect("}")
        return stmts

    def params(self) -> list[Param]:
        self.expect("(")
        items: list[Param] = []
        seen: set[str] = set()
        if self.peek().kind != ")":
            p = self._single_param(seen)
            items.append(p)
            while self.match(","):
                if self.peek().kind == ")":
                    break
                items.append(self._single_param(seen))
        self.expect(")")
        return items

    def _single_param(self, seen: set[str]) -> Param:
        tok = self.expect("IDENT")
        if tok.value in seen:
            raise LunSyntaxError(f"[line {tok.line}:{tok.col}] Duplicate parameter name: {tok.value!r}")
        seen.add(tok.value)
        default_expr = self.expr() if self.match("=") else None
        return Param(tok.value, default_expr)

    def _arg_list(self, *, named: bool = True) -> list[Any]:
        self.expect("(")
        if not named:
            args: list[Any] = []
            if self.peek().kind != ")":
                args.append(self.expr())
                while self.match(","):
                    if self.peek().kind == ")":
                        break
                    args.append(self.expr())
            self.expect(")")
            return args

        args: list[CallArg] = []
        saw_keyword = False
        seen_names: set[str] = set()
        if self.peek().kind != ")":
            if self.peek().kind == "IDENT" and self.peek(1).kind == "=":
                name_tok = self.advance()
                self.expect("=")
                if name_tok.value in seen_names:
                    raise LunSyntaxError(
                        f"[line {name_tok.line}:{name_tok.col}] Duplicate keyword argument: {name_tok.value!r}"
                    )
                seen_names.add(name_tok.value)
                saw_keyword = True
                args.append(CallArg(name_tok.value, self.expr()))
            else:
                if saw_keyword:
                    raise LunSyntaxError(
                        f"[line {self.peek().line}:{self.peek().col}] Positional argument cannot follow keyword argument"
                    )
                args.append(CallArg(None, self.expr()))
            while self.match(","):
                if self.peek().kind == ")":
                    break
                if self.peek().kind == "IDENT" and self.peek(1).kind == "=":
                    name_tok = self.advance()
                    self.expect("=")
                    if name_tok.value in seen_names:
                        raise LunSyntaxError(
                            f"[line {name_tok.line}:{name_tok.col}] Duplicate keyword argument: {name_tok.value!r}"
                        )
                    seen_names.add(name_tok.value)
                    saw_keyword = True
                    args.append(CallArg(name_tok.value, self.expr()))
                else:
                    if saw_keyword:
                        raise LunSyntaxError(
                            f"[line {self.peek().line}:{self.peek().col}] Positional argument cannot follow keyword argument"
                        )
                    args.append(CallArg(None, self.expr()))
        self.expect(")")
        return args

    def _parse_on(self) -> On:
        self.advance()  # consume 'on'
        target = self.expect("IDENT").value
        self.expect(".")
        event = self.expect_name().value

        spec_args: list[Any] = []
        handler_params: list[Param] = []

        if self.peek().kind == "(":
            # Look ahead to check if there is a second (...) after the matching ')'
            depth = 0
            idx = self.pos
            while idx < len(self.tokens):
                k = self.tokens[idx].kind
                if k == "(":
                    depth += 1
                elif k == ")":
                    depth -= 1
                    if depth == 0:
                        idx += 1
                        break
                idx += 1
            if idx < len(self.tokens) and self.tokens[idx].kind == "(":
                spec_args = self._arg_list(named=False)
                handler_params = self.params()
            else:
                handler_params = self.params()

        return On(target, event, spec_args, handler_params, self.block())

    def _parse_if(self) -> If:
        self.advance()  # consume 'if'
        cond = self.expr()
        then_body = self.block()
        else_body: list[Any] = []
        if self.match("else"):
            if self.peek().kind == "if":
                else_body = [self._parse_if()]
            else:
                else_body = self.block()
        return If(cond, then_body, else_body)

    def _parse_for(self) -> ForIn:
        self.advance()  # consume 'for'
        has_paren = bool(self.match("("))
        first = self.expect("IDENT")
        var_names = [first.value]
        if self.match(","):
            second = self.expect("IDENT")
            if second.value == first.value:
                raise LunSyntaxError(f"[line {second.line}:{second.col}] Duplicate loop variable: {second.value!r}")
            var_names.append(second.value)
        self.expect("in")
        iterable = self.expr()
        if has_paren:
            self.expect(")")
        return ForIn(var_names, iterable, self.block())

    def stmt(self) -> Any:
        kind = self.peek().kind
        if kind == "use":
            self.advance()
            tok = self.peek()
            if tok.kind == "STRING":
                path_val = self.advance().value
                alias = self.expect("IDENT").value if self.match("as") else None
                return Use(path_val, is_file=True, alias=alias)
            mod_name = self.expect("IDENT").value
            alias = self.expect("IDENT").value if self.match("as") else None
            return Use(mod_name, is_file=False, alias=alias)
        if kind in ("let", "const"):
            is_const = kind == "const"
            self.advance()
            name = self.expect("IDENT").value
            self.expect("=")
            return Let(name, self.expr(), is_const=is_const)
        if kind == "fn" and self.peek(1).kind == "IDENT":
            self.advance()
            return FnDef(self.expect("IDENT").value, self.params(), self.block())
        if kind == "on":
            return self._parse_on()
        if kind == "return":
            ret_tok = self.advance()
            nxt = self.peek()
            # Prevent bare `return` on its own line from swallowing the next statement
            expr = None if (nxt.kind in ("}", ";", "EOF") or nxt.line > ret_tok.line) else self.expr()
            return Return(expr)
        if kind == "break":
            self.advance()
            return Break()
        if kind == "continue":
            self.advance()
            return Continue()
        if kind == "throw":
            self.advance()
            return Throw(self.expr())
        if kind == "try":
            self.advance()
            try_body = self.block()
            self.expect("catch")
            err_name: str | None = None
            if self.match("("):
                err_name = self.expect("IDENT").value
                self.expect(")")
            elif self.peek().kind == "IDENT":
                err_name = self.advance().value
            return TryCatch(try_body, err_name, self.block())
        if kind == "if":
            return self._parse_if()
        if kind == "while":
            self.advance()
            cond = self.expr()
            return While(cond, self.block())
        if kind == "for":
            return self._parse_for()

        expr = self.expr()
        if eq_tok := self.match("="):
            if not isinstance(expr, (Var, Member, Index)):
                raise LunSyntaxError(f"[line {eq_tok.line}:{eq_tok.col}] Invalid assignment target")
            return AssignTarget(expr, self.expr())
        if comp := self.match("+=", "-=", "*=", "/=", "%=", "**="):
            if not isinstance(expr, (Var, Member, Index)):
                raise LunSyntaxError(f"[line {comp.line}:{comp.col}] Invalid compound assignment target")
            return CompoundAssign(expr, comp.kind[:-1], self.expr())
        return ExprStmt(expr)

    def expr(self) -> Any:
        return self.null_coalesce()

    def null_coalesce(self) -> Any:
        node = self.or_expr()
        if self.match("??"):
            node = Binary("??", node, self.null_coalesce())
        return node

    def or_expr(self) -> Any:
        node = self.and_expr()
        while self.match("or", "||"):
            node = Binary("or", node, self.and_expr())
        return node

    def and_expr(self) -> Any:
        node = self.equality()
        while self.match("and", "&&"):
            node = Binary("and", node, self.equality())
        return node

    def equality(self) -> Any:
        node = self.comparison()
        while tok := self.match("==", "!="):
            node = Binary(tok.kind, node, self.comparison())
        return node

    def comparison(self) -> Any:
        node = self.term()
        while True:
            if tok := self.match("<", ">", "<=", ">=", "in"):
                node = Binary(tok.kind, node, self.term())
            elif self.peek().kind == "not" and self.peek(1).kind == "in":
                self.advance()
                self.advance()
                node = Binary("not in", node, self.term())
            else:
                break
        return node

    def term(self) -> Any:
        node = self.factor()
        while tok := self.match("+", "-"):
            node = Binary(tok.kind, node, self.factor())
        return node

    def factor(self) -> Any:
        node = self.unary()
        while tok := self.match("*", "/", "%"):
            node = Binary(tok.kind, node, self.unary())
        return node

    def unary(self) -> Any:
        if tok := self.match("-", "!", "not"):
            op = "not" if tok.kind in ("!", "not") else "-"
            return Unary(op, self.unary())
        return self.power()

    def power(self) -> Any:
        node = self.call()
        if self.match("**"):
            node = Binary("**", node, self.unary())
        return node

    def call(self) -> Any:
        node = self.primary()
        while True:
            if self.peek().kind == "(":
                node = Call(node, self._arg_list())
            elif self.match("."):
                node = Member(node, self.expect_name().value)
            elif self.match("["):
                key = self.expr()
                self.expect("]")
                node = Index(node, key)
            else:
                break
        return node

    def primary(self) -> Any:
        tok = self.advance()
        if tok.kind in ("NUMBER", "STRING"):
            return Literal(tok.value)
        if tok.kind == "TEMPLATE":
            parsed_parts: list[tuple[str, Any]] = []
            for p_kind, p_val in tok.value:
                if p_kind == "str":
                    parsed_parts.append(("str", p_val))
                else:
                    if not p_val.strip():
                        raise LunSyntaxError(f"[line {tok.line}:{tok.col}] Empty template expression '${{}}'")
                    try:
                        sub_parser = Parser(tokenize(p_val))
                        sub_expr = sub_parser.expr()
                        if sub_parser.peek().kind != "EOF":
                            bad = sub_parser.peek()
                            raise LunSyntaxError(
                                f"Unexpected token {bad.kind!r} ({bad.value!r}) in template expression"
                            )
                    except LunSyntaxError as exc:
                        raise LunSyntaxError(f"[line {tok.line}:{tok.col}] Template error: {exc}") from exc
                    parsed_parts.append(("expr", sub_expr))
            return TemplateExpr(parsed_parts)
        if tok.kind == "true":
            return Literal(True)
        if tok.kind == "false":
            return Literal(False)
        if tok.kind == "null":
            return Literal(None)
        if tok.kind == "IDENT":
            return Var(tok.value)
        if tok.kind == "fn":
            return FnExpr(self.params(), self.block())
        if tok.kind == "(":
            node = self.expr()
            self.expect(")")
            return node
        if tok.kind == "[":
            elements: list[Any] = []
            if self.peek().kind != "]":
                elements.append(self.expr())
                while self.match(","):
                    if self.peek().kind == "]":
                        break
                    elements.append(self.expr())
            self.expect("]")
            return ListLiteral(elements)
        if tok.kind == "{":
            entries: list[tuple[str, Any]] = []
            if self.peek().kind != "}":
                entries.append(self._dict_entry())
                while self.match(","):
                    if self.peek().kind == "}":
                        break
                    entries.append(self._dict_entry())
            self.expect("}")
            return DictLiteral(entries)
        raise LunSyntaxError(f"[line {tok.line}:{tok.col}] Unexpected token: {tok.kind!r} ({tok.value!r})")

    def _dict_entry(self) -> tuple[str, Any]:
        tok = self.peek()
        if tok.kind == "STRING":
            key = self.advance().value
        else:
            key = self.expect_name().value
        self.expect(":")
        return (key, self.expr())


# ---------- Execution Signals & Environment ----------
class _ReturnSignal(Exception):
    def __init__(self, value: Any) -> None:
        self.value = value

class _BreakSignal(Exception):
    pass

class _ContinueSignal(Exception):
    pass


def lun_to_str(value: Any, _seen: set[int] | None = None) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        seen = set() if _seen is None else _seen
        oid = id(value)
        if oid in seen:
            return "[...]"
        seen.add(oid)
        try:
            return "[" + ", ".join(lun_to_str(v, seen) for v in value) + "]"
        finally:
            seen.discard(oid)
    if isinstance(value, dict):
        seen = set() if _seen is None else _seen
        oid = id(value)
        if oid in seen:
            return "{...}"
        seen.add(oid)
        try:
            pairs = [f"{k}: {lun_to_str(v, seen)}" for k, v in value.items()]
            return "{" + ", ".join(pairs) + "}"
        finally:
            seen.discard(oid)
    return str(value)


def _require_args(method: str, args: list[Any], min_count: int, max_count: int | None = None) -> None:
    count = len(args)
    if count < min_count:
        raise LunRuntimeError(f"Method {method!r} expects at least {min_count} argument(s), got {count}.", "ArgumentError")
    if max_count is not None and count > max_count:
        raise LunRuntimeError(f"Method {method!r} expects at most {max_count} argument(s), got {count}.", "ArgumentError")


def _to_int_arg(method: str, value: Any) -> int:
    if isinstance(value, bool):
        raise LunRuntimeError(f"Method {method!r} expects an integer, got bool.", "TypeError")
    try:
        return int(value)
    except (ValueError, TypeError) as exc:
        raise LunRuntimeError(f"Method {method!r} expected an integer argument: {exc}", "TypeError") from exc


def _bind_named_args(
    callable_name: str,
    args: list[Any],
    kwargs: dict[str, Any],
    param_names: tuple[str, ...],
    required_count: int = 0,
) -> list[Any]:
    if len(args) > len(param_names):
        raise LunRuntimeError(
            f"{callable_name!r} accepts at most {len(param_names)} positional argument(s), "
            f"got {len(args)}.",
            "ArgumentError",
        )

    bound: dict[str, Any] = {}
    for idx, value in enumerate(args):
        bound[param_names[idx]] = value

    highest = len(args) - 1
    for name, value in kwargs.items():
        if name not in param_names:
            raise LunRuntimeError(
                f"{callable_name!r} got an unknown keyword argument {name!r}.",
                "ArgumentError",
            )
        if name in bound:
            raise LunRuntimeError(
                f"{callable_name!r} got multiple values for argument {name!r}.",
                "ArgumentError",
            )
        bound[name] = value
        highest = max(highest, param_names.index(name))

    for name in param_names[:required_count]:
        if name not in bound:
            raise LunRuntimeError(
                f"{callable_name!r} is missing required keyword argument {name!r}.",
                "ArgumentError",
            )

    if highest < 0:
        return []
    result: list[Any] = []
    for name in param_names[: highest + 1]:
        result.append(bound[name] if name in bound else None)
    return result


class Env:
    def __init__(self, parent: Env | None = None) -> None:
        self.parent = parent
        self.vars: dict[str, Any] = {}
        self.consts: set[str] = set()

    def define(self, name: str, value: Any, is_const: bool = False) -> None:
        self.vars[name] = value
        if is_const:
            self.consts.add(name)
        else:
            self.consts.discard(name)

    def get(self, name: str) -> Any:
        if name in self.vars:
            return self.vars[name]
        if self.parent:
            return self.parent.get(name)
        raise LunRuntimeError(f"Undefined variable: {name}", "NameError")

    def assign(self, name: str, value: Any) -> None:
        if name in self.vars:
            if name in self.consts:
                raise LunRuntimeError(f"Cannot reassign const variable: {name}", "TypeError")
            self.vars[name] = value
        elif self.parent:
            self.parent.assign(name, value)
        else:
            raise LunRuntimeError(f"Undefined variable: {name}", "NameError")

    def items(self) -> list[tuple[str, Any]]:
        return list(self.vars.items())

    def keys(self) -> list[str]:
        return list(self.vars.keys())

    def values(self) -> list[Any]:
        return list(self.vars.values())

    def __contains__(self, name: object) -> bool:
        if name in self.vars:
            return True
        return bool(self.parent and name in self.parent)


class LunFunction:
    def __init__(self, params: list[Param], body: list[Any], closure: Env, name: str = "<anonymous>") -> None:
        self.params = params
        self.body = body
        self.closure = closure
        self.name = name

    async def call(
        self,
        interp: Interpreter,
        args: list[Any],
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        kwargs = kwargs or {}
        param_names = tuple(param.name for param in self.params)

        if len(args) > len(self.params):
            raise LunRuntimeError(
                f"Function {self.name!r} expected at most {len(self.params)} argument(s), "
                f"got {len(args)}.",
                "TypeError",
            )

        bound: dict[str, Any] = {}
        for idx, value in enumerate(args):
            bound[param_names[idx]] = value
        for name, value in kwargs.items():
            if name not in param_names:
                raise LunRuntimeError(
                    f"Function {self.name!r} got an unknown keyword argument {name!r}.",
                    "ArgumentError",
                )
            if name in bound:
                raise LunRuntimeError(
                    f"Function {self.name!r} got multiple values for argument {name!r}.",
                    "ArgumentError",
                )
            bound[name] = value

        local = Env(self.closure)
        for param in self.params:
            if param.name in bound:
                local.define(param.name, bound[param.name])
            elif param.default is not None:
                local.define(param.name, await interp.eval_expr(param.default, local))
            else:
                raise LunRuntimeError(
                    f"Function {self.name!r} is missing required argument {param.name!r}.",
                    "TypeError",
                )
        try:
            await interp.exec_block(self.body, local)
        except _ReturnSignal as sig:
            return sig.value
        return None


# ---------- Built-in Standard Library Modules ----------
def _build_math_module(_interp: Interpreter) -> dict[str, Any]:
    return {
        "pi": math.pi,
        "e": math.e,
        "floor": math.floor,
        "floor_div": lambda a, b: a // b,
        "ceil": math.ceil,
        "round": round,
        "sqrt": math.sqrt,
        "abs": abs,
        "pow": math.pow,
        "log": math.log,
        "sin": math.sin,
        "cos": math.cos,
        "min": min,
        "max": max,
        "sum": sum,
        "mean": lambda seq: (sum(seq) / len(seq)) if seq else 0,
        "random": random.random,
        "randint": random.randint,
        "choice": lambda seq: random.choice(seq) if seq else None,
        "shuffle": lambda seq: random.sample(seq, len(seq)) if seq else [],
        "clamp": lambda val, lo, hi: max(lo, min(hi, val)),
    }


def _build_time_module(_interp: Interpreter) -> dict[str, Any]:
    def _timestamp_tag(ts: int | float | None = None, style: str = "R") -> str:
        epoch = int(_time.time() if ts is None else ts)
        return f"<t:{epoch}:{style}>"

    def _from_iso(raw: str) -> float:
        text = str(raw).strip()
        if text.endswith("Z"):
            text = text[:-1] + "+00:00"
        return datetime.fromisoformat(text).timestamp()

    def _format(fmt: str = "%Y-%m-%d %H:%M:%S", ts: int | float | None = None) -> str:
        dt = datetime.now() if ts is None else datetime.fromtimestamp(float(ts))
        return dt.strftime(fmt)

    return {
        "now": lambda: _time.time(),
        "unix": lambda: int(_time.time()),
        "now_ms": lambda: int(_time.time() * 1000),
        "iso": lambda: datetime.now(timezone.utc).isoformat(),
        "from_iso": _from_iso,
        "format": _format,
        "tag": _timestamp_tag,
        "sleep": lambda seconds: asyncio.sleep(float(seconds)),
    }


def _build_json_module(_interp: Interpreter) -> dict[str, Any]:
    def _try_parse(raw: str, default: Any = None) -> Any:
        try:
            return json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            return default

    return {
        "parse": json.loads,
        "try_parse": _try_parse,
        "stringify": lambda obj, indent=2: json.dumps(obj, ensure_ascii=False, indent=indent),
    }


def _build_crypto_module(_interp: Interpreter) -> dict[str, Any]:
    return {
        "sha256": lambda value: hashlib.sha256(lun_to_str(value).encode("utf-8")).hexdigest(),
    }


def _build_polyglot_module(interp: Interpreter) -> dict[str, Any]:
    runtime_suffixes = {
        "node": {".js", ".mjs", ".cjs"},
        "go": {".go"},
        "dotnet": {".csproj"},
        "cpp": {".cpp", ".cc", ".cxx"},
    }

    def _script_path(runtime: str, script: str) -> Path:
        if runtime not in runtime_suffixes:
            raise LunRuntimeError(
                f"Unsupported runtime {runtime!r}; expected one of {', '.join(runtime_suffixes)}.",
                "ValueError",
            )
        path = Path(script)
        resolved = (path if path.is_absolute() else interp.base_dir / path).resolve()
        root = interp.base_dir.resolve()
        if not resolved.is_relative_to(root):
            raise LunRuntimeError("Polyglot scripts must stay inside the project directory.", "ValueError")
        if resolved.suffix.lower() not in runtime_suffixes[runtime]:
            raise LunRuntimeError(
                f"Runtime {runtime!r} does not support script file {resolved.name!r}.",
                "ValueError",
            )
        if not resolved.is_file():
            raise LunRuntimeError(f"Polyglot script not found: {resolved}", "FileNotFoundError")
        return resolved

    async def _run_process(
        argv: list[str],
        cwd: Path,
        input_data: Any,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> dict[str, Any]:
        stdin = b"" if input_data is None else json.dumps(input_data, ensure_ascii=False).encode("utf-8")
        process_env = os.environ.copy()
        if env:
            process_env.update(env)
        try:
            process = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd),
                env=process_env,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, stderr = await asyncio.wait_for(process.communicate(stdin), timeout=timeout)
        except FileNotFoundError as exc:
            raise LunRuntimeError(f"Required runtime executable not found: {argv[0]}", "RuntimeError") from exc
        except asyncio.TimeoutError as exc:
            if "process" in locals() and process.returncode is None:
                process.kill()
                await process.wait()
            raise LunRuntimeError(f"Polyglot process exceeded {timeout:g}s timeout.", "TimeoutError") from exc
        except OSError as exc:
            raise LunRuntimeError(f"Could not start polyglot process: {exc}", "RuntimeError") from exc

        result = {
            "stdout": stdout.decode("utf-8", errors="replace"),
            "stderr": stderr.decode("utf-8", errors="replace"),
            "exit_code": process.returncode,
        }
        if process.returncode != 0:
            detail = result["stderr"].strip() or result["stdout"].strip() or "no output"
            raise LunRuntimeError(
                f"Polyglot process exited with status {process.returncode}: {detail}",
                "ProcessError",
            )
        return result

    async def _run(
        runtime: str,
        script: str,
        input_data: Any = None,
        timeout: float = 30,
    ) -> dict[str, Any]:
        runtime = str(runtime).lower()
        target = _script_path(runtime, str(script))
        try:
            timeout_value = float(timeout)
        except (TypeError, ValueError) as exc:
            raise LunRuntimeError("Polyglot timeout must be a number.", "TypeError") from exc
        if not math.isfinite(timeout_value) or timeout_value <= 0 or timeout_value > 300:
            raise LunRuntimeError("Polyglot timeout must be greater than 0 and at most 300 seconds.", "ValueError")

        if runtime == "dotnet":
            executable = shutil.which("dotnet")
            if executable is None:
                raise LunRuntimeError("The .NET SDK is required to run C# projects.", "RuntimeError")
            argv = [executable, "run", "--project", str(target), "--no-launch-profile"]
            process_env = {"DOTNET_ROLL_FORWARD": "Major"}
        elif runtime == "go":
            executable = shutil.which("go")
            if executable is None:
                raise LunRuntimeError("The Go toolchain is required to run Go scripts.", "RuntimeError")
            argv = [executable, "run", str(target)]
            process_env = None
        elif runtime == "node":
            executable = shutil.which("node")
            if executable is None:
                raise LunRuntimeError("Node.js is required to run JavaScript scripts.", "RuntimeError")
            argv = [executable, str(target)]
            process_env = None
        else:
            compiler = shutil.which("c++") or shutil.which("g++")
            if compiler is None:
                raise LunRuntimeError("A C++ compiler (c++ or g++) is required to run C++ scripts.", "RuntimeError")
            with tempfile.TemporaryDirectory(prefix="lun-cpp-") as build_dir:
                binary = Path(build_dir) / ("program.exe" if os.name == "nt" else "program")
                compile_result = await _run_process(
                    [compiler, "-std=c++17", str(target), "-o", str(binary)],
                    interp.base_dir,
                    None,
                    timeout_value,
                )
                if compile_result["exit_code"] != 0:
                    return compile_result
                return await _run_process([str(binary)], interp.base_dir, input_data, timeout_value)
        return await _run_process(argv, interp.base_dir, input_data, timeout_value, process_env)

    return {"run": _run}


def _build_regex_module(_interp: Interpreter) -> dict[str, Any]:
    def _compile(pattern: str) -> re.Pattern[str]:
        try:
            return re.compile(str(pattern))
        except re.error as exc:
            raise LunRuntimeError(f"Invalid regex {pattern!r}: {exc}", "RegexError") from exc

    def _match_dict(m: re.Match[str] | None) -> dict[str, Any] | None:
        if m is None:
            return None
        return {
            "match": m.group(0),
            "groups": list(m.groups()),
            "start": m.start(),
            "end": m.end(),
        }

    def _find_all(pattern: str, text: str) -> list[Any]:
        res = _compile(pattern).findall(str(text))
        return [list(item) if isinstance(item, tuple) else item for item in res]

    return {
        "test": lambda pattern, text: bool(_compile(pattern).search(str(text))),
        "match": lambda pattern, text: _match_dict(_compile(pattern).match(str(text))),
        "search": lambda pattern, text: _match_dict(_compile(pattern).search(str(text))),
        "find_all": _find_all,
        "replace": lambda pattern, repl, text, count=0: _compile(pattern).sub(str(repl), str(text), count=int(count)),
        "split": lambda pattern, text, maxsplit=0: _compile(pattern).split(str(text), maxsplit=int(maxsplit)),
        "escape": lambda text: re.escape(str(text)),
    }


def _build_fs_module(interp: Interpreter) -> dict[str, Any]:
    def _resolve(p: str) -> Path:
        path = Path(p)
        return path if path.is_absolute() else (interp.base_dir / path)

    def _fs_call(fn: Callable[[], Any]) -> Any:
        try:
            return fn()
        except (OSError, UnicodeDecodeError) as exc:
            raise LunRuntimeError(f"Filesystem error: {exc}", type(exc).__name__) from exc

    def _read(p: str) -> str:
        return _fs_call(lambda: _resolve(p).read_text(encoding="utf-8"))

    def _write(p: str, data: Any) -> int:
        def _do() -> int:
            target = _resolve(p)
            target.parent.mkdir(parents=True, exist_ok=True)
            return target.write_text(lun_to_str(data), encoding="utf-8")
        return _fs_call(_do)

    def _append(p: str, data: Any) -> int:
        def _do() -> int:
            target = _resolve(p)
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("a", encoding="utf-8") as fh:
                return fh.write(lun_to_str(data))
        return _fs_call(_do)

    def _read_json(p: str, default: Any = None) -> Any:
        target = _resolve(p)
        if not target.exists():
            return default
        raw = _fs_call(lambda: target.read_text(encoding="utf-8"))
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise LunRuntimeError(f"Invalid JSON in {target}: {exc}", "JSONDecodeError") from exc

    def _write_json(p: str, data: Any, indent: int | None = 2) -> int:
        return _write(p, json.dumps(data, ensure_ascii=False, indent=indent))

    def _stat(p: str) -> dict[str, Any] | None:
        target = _resolve(p)
        if not target.exists():
            return None
        st = _fs_call(target.stat)
        return {
            "size": st.st_size,
            "modified": st.st_mtime,
            "is_file": target.is_file(),
            "is_dir": target.is_dir(),
        }

    def _mkdir(p: str) -> None:
        _fs_call(lambda: _resolve(p).mkdir(parents=True, exist_ok=True))

    def _list(p: str = ".") -> list[str]:
        return _fs_call(lambda: sorted(entry.name for entry in _resolve(p).iterdir()))

    def _remove(p: str) -> None:
        _fs_call(lambda: _resolve(p).unlink(missing_ok=True))

    return {
        "read": _read,
        "write": _write,
        "append": _append,
        "read_json": _read_json,
        "write_json": _write_json,
        "exists": lambda p: _resolve(p).exists(),
        "is_file": lambda p: _resolve(p).is_file(),
        "is_dir": lambda p: _resolve(p).is_dir(),
        "mkdir": _mkdir,
        "list": _list,
        "stat": _stat,
        "remove": _remove,
    }


def _merge_url_params(url: str, params: dict[str, Any] | None) -> str:
    if not params:
        return url
    parts = urllib.parse.urlsplit(url)
    query_items = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    for k, v in params.items():
        if isinstance(v, (list, tuple)):
            for item in v:
                query_items.append((str(k), str(item)))
        else:
            query_items.append((str(k), str(v)))
    merged_query = urllib.parse.urlencode(query_items)
    return urllib.parse.urlunsplit((parts.scheme, parts.netloc, parts.path, merged_query, parts.fragment))


def _decode_response_body(raw_bytes: bytes, headers: Any) -> tuple[str, Any]:
    charset = "utf-8"
    ct = ""
    if headers is not None:
        ct = (headers.get("Content-Type") or "").lower()
        header_charset = headers.get_content_charset() if hasattr(headers, "get_content_charset") else None
        if header_charset:
            charset = header_charset
    try:
        text = raw_bytes.decode(charset, errors="replace")
    except LookupError:
        text = raw_bytes.decode("utf-8", errors="replace")

    parsed: Any = None
    if "json" in ct:
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError:
            parsed = None
    return text, parsed


def _http_request_sync(
    method: str,
    url: str,
    body: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 15.0,
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    target_url = _merge_url_params(str(url), params)

    req_headers = dict(headers or {})
    if not any(k.lower() == "user-agent" for k in req_headers):
        req_headers["User-Agent"] = "lun/2.2.0 (+python-urllib)"

    data_bytes: bytes | None = None
    if body is not None:
        if isinstance(body, (dict, list)):
            data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
            if not any(k.lower() == "content-type" for k in req_headers):
                req_headers["Content-Type"] = "application/json"
        else:
            data_bytes = str(body).encode("utf-8")

    req = urllib.request.Request(target_url, data=data_bytes, headers=req_headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=float(timeout)) as resp:
            raw_text, parsed = _decode_response_body(resp.read(), resp.headers)
            return {
                "ok": 200 <= resp.status < 300,
                "status": resp.status,
                "text": raw_text,
                "json": parsed,
                "headers": dict(resp.headers.items()) if resp.headers else {},
            }
    except urllib.error.HTTPError as exc:
        raw_text, parsed = _decode_response_body(exc.read(), exc.headers)
        return {
            "ok": False,
            "status": exc.code,
            "text": raw_text,
            "json": parsed,
            "headers": dict(exc.headers.items()) if exc.headers else {},
        }
    except (urllib.error.URLError, TimeoutError, ValueError) as exc:
        return {
            "ok": False,
            "status": 0,
            "text": str(exc),
            "json": None,
            "headers": {},
            "error": str(exc),
        }


def _build_http_module(_interp: Interpreter) -> dict[str, Any]:
    return {
        "get": lambda url, headers=None, timeout=15.0, params=None: asyncio.to_thread(
            _http_request_sync, "GET", url, None, headers, timeout, params
        ),
        "post": lambda url, body=None, headers=None, timeout=15.0, params=None: asyncio.to_thread(
            _http_request_sync, "POST", url, body, headers, timeout, params
        ),
        "put": lambda url, body=None, headers=None, timeout=15.0, params=None: asyncio.to_thread(
            _http_request_sync, "PUT", url, body, headers, timeout, params
        ),
        "patch": lambda url, body=None, headers=None, timeout=15.0, params=None: asyncio.to_thread(
            _http_request_sync, "PATCH", url, body, headers, timeout, params
        ),
        "delete": lambda url, headers=None, timeout=15.0, params=None: asyncio.to_thread(
            _http_request_sync, "DELETE", url, None, headers, timeout, params
        ),
    }


_TERM_COLORS = {
    "black": 30,
    "red": 31,
    "green": 32,
    "yellow": 33,
    "blue": 34,
    "magenta": 35,
    "purple": 35,
    "cyan": 36,
    "white": 37,
    "gray": 90,
    "grey": 90,
    "bright_red": 91,
    "bright_green": 92,
    "bright_yellow": 93,
    "bright_blue": 94,
    "bright_magenta": 95,
    "bright_cyan": 96,
    "bright_white": 97,
    "indigo": 94,
    "lavender": 95,
    "sky": 96,
}


def _ansi_supported(stream: Any = None) -> bool:
    stream = sys.stdout if stream is None else stream
    mode = _COLOR_MODE.get()
    if mode == "never":
        return False
    if mode == "always":
        return True
    if os.getenv("NO_COLOR") is not None or os.getenv("TERM", "").lower() == "dumb":
        return False
    if os.getenv("FORCE_COLOR") not in (None, "", "0"):
        return True
    if not getattr(stream, "isatty", lambda: False)():
        return False
    if os.name == "nt":
        if os.getenv("WT_SESSION") or os.getenv("ANSICON") or os.getenv("TERM_PROGRAM"):
            return True
        try:
            import ctypes

            kernel32 = ctypes.windll.kernel32
            handle = kernel32.GetStdHandle(-11)
            mode = ctypes.c_uint()
            return bool(
                kernel32.GetConsoleMode(handle, ctypes.byref(mode))
                and kernel32.SetConsoleMode(handle, mode.value | 0x0004)
            )
        except (AttributeError, OSError):
            return False
    return True


def _term_style(
    text: Any,
    color: Any = None,
    bold: Any = False,
    *,
    stream: Any = None,
) -> str:
    value = lun_to_str(text)
    if not _ansi_supported(stream):
        return value
    codes: list[str] = []
    if bool(bold):
        codes.append("1")
    color_name = str(color or "").lower().replace(" ", "_")
    if color_name in _TERM_COLORS:
        codes.append(str(_TERM_COLORS[color_name]))
    elif re.fullmatch(r"#[0-9a-fA-F]{6}", color_name):
        red, green, blue = (int(color_name[i:i + 2], 16) for i in (1, 3, 5))
        codes.append(f"38;2;{red};{green};{blue}")
    if not codes:
        return value
    return f"\033[{';'.join(codes)}m{value}\033[0m"


def _build_term_module(_interp: Interpreter) -> dict[str, Any]:
    def _print_table(rows: Any) -> str:
        if not isinstance(rows, (list, tuple)):
            raise LunRuntimeError("term.print_table() expects a list of rows.", "TypeError")
        rendered: list[list[str]] = []
        for row in rows:
            if isinstance(row, dict):
                rendered.append([lun_to_str(v) for v in row.values()])
            elif isinstance(row, (list, tuple)):
                rendered.append([lun_to_str(v) for v in row])
            else:
                rendered.append([lun_to_str(row)])
        if not rendered:
            output = "(empty)"
        else:
            width_count = max(len(row) for row in rendered)
            widths = [
                max((len(row[i]) for row in rendered if i < len(row)), default=0)
                for i in range(width_count)
            ]
            line = "+-" + "-+-".join("-" * width for width in widths) + "-+"
            body = [
                "| " + " | ".join(
                    (row[i] if i < len(row) else "").ljust(widths[i])
                    for i in range(width_count)
                ) + " |"
                for row in rendered
            ]
            output = "\n".join([
                _term_style(line, "indigo"),
                _term_style(body[0], "sky", True),
                _term_style(line, "indigo"),
                *body[1:],
                _term_style(line, "indigo"),
            ])
        print(output)
        return output

    def _spinner(text: Any) -> str:
        output = f"{_term_style('⠋', 'cyan', True)} {lun_to_str(text)}"
        print(output)
        return output

    def _progress(current: Any, total: Any) -> str:
        total_value = max(0, int(total))
        current_value = max(0, int(current))
        ratio = 1.0 if total_value == 0 else min(1.0, current_value / total_value)
        width = 24
        filled = round(width * ratio)
        output = f"[{'█' * filled}{'░' * (width - filled)}] {ratio * 100:5.1f}%"
        print(output)
        return output

    def _box(title: Any, content: Any) -> str:
        heading = lun_to_str(title)
        lines = lun_to_str(content).splitlines() or [""]
        width = max(len(heading), *(len(line) for line in lines))
        heading_line = _term_style(
            f" {heading} {'─' * max(0, width - len(heading))}",
            "lavender",
            True,
        )
        output = "\n".join([
            f"╭─{heading_line}╮",
            *(f"│ {line.ljust(width)} │" for line in lines),
            f"╰{'─' * (width + 2)}╯",
        ])
        print(output)
        return output

    return {
        "print_table": _print_table,
        "spinner": _spinner,
        "progress": _progress,
        "box": _box,
        "style": _term_style,
        "color_enabled": lambda: _ansi_supported(),
    }


@dataclass
class _WebRequest:
    method: str
    path: str
    query: dict[str, Any]
    headers: dict[str, str]
    body: bytes
    params: dict[str, str] = field(default_factory=dict)

    async def json(self) -> Any:
        try:
            return json.loads(self.body.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise LunRuntimeError(f"Invalid JSON request body: {exc}", "JSONDecodeError") from exc

    async def text(self) -> str:
        return self.body.decode("utf-8", errors="replace")


class _WebResponse:
    def __init__(self) -> None:
        self.status_code = 200
        self.headers: dict[str, str] = {}
        self.body = b""
        self.sent = False

    def status(self, code: Any) -> _WebResponse:
        value = int(code)
        if not 100 <= value <= 599:
            raise LunRuntimeError("Response status must be between 100 and 599.", "ValueError")
        self.status_code = value
        return self

    def json(self, value: Any) -> None:
        self.headers["Content-Type"] = "application/json; charset=utf-8"
        self.body = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self.sent = True

    def html(self, value: Any) -> None:
        self.headers["Content-Type"] = "text/html; charset=utf-8"
        self.body = lun_to_str(value).encode("utf-8")
        self.sent = True

    def send(self, value: Any) -> None:
        self.headers.setdefault("Content-Type", "text/plain; charset=utf-8")
        self.body = lun_to_str(value).encode("utf-8")
        self.sent = True


class _WebModule:
    _MAX_BODY = 1_048_576
    _REASON = {
        200: "OK", 201: "Created", 202: "Accepted", 204: "No Content",
        301: "Moved Permanently", 302: "Found", 304: "Not Modified", 400: "Bad Request",
        404: "Not Found", 405: "Method Not Allowed", 413: "Payload Too Large",
        500: "Internal Server Error",
    }

    def __init__(self, interp: Interpreter) -> None:
        self.interp = interp
        self.routes: list[tuple[str, str, list[str], Any]] = []
        self.middleware: list[Any] = []
        self.static_mounts: list[tuple[str, Path]] = []

    @staticmethod
    def _segments(path: str) -> list[str]:
        return [part for part in path.strip("/").split("/") if part]

    def register_event(self, event: str, handler: Any, args: list[Any]) -> None:
        method = str(event).upper()
        if method not in {"GET", "POST", "PUT", "PATCH", "DELETE"}:
            raise LunRuntimeError(f"Unsupported web route method: {event}", "ValueError")
        if len(args) != 1 or not isinstance(args[0], str):
            raise LunRuntimeError(f"web.{event} route expects one path string.", "ArgumentError")
        route_path = "/" + args[0].strip("/")
        self.routes.append((method, route_path, self._segments(route_path), handler))

    def get(self, path: str, handler: Any = None) -> Any:
        return self._route_helper("GET", path, handler)

    def post(self, path: str, handler: Any = None) -> Any:
        return self._route_helper("POST", path, handler)

    def put(self, path: str, handler: Any = None) -> Any:
        return self._route_helper("PUT", path, handler)

    def delete(self, path: str, handler: Any = None) -> Any:
        return self._route_helper("DELETE", path, handler)

    def _route_helper(self, method: str, path: str, handler: Any) -> Any:
        if handler is None:
            return {"method": method.lower(), "path": str(path)}
        self.register_event(method.lower(), handler, [path])
        return handler

    def use(self, handler: Any) -> None:
        if not callable(handler) and not isinstance(handler, LunFunction):
            raise LunRuntimeError("web.use() expects a middleware function.", "TypeError")
        self.middleware.append(handler)

    def static(self, prefix: str, directory: str) -> None:
        mount = "/" + str(prefix).strip("/")
        root = Path(directory)
        if not root.is_absolute():
            root = self.interp.base_dir / root
        self.static_mounts.append((mount, root.resolve()))

    async def listen(self, port: Any = 8080, host: str = "127.0.0.1") -> None:
        try:
            port_num = int(port)
            server = await asyncio.start_server(self._handle_client, str(host), port_num)
        except (OSError, ValueError) as exc:
            raise LunRuntimeError(f"Could not start web server: {exc}", type(exc).__name__) from exc
        addresses = ", ".join(str(sock.getsockname()) for sock in server.sockets or [])
        print(f"[lun:web] Listening on http://{addresses}")
        async with server:
            await server.serve_forever()

    async def _read_request(self, reader: asyncio.StreamReader) -> _WebRequest:
        try:
            request_line = await asyncio.wait_for(reader.readline(), timeout=10)
            method, target, _version = request_line.decode("ascii").strip().split(" ", 2)
            headers: dict[str, str] = {}
            header_bytes = 0
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout=10)
                header_bytes += len(line)
                if header_bytes > 65_536:
                    raise ValueError("Request headers are too large")
                if line in (b"\r\n", b"\n", b""):
                    break
                key, value = line.decode("latin-1").split(":", 1)
                headers[key.strip().lower()] = value.strip()
            length = int(headers.get("content-length", "0"))
            if length < 0:
                raise ValueError("Invalid Content-Length")
            if length > self._MAX_BODY:
                raise OverflowError("Request body exceeds 1 MiB")
            body = await asyncio.wait_for(reader.readexactly(length), timeout=10) if length else b""
        except asyncio.IncompleteReadError as exc:
            raise ValueError("Request ended before the complete body was received") from exc
        except (UnicodeDecodeError, ValueError, asyncio.LimitOverrunError) as exc:
            raise ValueError(f"Malformed HTTP request: {exc}") from exc

        parts = urllib.parse.urlsplit(target)
        query: dict[str, Any] = {}
        for key, values in urllib.parse.parse_qs(parts.query, keep_blank_values=True).items():
            query[key] = values[0] if len(values) == 1 else values
        return _WebRequest(
            method.upper(),
            urllib.parse.unquote(parts.path or "/"),
            query,
            headers,
            body,
        )

    async def _find_route(self, request: _WebRequest) -> Any:
        path_parts = self._segments(request.path)
        for method, _path, route_parts, handler in self.routes:
            if method != request.method or len(route_parts) != len(path_parts):
                continue
            params: dict[str, str] = {}
            for expected, actual in zip(route_parts, path_parts, strict=True):
                if expected.startswith(":"):
                    params[expected[1:]] = actual
                elif expected != actual:
                    break
            else:
                request.params = params
                return handler
        return None

    async def _serve_static(self, request: _WebRequest, response: _WebResponse) -> bool:
        for prefix, root in self.static_mounts:
            if request.path != prefix and not request.path.startswith(prefix + "/"):
                continue
            relative = request.path[len(prefix):].lstrip("/") or "index.html"
            target = (root / relative).resolve()
            if not target.is_relative_to(root):
                response.status(404).send("Not Found")
                return True
            if not target.is_file():
                continue
            try:
                response.body = await asyncio.to_thread(target.read_bytes)
            except OSError as exc:
                raise LunRuntimeError(f"Could not read static file: {exc}", "OSError") from exc
            content_type, _encoding = mimetypes.guess_type(target.name)
            response.headers["Content-Type"] = f"{content_type or 'application/octet-stream'}"
            response.sent = True
            return True
        return False

    async def _dispatch(self, request: _WebRequest, response: _WebResponse) -> None:
        handler = await self._find_route(request)
        if handler is None and not await self._serve_static(request, response):
            response.status(404).send("Not Found")

        async def _invoke(index: int) -> None:
            if index < len(self.middleware):
                next_called = False

                async def _next() -> None:
                    nonlocal next_called
                    if next_called:
                        raise LunRuntimeError("Middleware next() may only be called once.", "MiddlewareError")
                    next_called = True
                    await _invoke(index + 1)

                await self.interp.invoke(self.middleware[index], [request, response, _next])
            elif handler is not None and not response.sent:
                await self.interp.invoke(handler, [request, response])

        await _invoke(0)
        if not response.sent:
            response.send("")

    async def _write_response(self, writer: asyncio.StreamWriter, response: _WebResponse) -> None:
        reason = self._REASON.get(response.status_code, "Response")
        body = b"" if response.status_code in {204, 304} else response.body
        reserved = {"content-length", "connection", "x-content-type-options"}
        headers = {
            str(key).lower(): str(value)
            for key, value in response.headers.items()
            if str(key).lower() not in reserved
        }
        headers.update({
            "content-length": str(len(body)),
            "connection": "close",
            "x-content-type-options": "nosniff",
        })
        head = f"HTTP/1.1 {response.status_code} {reason}\r\n"
        for key, value in headers.items():
            name, content = str(key), str(value)
            if not re.fullmatch(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+", name):
                raise ValueError(f"invalid header name {name!r}")
            if "\r" in content or "\n" in content:
                raise ValueError(f"invalid line break in {name!r} header")
            head += f"{name}: {content}\r\n"
        writer.write(head.encode("latin-1") + b"\r\n" + body)
        await writer.drain()

    async def _handle_client(
        self,
        reader: asyncio.StreamReader,
        writer: asyncio.StreamWriter,
    ) -> None:
        response = _WebResponse()
        try:
            request = await self._read_request(reader)
            await self._dispatch(request, response)
        except OverflowError as exc:
            response.status(413).send(str(exc))
        except LunRuntimeError as exc:
            if exc.error_type == "JSONDecodeError":
                response.status(400).send(exc.message)
            else:
                print(f"[lun:web:error] {type(exc).__name__}: {exc}", file=sys.stderr)
                response.status(500).send("Internal Server Error")
        except (ValueError, asyncio.TimeoutError) as exc:
            response.status(400).send(str(exc))
        except Exception as exc:
            print(f"[lun:web:error] {type(exc).__name__}: {exc}", file=sys.stderr)
            response.status(500).send("Internal Server Error")
        try:
            await self._write_response(writer, response)
        except (ConnectionError, OSError):
            pass
        except ValueError as exc:
            print(f"[lun:web:error] Invalid response header: {exc}", file=sys.stderr)
            fallback = _WebResponse()
            fallback.status(500).send("Internal Server Error")
            await self._write_response(writer, fallback)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except (ConnectionError, OSError):
                pass


def _build_web_module(interp: Interpreter) -> _WebModule:
    return _WebModule(interp)


class JsonStore:
    """Crash-safe persistent JSON key-value store with atomic writes."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.RLock()
        self._data: dict[str, Any] = {}
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    self._data = loaded
            except (json.JSONDecodeError, UnicodeDecodeError):
                backup = path.with_suffix(path.suffix + ".corrupt.bak")
                try:
                    backup.write_bytes(path.read_bytes())
                    print(f"[lun:warn] Corrupted JSON store backed up to {backup}")
                except OSError:
                    pass
                self._data = {}

    def _save(self, data: dict[str, Any] | None = None) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps(self._data if data is None else data, ensure_ascii=False, indent=2)
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=self.path.parent,
                prefix=f".{self.path.name}.",
                suffix=".tmp",
                delete=False,
            ) as tmp:
                tmp.write(payload)
                tmp.flush()
                try:
                    os.fsync(tmp.fileno())
                except OSError:
                    pass
                tmp_path = Path(tmp.name)
            os.replace(tmp_path, self.path)
        except Exception:
            if tmp_path is not None:
                tmp_path.unlink(missing_ok=True)
            raise

    def get(self, key: str, default: Any = None) -> Any:
        with self._lock:
            k = str(key)
            return copy.deepcopy(self._data[k]) if k in self._data else copy.deepcopy(default)

    def get_or_set(self, key: str, default: Any = None) -> Any:
        with self._lock:
            k = str(key)
            if k not in self._data:
                updated = copy.deepcopy(self._data)
                updated[k] = copy.deepcopy(default)
                self._save(updated)
                self._data = updated
            return copy.deepcopy(self._data[k])

    def has(self, key: str) -> bool:
        with self._lock:
            return str(key) in self._data

    def set(self, key: str, value: Any) -> Any:
        with self._lock:
            stored = copy.deepcopy(value)
            updated = copy.deepcopy(self._data)
            updated[str(key)] = stored
            self._save(updated)
            self._data = updated
            return copy.deepcopy(stored)

    def update(self, mapping: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if not isinstance(mapping, dict):
                raise LunRuntimeError("store.update() expects a dict.", "TypeError")
            updated = copy.deepcopy(self._data)
            for k, v in mapping.items():
                updated[str(k)] = copy.deepcopy(v)
            self._save(updated)
            self._data = updated
            return copy.deepcopy(self._data)

    def push(self, key: str, value: Any) -> list[Any]:
        with self._lock:
            k = str(key)
            updated = copy.deepcopy(self._data)
            existing = updated.get(k)
            if not isinstance(existing, list):
                existing = []
            existing.append(copy.deepcopy(value))
            updated[k] = existing
            self._save(updated)
            self._data = updated
            return copy.deepcopy(self._data[k])

    def inc(self, key: str, amount: int | float = 1) -> int | float:
        if not isinstance(amount, (int, float)) or isinstance(amount, bool):
            raise LunRuntimeError("store.inc() amount must be a number.", "TypeError")
        with self._lock:
            cur = self._data.get(str(key), 0)
            new_val = (cur if isinstance(cur, (int, float)) and not isinstance(cur, bool) else 0) + amount
            updated = copy.deepcopy(self._data)
            updated[str(key)] = new_val
            self._save(updated)
            self._data = updated
            return new_val

    def delete(self, key: str) -> bool:
        with self._lock:
            existed = str(key) in self._data
            if existed:
                updated = copy.deepcopy(self._data)
                updated.pop(str(key), None)
                self._save(updated)
                self._data = updated
            return existed

    def clear(self) -> None:
        with self._lock:
            updated: dict[str, Any] = {}
            self._save(updated)
            self._data = updated

    def keys(self) -> list[str]:
        with self._lock:
            return list(self._data.keys())

    def values(self) -> list[Any]:
        with self._lock:
            return copy.deepcopy(list(self._data.values()))

    def all(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._data)


def _build_store_module(interp: Interpreter) -> dict[str, Any]:
    def _open(filename: str = "lun_store.json") -> JsonStore:
        p = Path(filename)
        resolved = (p if p.is_absolute() else (interp.base_dir / p)).resolve()
        if resolved not in interp._store_cache:
            interp._store_cache[resolved] = JsonStore(resolved)
        return interp._store_cache[resolved]

    return {"open": _open}


class AsyncSqliteDB:
    """Zero-dependency async SQLite wrapper using stdlib sqlite3 + asyncio.to_thread."""

    def __init__(self, target: str | Path) -> None:
        self.is_memory = str(target) == ":memory:"
        self.path: str = ":memory:" if self.is_memory else str(Path(target))
        self._conn: sqlite3.Connection | None = None
        self._lock = threading.RLock()
        self._closed = False

    def _ensure_conn(self) -> sqlite3.Connection:
        if self._closed:
            raise LunRuntimeError("SQLite database connection is closed.", "DatabaseError")
        if self._conn is None:
            if not self.is_memory:
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(
                self.path,
                timeout=5.0,
                check_same_thread=False,
                isolation_level=None,  # autocommit prevents dangling cross-thread txns
            )
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA busy_timeout = 5000")
            if not self.is_memory:
                try:
                    conn.execute("PRAGMA journal_mode = WAL")
                except sqlite3.Error:
                    pass
            self._conn = conn
        return self._conn

    @staticmethod
    def _norm_params(params: Any) -> Any:
        if params is None:
            return ()
        if isinstance(params, (dict, list, tuple)):
            return params
        return (params,)

    def _exec_sync(self, sql: str, params: Any) -> dict[str, Any]:
        with self._lock:
            try:
                conn = self._ensure_conn()
                cur = conn.execute(str(sql), self._norm_params(params))
                try:
                    return {"changes": cur.rowcount, "last_id": cur.lastrowid}
                finally:
                    cur.close()
            except sqlite3.Error as exc:
                raise LunRuntimeError(f"SQLite error: {exc}", "DatabaseError") from exc

    def _execmany_sync(self, sql: str, rows: list[Any]) -> dict[str, Any]:
        if not isinstance(rows, (list, tuple)):
            raise LunRuntimeError("sqlite.executemany() expects a list of parameter rows.", "TypeError")
        with self._lock:
            try:
                conn = self._ensure_conn()
                norm_rows = [self._norm_params(r) for r in rows]
                cur = conn.executemany(str(sql), norm_rows)
                try:
                    return {"changes": cur.rowcount}
                finally:
                    cur.close()
            except sqlite3.Error as exc:
                raise LunRuntimeError(f"SQLite error: {exc}", "DatabaseError") from exc

    def _transaction_sync(self, statements: list[Any]) -> list[dict[str, Any]]:
        if not isinstance(statements, (list, tuple)):
            raise LunRuntimeError("sqlite.transaction() expects a list of statements.", "TypeError")
        with self._lock:
            conn = self._ensure_conn()
            results: list[dict[str, Any]] = []
            try:
                conn.execute("BEGIN IMMEDIATE")
                for item in statements:
                    if isinstance(item, str):
                        sql, params = item, ()
                    elif isinstance(item, (list, tuple)) and len(item) >= 1:
                        sql = str(item[0])
                        params = self._norm_params(item[1] if len(item) > 1 else None)
                    else:
                        raise LunRuntimeError(
                            "Each transaction item must be a SQL string or [sql, params].",
                            "TypeError",
                        )
                    cur = conn.execute(sql, params)
                    try:
                        results.append({"changes": cur.rowcount, "last_id": cur.lastrowid})
                    finally:
                        cur.close()
                conn.execute("COMMIT")
                return results
            except Exception as exc:
                try:
                    if conn.in_transaction:
                        conn.execute("ROLLBACK")
                except sqlite3.Error:
                    pass
                if isinstance(exc, LunRuntimeError):
                    raise
                raise LunRuntimeError(f"SQLite transaction error: {exc}", "DatabaseError") from exc

    def _fetch_one_sync(self, sql: str, params: Any) -> dict[str, Any] | None:
        with self._lock:
            try:
                conn = self._ensure_conn()
                cur = conn.execute(str(sql), self._norm_params(params))
                try:
                    row = cur.fetchone()
                    return dict(row) if row is not None else None
                finally:
                    cur.close()
            except sqlite3.Error as exc:
                raise LunRuntimeError(f"SQLite error: {exc}", "DatabaseError") from exc

    def _fetch_all_sync(self, sql: str, params: Any) -> list[dict[str, Any]]:
        with self._lock:
            try:
                conn = self._ensure_conn()
                cur = conn.execute(str(sql), self._norm_params(params))
                try:
                    return [dict(r) for r in cur.fetchall()]
                finally:
                    cur.close()
            except sqlite3.Error as exc:
                raise LunRuntimeError(f"SQLite error: {exc}", "DatabaseError") from exc

    def _fetch_val_sync(self, sql: str, params: Any, default: Any) -> Any:
        with self._lock:
            try:
                conn = self._ensure_conn()
                cur = conn.execute(str(sql), self._norm_params(params))
                try:
                    row = cur.fetchone()
                    return row[0] if row is not None else default
                finally:
                    cur.close()
            except sqlite3.Error as exc:
                raise LunRuntimeError(f"SQLite error: {exc}", "DatabaseError") from exc

    def _script_sync(self, script: str) -> bool:
        with self._lock:
            try:
                conn = self._ensure_conn()
                conn.executescript(str(script))
                return True
            except sqlite3.Error as exc:
                raise LunRuntimeError(f"SQLite error: {exc}", "DatabaseError") from exc

    def _close_sync(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
            self._closed = True

    async def execute(self, sql: str, params: Any = None) -> dict[str, Any]:
        return await asyncio.to_thread(self._exec_sync, sql, params)

    async def executemany(self, sql: str, rows: list[Any]) -> dict[str, Any]:
        return await asyncio.to_thread(self._execmany_sync, sql, rows)

    async def transaction(self, statements: list[Any]) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._transaction_sync, statements)

    async def fetch_one(self, sql: str, params: Any = None) -> dict[str, Any] | None:
        return await asyncio.to_thread(self._fetch_one_sync, sql, params)

    async def fetch_all(self, sql: str, params: Any = None) -> list[dict[str, Any]]:
        return await asyncio.to_thread(self._fetch_all_sync, sql, params)

    async def fetch_value(self, sql: str, params: Any = None, default: Any = None) -> Any:
        return await asyncio.to_thread(self._fetch_val_sync, sql, params, default)

    async def executescript(self, script: str) -> bool:
        return await asyncio.to_thread(self._script_sync, script)

    async def tables(self) -> list[str]:
        rows = await self.fetch_all(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
        )
        return [str(r["name"]) for r in rows]

    async def table_exists(self, name: str) -> bool:
        val = await self.fetch_value(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
            [str(name)],
        )
        return val is not None

    async def close(self) -> None:
        await asyncio.to_thread(self._close_sync)


def _build_sqlite_module(interp: Interpreter) -> dict[str, Any]:
    def _open(filename: str = "lun_data.db") -> AsyncSqliteDB:
        if str(filename) == ":memory:":
            return AsyncSqliteDB(":memory:")
        p = Path(filename)
        resolved = (p if p.is_absolute() else (interp.base_dir / p)).resolve()
        existing = interp._sqlite_cache.get(resolved)
        if existing is None or existing._closed:
            existing = AsyncSqliteDB(resolved)
            interp._sqlite_cache[resolved] = existing
        return existing

    async def _close_all() -> None:
        for db in list(interp._sqlite_cache.values()):
            try:
                await db.close()
            except Exception:
                pass
        interp._sqlite_cache.clear()

    return {"open": _open, "close_all": _close_all}


# ---------- Async Interpreter ----------
@dataclass
class Interpreter:
    base_dir: Path = field(default_factory=Path.cwd)
    globals: Env = field(default_factory=Env)
    modules: dict[str, Callable[[Interpreter], dict[str, Any]]] = field(default_factory=dict)
    _module_cache: dict[Path, dict[str, Any]] = field(default_factory=dict)
    _loading_modules: set[Path] = field(default_factory=set)
    _store_cache: dict[Path, JsonStore] = field(default_factory=dict)
    _sqlite_cache: dict[Path, AsyncSqliteDB] = field(default_factory=dict)
    _attached_discord_bot: Any = None

    def __post_init__(self) -> None:
        def _safe_range(*args: Any) -> list[int]:
            if not args:
                raise LunRuntimeError("range() expects at least 1 argument.", "ArgumentError")
            try:
                return list(range(*args))
            except TypeError as exc:
                raise LunRuntimeError(f"range() error: {exc}", "TypeError") from exc

        def _safe_len(obj: Any) -> int:
            try:
                return len(obj)
            except TypeError as exc:
                raise LunRuntimeError(f"len() error: {exc}", "TypeError") from exc

        self.globals.define("print", lambda *args: print(*(lun_to_str(a) for a in args)))
        self.globals.define("len", _safe_len)
        self.globals.define("str", lun_to_str)
        self.globals.define("int", int)
        self.globals.define("float", float)
        self.globals.define("bool", bool)
        self.globals.define("abs", abs)
        self.globals.define("min", min)
        self.globals.define("max", max)
        self.globals.define("round", round)
        self.globals.define("sum", sum)
        self.globals.define("sorted", sorted)
        self.globals.define("type", lambda x: "null" if x is None else type(x).__name__)
        self.globals.define("range", _safe_range)
        self.globals.define("keys", lambda d: list(d.keys()) if isinstance(d, dict) else [])
        self.globals.define("values", lambda d: list(d.values()) if isinstance(d, dict) else [])
        self.globals.define("env", lambda key, default=None: os.getenv(key, default))
        self.globals.define("sleep", lambda sec: asyncio.sleep(float(sec)))

        # Register built-in modules
        self.modules.update({
            "math": _build_math_module,
            "time": _build_time_module,
            "json": _build_json_module,
            "crypto": _build_crypto_module,
            "regex": _build_regex_module,
            "fs": _build_fs_module,
            "http": _build_http_module,
            "polyglot": _build_polyglot_module,
            "term": _build_term_module,
            "web": _build_web_module,
            "store": _build_store_module,
            "sqlite": _build_sqlite_module,
        })

        # Lazy-register Discord bridge so non-bot scripts run without discord.py
        def _lazy_discord(interp: Interpreter) -> dict[str, Any]:
            from .discord_bridge import build_discord_module
            return build_discord_module(interp)

        self.modules["discord"] = _lazy_discord

        # Load installed entry-point plugins and runtime-registered plugins
        from .plugin import load_plugins_into
        load_plugins_into(self)

    async def invoke(
        self,
        callee: Any,
        args: list[Any],
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        kwargs = kwargs or {}
        if isinstance(callee, LunFunction):
            return await callee.call(self, args, kwargs)
        if not callable(callee):
            raise LunRuntimeError(f"Value of type {type(callee).__name__!r} is not callable.", "TypeError")
        try:
            bound = inspect.signature(callee).bind(*args, **kwargs)
        except (TypeError, ValueError) as exc:
            raise LunRuntimeError(f"Invalid arguments: {exc}", "ArgumentError") from exc
        res = callee(*bound.args, **bound.kwargs)
        return await res if inspect.isawaitable(res) else res

    async def use_module(self, name: str) -> dict[str, Any]:
        if name not in self.modules:
            from .package_manager import ensure_python_plugin

            await ensure_python_plugin(self, name)
        if name not in self.modules:
            raise LunRuntimeError(f"Unknown lun module or plugin: {name}", "ImportError")
        return self.modules[name](self)

    @staticmethod
    def _callable_positional_count(fn: Any) -> int | None:
        try:
            params = list(inspect.signature(fn).parameters.values())
        except (TypeError, ValueError):
            return None
        return sum(
            1 for p in params
            if p.kind in (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
        )

    async def _invoke_callback(self, fn: Any, item: Any, idx: int) -> Any:
        if isinstance(fn, LunFunction):
            return await fn.call(self, [item, idx][:len(fn.params)])
        count = self._callable_positional_count(fn)
        return await self.invoke(fn, [item, idx] if (count is not None and count >= 2) else [item])

    async def _invoke_reducer(self, fn: Any, acc: Any, item: Any, idx: int) -> Any:
        if isinstance(fn, LunFunction):
            return await fn.call(self, [acc, item, idx][:len(fn.params)])
        count = self._callable_positional_count(fn)
        return await self.invoke(fn, [acc, item, idx] if (count is not None and count >= 3) else [acc, item])

    async def run(self, source: str, env: Env | None = None) -> None:
        stmts = Parser(tokenize(source)).parse()
        await self.exec_block(stmts, env or self.globals)

    async def run_file(self, path: Path) -> None:
        resolved = path.resolve()
        self.base_dir = resolved.parent
        _load_dotenv_fallback(self.base_dir / ".env")
        _load_dotenv_fallback(Path.cwd() / ".env")
        source = resolved.read_text(encoding="utf-8")
        token = _IMPORT_DIR.set(self.base_dir)
        try:
            await self.run(source)
        finally:
            _IMPORT_DIR.reset(token)
            await self.close_resources()

    async def close_resources(self) -> None:
        for db in list(self._sqlite_cache.values()):
            try:
                await db.close()
            except Exception:
                pass
        self._sqlite_cache.clear()

    async def exec_block(self, stmts: list[Any], env: Env) -> None:
        for stmt in stmts:
            await self.exec_stmt(stmt, env)

    @staticmethod
    def _read_member(obj: Any, name: str) -> Any:
        if obj is None:
            raise LunRuntimeError(f"Cannot read property {name!r} of null.", "TypeError")
        if isinstance(obj, (list, str)) and name == "length":
            return len(obj)
        if isinstance(obj, dict):
            if name in obj:
                return obj[name]
            if name == "length":
                return len(obj)
            return None
        try:
            return getattr(obj, name)
        except AttributeError as exc:
            raise LunRuntimeError(
                f"Object of type {type(obj).__name__!r} has no attribute {name!r}.",
                "AttributeError",
            ) from exc

    @staticmethod
    def _write_member(obj: Any, name: str, value: Any) -> None:
        if obj is None:
            raise LunRuntimeError(f"Cannot set property {name!r} on null.", "TypeError")
        if isinstance(obj, dict):
            obj[name] = value
        else:
            try:
                setattr(obj, name, value)
            except AttributeError as exc:
                raise LunRuntimeError(
                    f"Cannot set property {name!r} on {type(obj).__name__!r}: {exc}",
                    "AttributeError",
                ) from exc

    @staticmethod
    def _read_index(obj: Any, key: Any) -> Any:
        if obj is None:
            raise LunRuntimeError("Cannot index into null.", "TypeError")
        try:
            return obj.get(key) if isinstance(obj, dict) else obj[key]
        except (IndexError, TypeError, KeyError) as exc:
            raise LunRuntimeError(str(exc), type(exc).__name__) from exc

    @staticmethod
    def _write_index(obj: Any, key: Any, value: Any) -> None:
        if obj is None:
            raise LunRuntimeError("Cannot assign index on null.", "TypeError")
        try:
            obj[key] = value
        except (IndexError, TypeError, KeyError) as exc:
            raise LunRuntimeError(str(exc), type(exc).__name__) from exc

    async def _assign_target(self, target: Any, value: Any, env: Env) -> None:
        if isinstance(target, Var):
            env.assign(target.name, value)
        elif isinstance(target, Member):
            self._write_member(await self.eval_expr(target.obj, env), target.name, value)
        elif isinstance(target, Index):
            obj = await self.eval_expr(target.obj, env)
            key = await self.eval_expr(target.key, env)
            self._write_index(obj, key, value)
        else:
            raise LunRuntimeError("Invalid assignment target", "SyntaxError")

    async def _load_lun_file_module(self, rel_path: str) -> dict[str, Any]:
        cur_dir = _IMPORT_DIR.get() or self.base_dir
        target = (cur_dir / rel_path).resolve()
        if not target.exists() and target.suffix == "":
            alt = target.with_suffix(".lun")
            if alt.exists():
                target = alt
        if not target.exists():
            raise LunRuntimeError(f"Module file not found: {target}", "ImportError")
        if target in self._module_cache:
            return self._module_cache[target]
        if target in self._loading_modules:
            raise LunRuntimeError(f"Circular import detected while loading: {target.name}", "ImportError")

        mod_env = Env(self.globals)
        token = _IMPORT_DIR.set(target.parent)
        self._loading_modules.add(target)
        try:
            await self.run(target.read_text(encoding="utf-8"), mod_env)
        finally:
            self._loading_modules.discard(target)
            _IMPORT_DIR.reset(token)
        self._module_cache[target] = mod_env.vars
        return mod_env.vars

    async def exec_stmt(self, node: Any, env: Env) -> None:
        if isinstance(node, Use):
            if node.is_file:
                mod = await self._load_lun_file_module(node.module)
                bind_name = node.alias or Path(node.module).stem
                env.define(bind_name, mod)
            else:
                mod = await self.use_module(node.module)
                env.define(node.alias or node.module, mod)
        elif isinstance(node, Let):
            env.define(node.name, await self.eval_expr(node.expr, env), is_const=node.is_const)
        elif isinstance(node, AssignTarget):
            await self._assign_target(node.target, await self.eval_expr(node.expr, env), env)
        elif isinstance(node, CompoundAssign):
            # Evaluate target obj/key strictly once to avoid side-effect duplication
            if isinstance(node.target, Var):
                cur = env.get(node.target.name)
                rhs = await self.eval_expr(node.expr, env)
                env.assign(node.target.name, self._apply_binary(node.op, cur, rhs))
            elif isinstance(node.target, Member):
                obj = await self.eval_expr(node.target.obj, env)
                cur = self._read_member(obj, node.target.name)
                rhs = await self.eval_expr(node.expr, env)
                self._write_member(obj, node.target.name, self._apply_binary(node.op, cur, rhs))
            elif isinstance(node.target, Index):
                obj = await self.eval_expr(node.target.obj, env)
                key = await self.eval_expr(node.target.key, env)
                cur = self._read_index(obj, key)
                rhs = await self.eval_expr(node.expr, env)
                self._write_index(obj, key, self._apply_binary(node.op, cur, rhs))
            else:
                raise LunRuntimeError("Invalid compound assignment target", "SyntaxError")
        elif isinstance(node, FnDef):
            env.define(node.name, LunFunction(node.params, node.body, env, name=node.name))
        elif isinstance(node, On):
            target = env.get(node.target)
            spec_vals = [await self.eval_expr(a, env) for a in node.spec_args]
            handler = LunFunction(node.params, node.body, env, name=f"on.{node.event}")
            target.register_event(node.event, handler, spec_vals)
        elif isinstance(node, Return):
            val = await self.eval_expr(node.expr, env) if node.expr is not None else None
            raise _ReturnSignal(val)
        elif isinstance(node, Break):
            raise _BreakSignal()
        elif isinstance(node, Continue):
            raise _ContinueSignal()
        elif isinstance(node, Throw):
            val = await self.eval_expr(node.expr, env)
            raise LunRuntimeError(lun_to_str(val), "UserError")
        elif isinstance(node, TryCatch):
            try:
                await self.exec_block(node.try_body, env)
            except (_ReturnSignal, _BreakSignal, _ContinueSignal):
                raise
            except Exception as exc:
                catch_env = Env(env)
                if node.err_name:
                    err_obj = exc if isinstance(exc, LunRuntimeError) else LunRuntimeError(str(exc), type(exc).__name__)
                    catch_env.define(node.err_name, err_obj)
                await self.exec_block(node.catch_body, catch_env)
        elif isinstance(node, If):
            if await self.eval_expr(node.cond, env):
                await self.exec_block(node.then_body, env)
            elif node.else_body:
                await self.exec_block(node.else_body, env)
        elif isinstance(node, While):
            while await self.eval_expr(node.cond, env):
                try:
                    await self.exec_block(node.body, env)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
        elif isinstance(node, ForIn):
            for vn in node.var_names:
                if vn in env.vars and vn in env.consts:
                    raise LunRuntimeError(f"Cannot reassign const variable in for-loop: {vn}", "TypeError")
            iterable = await self.eval_expr(node.iterable, env)
            try:
                if len(node.var_names) == 2:
                    pairs: list[tuple[Any, ...]] = list(iterable.items()) if isinstance(iterable, dict) else list(enumerate(iterable))
                else:
                    pairs = [(item,) for item in iterable]
            except TypeError as exc:
                raise LunRuntimeError(f"Value of type {type(iterable).__name__!r} is not iterable.", "TypeError") from exc
            for vals in pairs:
                for vn, v in zip(node.var_names, vals):
                    env.define(vn, v)
                try:
                    await self.exec_block(node.body, env)
                except _ContinueSignal:
                    continue
                except _BreakSignal:
                    break
        elif isinstance(node, ExprStmt):
            await self.eval_expr(node.expr, env)
        else:
            raise LunRuntimeError(f"Unknown statement node: {node!r}", "RuntimeError")

    @staticmethod
    def _apply_binary(op: str, l: Any, r: Any) -> Any:
        try:
            if op == "+":
                return f"{lun_to_str(l)}{lun_to_str(r)}" if isinstance(l, str) or isinstance(r, str) else l + r
            if op == "-":
                return l - r
            if op == "*":
                return l * r
            if op == "/":
                return l / r
            if op == "%":
                return l % r
            if op == "**":
                return l ** r
            if op == "==":
                return l == r
            if op == "!=":
                return l != r
            if op == "<":
                return l < r
            if op == ">":
                return l > r
            if op == "<=":
                return l <= r
            if op == ">=":
                return l >= r
            if op == "in":
                return l in r
            if op == "not in":
                return l not in r
        except ZeroDivisionError as exc:
            raise LunRuntimeError("Division or modulo by zero.", "ZeroDivisionError") from exc
        except OverflowError as exc:
            raise LunRuntimeError("Numeric overflow.", "OverflowError") from exc
        except TypeError as exc:
            raise LunRuntimeError(f"Invalid operands for {op!r}: {exc}", "TypeError") from exc
        raise LunRuntimeError(f"Unknown operator: {op}")

    async def _eval_builtin_method(
        self,
        obj: Any,
        method: str,
        args: list[Any],
        kwargs: dict[str, Any] | None = None,
    ) -> Any:
        kwargs = kwargs or {}
        contracts: dict[tuple[type, str], tuple[tuple[str, ...], int]] = {}
        if isinstance(obj, list):
            contracts.update({
                (list, "push"): (("item",), 1),
                (list, "append"): (("item",), 1),
                (list, "unshift"): (("item",), 1),
                (list, "pop"): (("index",), 0),
                (list, "join"): (("separator",), 0),
                (list, "includes"): (("item",), 1),
                (list, "index_of"): (("item",), 1),
                (list, "sort"): (("descending",), 0),
                (list, "slice"): (("start", "end"), 0),
                (list, "map"): (("callback",), 1),
                (list, "filter"): (("callback",), 1),
                (list, "for_each"): (("callback",), 1),
                (list, "find"): (("callback",), 1),
                (list, "some"): (("callback",), 1),
                (list, "any"): (("callback",), 1),
                (list, "every"): (("callback",), 1),
                (list, "all"): (("callback",), 1),
                (list, "count"): (("target",), 1),
                (list, "reduce"): (("callback", "initial"), 1),
            })
        elif isinstance(obj, str):
            contracts.update({
                (str, "split"): (("separator", "maxsplit"), 0),
                (str, "replace"): (("old", "new", "count"), 2),
                (str, "replace_all"): (("old", "new", "count"), 2),
                (str, "starts_with"): (("text",), 1),
                (str, "ends_with"): (("text",), 1),
                (str, "includes"): (("text",), 1),
                (str, "index_of"): (("text",), 1),
                (str, "repeat"): (("count",), 1),
                (str, "pad_start"): (("length", "fill"), 1),
                (str, "pad_end"): (("length", "fill"), 1),
                (str, "slice"): (("start", "end"), 0),
            })
        elif isinstance(obj, dict):
            contracts.update({
                (dict, "has"): (("key",), 1),
                (dict, "get"): (("key", "default"), 1),
                (dict, "set"): (("key", "value"), 2),
                (dict, "remove"): (("key", "default"), 1),
                (dict, "pop"): (("key", "default"), 1),
                (dict, "merge"): (("other",), 0),
                (dict, "update"): (("other",), 1),
            })

        contract = contracts.get((type(obj), method))
        if kwargs:
            if contract is None:
                unknown = next(iter(kwargs))
                raise LunRuntimeError(
                    f"Method {method!r} got an unknown keyword argument {unknown!r}.",
                    "ArgumentError",
                )
            param_names, required_count = contract
            args = _bind_named_args(method, args, kwargs, param_names, required_count)
        if isinstance(obj, list):
            if method in ("push", "append"):
                _require_args(method, args, 1)
                obj.extend(args)
                return len(obj)
            if method == "unshift":
                _require_args(method, args, 1)
                for item in reversed(args):
                    obj.insert(0, item)
                return len(obj)
            if method == "pop":
                _require_args(method, args, 0, 1)
                if not obj:
                    raise LunRuntimeError("Cannot pop() from an empty list.", "IndexError")
                try:
                    return obj.pop(_to_int_arg(method, args[0])) if args else obj.pop()
                except IndexError as exc:
                    raise LunRuntimeError("List pop() index out of range.", "IndexError") from exc
            if method == "shift":
                if not obj:
                    raise LunRuntimeError("Cannot shift() from an empty list.", "IndexError")
                return obj.pop(0)
            if method == "join":
                _require_args(method, args, 0, 1)
                sep = str(args[0]) if args else ","
                return sep.join(lun_to_str(x) for x in obj)
            if method == "includes":
                _require_args(method, args, 1, 1)
                return args[0] in obj
            if method == "index_of":
                _require_args(method, args, 1, 1)
                try:
                    return obj.index(args[0])
                except ValueError:
                    return -1
            if method == "reverse":
                obj.reverse()
                return obj
            if method == "clear":
                obj.clear()
                return obj
            if method == "concat":
                out = list(obj)
                for item in args:
                    out.extend(item if isinstance(item, list) else [item])
                return out
            if method == "unique":
                seen_items: list[Any] = []
                for item in obj:
                    # Keep bool distinct from int (1 vs true, 0 vs false)
                    if not any(type(s) is type(item) and s == item for s in seen_items):
                        seen_items.append(item)
                return seen_items
            if method == "sort":
                _require_args(method, args, 0, 1)
                desc = bool(args[0]) if args else False
                try:
                    return sorted(obj, reverse=desc)
                except TypeError as exc:
                    raise LunRuntimeError(f"Cannot sort list elements: {exc}", "TypeError") from exc
            if method == "sum":
                try:
                    return sum(obj)
                except TypeError as exc:
                    raise LunRuntimeError(f"Cannot sum list elements: {exc}", "TypeError") from exc
            if method == "slice":
                _require_args(method, args, 0, 2)
                start = _to_int_arg(method, args[0]) if len(args) >= 1 and args[0] is not None else None
                end = _to_int_arg(method, args[1]) if len(args) >= 2 and args[1] is not None else None
                return obj[start:end]
            if method == "map":
                _require_args(method, args, 1, 1)
                return [await self._invoke_callback(args[0], item, idx) for idx, item in enumerate(obj)]
            if method == "filter":
                _require_args(method, args, 1, 1)
                out = []
                for idx, item in enumerate(obj):
                    if await self._invoke_callback(args[0], item, idx):
                        out.append(item)
                return out
            if method == "for_each":
                _require_args(method, args, 1, 1)
                for idx, item in enumerate(obj):
                    await self._invoke_callback(args[0], item, idx)
                return None
            if method == "find":
                _require_args(method, args, 1, 1)
                for idx, item in enumerate(obj):
                    if await self._invoke_callback(args[0], item, idx):
                        return item
                return None
            if method in ("some", "any"):
                _require_args(method, args, 1, 1)
                for idx, item in enumerate(obj):
                    if await self._invoke_callback(args[0], item, idx):
                        return True
                return False
            if method in ("every", "all"):
                _require_args(method, args, 1, 1)
                for idx, item in enumerate(obj):
                    if not await self._invoke_callback(args[0], item, idx):
                        return False
                return True
            if method == "count":
                _require_args(method, args, 1, 1)
                target = args[0]
                if callable(target) or isinstance(target, LunFunction):
                    total = 0
                    for idx, item in enumerate(obj):
                        if await self._invoke_callback(target, item, idx):
                            total += 1
                    return total
                return obj.count(target)
            if method == "reduce":
                _require_args(method, args, 1, 2)
                fn = args[0]
                if len(args) == 2:
                    acc = args[1]
                    start_idx = 0
                else:
                    if not obj:
                        raise LunRuntimeError("Cannot reduce() an empty list with no initial value.", "TypeError")
                    acc = obj[0]
                    start_idx = 1
                for idx in range(start_idx, len(obj)):
                    acc = await self._invoke_reducer(fn, acc, obj[idx], idx)
                return acc
        elif isinstance(obj, str):
            if method == "upper":
                return obj.upper()
            if method == "lower":
                return obj.lower()
            if method == "trim":
                return obj.strip()
            if method == "trim_start":
                return obj.lstrip()
            if method == "trim_end":
                return obj.rstrip()
            if method == "lines":
                return obj.splitlines()
            if method == "chars":
                return list(obj)
            if method == "is_empty":
                return obj.strip() == ""
            if method == "split":
                _require_args(method, args, 0, 2)
                if not args:
                    return obj.split()
                sep = str(args[0])
                maxsplit = _to_int_arg(method, args[1]) if len(args) == 2 else -1
                if sep == "":
                    if maxsplit >= 0 and maxsplit < len(obj):
                        return list(obj[:maxsplit]) + [obj[maxsplit:]]
                    return list(obj)
                return obj.split(sep, maxsplit)
            if method in ("replace", "replace_all"):
                _require_args(method, args, 2, 3)
                count = _to_int_arg(method, args[2]) if len(args) == 3 else -1
                return obj.replace(str(args[0]), str(args[1]), count)
            if method == "starts_with":
                _require_args(method, args, 1, 1)
                return obj.startswith(str(args[0]))
            if method == "ends_with":
                _require_args(method, args, 1, 1)
                return obj.endswith(str(args[0]))
            if method == "includes":
                _require_args(method, args, 1, 1)
                return str(args[0]) in obj
            if method == "index_of":
                _require_args(method, args, 1, 1)
                return obj.find(str(args[0]))
            if method == "repeat":
                _require_args(method, args, 1, 1)
                return obj * max(0, _to_int_arg(method, args[0]))
            if method == "pad_start":
                _require_args(method, args, 1, 2)
                fill = str(args[1]) if len(args) == 2 and str(args[1]) else " "
                return obj.rjust(_to_int_arg(method, args[0]), fill[0])
            if method == "pad_end":
                _require_args(method, args, 1, 2)
                fill = str(args[1]) if len(args) == 2 and str(args[1]) else " "
                return obj.ljust(_to_int_arg(method, args[0]), fill[0])
            if method == "slice":
                _require_args(method, args, 0, 2)
                start = _to_int_arg(method, args[0]) if len(args) >= 1 and args[0] is not None else None
                end = _to_int_arg(method, args[1]) if len(args) >= 2 and args[1] is not None else None
                return obj[start:end]
        elif isinstance(obj, dict):
            if method == "keys":
                return list(obj.keys())
            if method == "values":
                return list(obj.values())
            if method == "entries":
                return [[k, v] for k, v in obj.items()]
            if method == "has":
                _require_args(method, args, 1, 1)
                try:
                    return args[0] in obj
                except TypeError as exc:
                    raise LunRuntimeError(f"Unhashable dict key: {exc}", "TypeError") from exc
            if method == "get":
                _require_args(method, args, 1, 2)
                try:
                    return obj.get(args[0], args[1] if len(args) > 1 else None)
                except TypeError as exc:
                    raise LunRuntimeError(f"Unhashable dict key: {exc}", "TypeError") from exc
            if method == "set":
                _require_args(method, args, 2, 2)
                try:
                    obj[args[0]] = args[1]
                except TypeError as exc:
                    raise LunRuntimeError(f"Unhashable dict key: {exc}", "TypeError") from exc
                return args[1]
            if method in ("remove", "pop"):
                _require_args(method, args, 1, 2)
                try:
                    return obj.pop(args[0], args[1] if len(args) > 1 else None)
                except TypeError as exc:
                    raise LunRuntimeError(f"Unhashable dict key: {exc}", "TypeError") from exc
            if method == "clear":
                obj.clear()
                return obj
            if method == "merge":
                _require_args(method, args, 0, 1)
                merged = dict(obj)
                if args and args[0] is not None:
                    if not isinstance(args[0], dict):
                        raise LunRuntimeError("dict.merge() expects a dict.", "TypeError")
                    merged.update(args[0])
                return merged
            if method == "update":
                _require_args(method, args, 1, 1)
                if not isinstance(args[0], dict):
                    raise LunRuntimeError("dict.update() expects a dict.", "TypeError")
                obj.update(args[0])
                return obj
        raise LunRuntimeError(f"Object of type {type(obj).__name__!r} has no method {method!r}", "AttributeError")

    async def eval_expr(self, node: Any, env: Env) -> Any:
        if isinstance(node, Literal):
            return node.value
        if isinstance(node, TemplateExpr):
            chunks: list[str] = []
            for p_kind, p_val in node.parts:
                if p_kind == "str":
                    chunks.append(p_val)
                else:
                    chunks.append(lun_to_str(await self.eval_expr(p_val, env)))
            return "".join(chunks)
        if isinstance(node, ListLiteral):
            return [await self.eval_expr(e, env) for e in node.elements]
        if isinstance(node, DictLiteral):
            return {k: await self.eval_expr(v, env) for k, v in node.entries}
        if isinstance(node, Var):
            return env.get(node.name)
        if isinstance(node, FnExpr):
            return LunFunction(node.params, node.body, env)
        if isinstance(node, Member):
            return self._read_member(await self.eval_expr(node.obj, env), node.name)
        if isinstance(node, Index):
            obj = await self.eval_expr(node.obj, env)
            key = await self.eval_expr(node.key, env)
            return self._read_index(obj, key)
        if isinstance(node, Unary):
            val = await self.eval_expr(node.operand, env)
            try:
                return -val if node.op == "-" else (not val)
            except TypeError as exc:
                raise LunRuntimeError(f"Invalid operand for unary {node.op!r}: {exc}", "TypeError") from exc
        if isinstance(node, Binary):
            if node.op == "??":
                left = await self.eval_expr(node.left, env)
                return await self.eval_expr(node.right, env) if left is None else left
            if node.op == "and":
                left = await self.eval_expr(node.left, env)
                return await self.eval_expr(node.right, env) if left else left
            if node.op == "or":
                left = await self.eval_expr(node.left, env)
                return left if left else await self.eval_expr(node.right, env)
            l = await self.eval_expr(node.left, env)
            r = await self.eval_expr(node.right, env)
            return self._apply_binary(node.op, l, r)
        if isinstance(node, Call):
            if isinstance(node.callee, Member):
                obj = await self.eval_expr(node.callee.obj, env)
                if obj is None:
                    raise LunRuntimeError(f"Cannot call method {node.callee.name!r} on null.", "TypeError")
                args: list[Any] = []
                kwargs: dict[str, Any] = {}
                for arg in node.args:
                    value = await self.eval_expr(arg.value, env)
                    if arg.name is None:
                        if kwargs:
                            raise LunRuntimeError(
                                "Positional argument cannot follow keyword argument.",
                                "ArgumentError",
                            )
                        args.append(value)
                    else:
                        if arg.name in kwargs:
                            raise LunRuntimeError(
                                f"Duplicate keyword argument {arg.name!r}.",
                                "ArgumentError",
                            )
                        kwargs[arg.name] = value
                if isinstance(obj, (list, str)):
                    return await self._eval_builtin_method(obj, node.callee.name, args, kwargs)
                if isinstance(obj, dict):
                    if node.callee.name in obj and (
                        callable(obj[node.callee.name]) or isinstance(obj[node.callee.name], LunFunction)
                    ):
                        return await self.invoke(obj[node.callee.name], args, kwargs)
                    return await self._eval_builtin_method(obj, node.callee.name, args, kwargs)
                try:
                    attr = getattr(obj, node.callee.name)
                except AttributeError as exc:
                    raise LunRuntimeError(
                        f"Object of type {type(obj).__name__!r} has no method {node.callee.name!r}.",
                        "AttributeError",
                    ) from exc
                return await self.invoke(attr, args, kwargs)
            callee = await self.eval_expr(node.callee, env)
            args = []
            kwargs = {}
            for arg in node.args:
                value = await self.eval_expr(arg.value, env)
                if arg.name is None:
                    if kwargs:
                        raise LunRuntimeError(
                            "Positional argument cannot follow keyword argument.",
                            "ArgumentError",
                        )
                    args.append(value)
                else:
                    if arg.name in kwargs:
                        raise LunRuntimeError(
                            f"Duplicate keyword argument {arg.name!r}.",
                            "ArgumentError",
                        )
                    kwargs[arg.name] = value
            return await self.invoke(callee, args, kwargs)
        raise LunRuntimeError(f"Unknown AST node: {node!r}")
