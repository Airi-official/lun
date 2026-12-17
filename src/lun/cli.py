from __future__ import annotations

import argparse
import asyncio
import importlib.metadata
import importlib.util
import os
import sys
from pathlib import Path
from typing import Any

from .core import (
    ExprStmt,
    FnDef,
    ForIn,
    If,
    Interpreter,
    LunRuntimeError,
    LunSyntaxError,
    On,
    Parser,
    TryCatch,
    Use,
    While,
    lun_to_str,
    tokenize,
)
from .plugin import list_plugins
from .transpiler import to_ast_json, to_pretty_lun, to_python

LUN_VERSION = "2.2.0"

ENV_EXAMPLE = """# Copy this file to .env and fill in your real credentials.
# Never commit .env or hardcode tokens in .lun scripts.
DISCORD_TOKEN=your_discord_bot_token_here
# Optional: set a test server ID for instant slash command syncing during development
DEV_GUILD_ID=
"""

STARTER_BOT = r"""use discord
use store
use time

const ui = discord.ui
const db = store.open("bot_data.json")
const bot = discord.bot("!", {
    intents: {
        // Privileged intent: required only for prefix commands like !ping.
        // Enable it in the Discord Developer Portal if kept true.
        message_content: true,
        members: false
    }
})

fn build_panel(user) {
    let clicks = db.get("clicks", 0)
    let theme = db.get(`theme:${user.id}`, "#5865F2")
    return ui.container([
        ui.section([
            ui.text("## LunBOT v2.2 Dashboard"),
            ui.text(`Hello ${user.mention}! Total clicks: **${clicks}**`)
        ], ui.thumbnail(user.avatar_url, `${user.name} avatar`)),
        ui.separator(true, "small"),
        ui.text(`-# UTC ${time.iso().slice(0, 19).replace("T", " ")}`),
        ui.row([
            ui.button("Click +1", {
                id: "dash:click",
                style: "primary",
                emoji: "✨"
            }),
            ui.button("Feedback", {
                id: "dash:feedback",
                style: "success",
                emoji: "📝"
            }),
            ui.link_button("Discord Docs", "https://discord.com/developers/docs")
        ]),
        ui.row([
            ui.select("Choose an accent theme...", [
                { label: "Discord Indigo", value: "#5865F2", description: "Classic blurple" },
                { label: "Emerald Mint", value: "#2ECC71", description: "Fresh green" },
                { label: "Midnight Slate", value: "#2B2D31", description: "Minimal dark" }
            ], {
                id: "dash:theme"
            })
        ])
    ], { accent: theme })
}

const feedback_modal = ui.modal("Send Feedback", [
    ui.input("Topic", { id: "topic", placeholder: "Bug / Feature / Idea", max: 80 }),
    ui.input("Details", { id: "details", style: "paragraph", max: 500 })
], {
    id: "feedback:modal"
})

on bot.ready() {
    print(`[lun] LunBOT online as ${bot.user} | Native LayoutView: ${discord.has_native_v2}`)
    bot.set_status("LunBOT v2.2", "watching", "online")
}

on bot.loop(60) () {
    bot.set_status(`${bot.guild_count} servers | ${bot.latency_ms}ms`, "watching", "online")
}

on bot.error(err) {
    print(`[lun:hook] ${err.type} (${err.code}): ${err.message}`)
}

// Prefix command (!ping)
on bot.command("ping") (ctx) {
    ctx.reply(`Pong! Latency: \`${bot.latency_ms}ms\``)
}

// Slash command with Components V2 dashboard
on bot.slash("panel", "Open the LunBOT Components V2 panel") (ctx) {
    ctx.defer(false)
    ctx.send_v2(build_panel(ctx.author))
}

// Persistent component handlers (survive bot restarts)
on bot.button("dash:click") (ctx) {
    ctx.defer_update()
    let wait = bot.check_cooldown(`click:${ctx.author.id}`, 2)
    if (wait > 0) {
        ctx.followup_v2(ui.container([ui.text(`Please wait \`${wait}s\` before clicking again.`)], { accent: "#E67E22" }), true)
        return
    }
    db.inc("clicks", 1)
    ctx.update_v2(build_panel(ctx.author))
}

on bot.button("dash:feedback") (ctx) {
    // Do not call defer() before show_modal()
    ctx.show_modal(feedback_modal)
}

on bot.select("dash:theme") (ctx) {
    ctx.defer_update()
    if (ctx.values.length > 0) {
        db.set(`theme:${ctx.author.id}`, ctx.values[0])
    }
    ctx.update_v2(build_panel(ctx.author))
}

on bot.modal("feedback:modal") (ctx) {
    let topic = ctx.field("topic").trim()
    let details = ctx.field("details").trim()
    if (topic == "" || details == "") {
        ctx.reply("Please fill out both Topic and Details.", true)
        return
    }
    let count = db.inc("feedback_count", 1)
    ctx.reply(`Thanks ${ctx.author.name}! Saved #${count} [${topic}]: ${details}`, true)
}

// Slash command with typed options
on bot.slash("greet", "Greet someone", {
    user: { type: "member", description: "User to greet", required: true },
    note: { type: "str", description: "Optional note", required: false }
}) (ctx, user, note) {
    ctx.defer(false)
    let msg = note
    if (msg == null || msg.trim() == "") {
        msg = "Welcome!"
    }
    ctx.reply(`Hello ${user.mention}! ${msg}`)
}

const token = env("DISCORD_TOKEN")
if (token == null || token == "") {
    print("[lun:error] Missing DISCORD_TOKEN. Configure it in your .env file.")
} else {
    bot.start(token, env("DEV_GUILD_ID"))
}
"""

MINIMAL_BOT = r"""use discord

const ui = discord.ui
const bot = discord.bot("!", {
    intents: {
        // Slash-only bot: privileged intents stay disabled (Least Privilege)
        message_content: false,
        members: false
    }
})

on bot.ready() {
    print(`[lun] Online as ${bot.user}`)
}

on bot.slash("ping", "Check bot latency") (ctx) {
    ctx.defer(true)
    ctx.send_v2(ui.container([
        ui.text(`### Pong!\nLatency: \`${bot.latency_ms}ms\``)
    ]), true)
}

const token = env("DISCORD_TOKEN")
if (token == null || token == "") {
    print("[lun:error] Missing DISCORD_TOKEN. Configure it in your .env file.")
} else {
    bot.start(token, env("DEV_GUILD_ID"))
}
"""

SCRIPT_TEMPLATE = r"""use math
use time

fn greet(name) {
    return `Hello, ${name}! (UTC ${time.iso().slice(0, 19).replace("T", " ")})`
}

print(greet("lun"))
print(`Random number: ${math.randint(1, 100)}`)
"""

TEMPLATES = {
    "bot": STARTER_BOT,
    "minimal": MINIMAL_BOT,
    "script": SCRIPT_TEMPLATE,
}


# ---------- Project Inspection & Watch Helpers ----------
def _collect_local_uses(stmts: list[Any]) -> list[str]:
    found: list[str] = []

    def _walk(nodes: list[Any]) -> None:
        for node in nodes:
            if isinstance(node, Use) and node.is_file:
                found.append(node.module)
            elif isinstance(node, (FnDef, On, While, ForIn)):
                _walk(node.body)
            elif isinstance(node, If):
                _walk(node.then_body)
                _walk(node.else_body)
            elif isinstance(node, TryCatch):
                _walk(node.try_body)
                _walk(node.catch_body)

    _walk(stmts)
    return found


def check_project(entry: Path) -> tuple[list[Path], int, list[tuple[Path, str]]]:
    """Parse entry file and recursively check imported local .lun modules."""
    visited: list[Path] = []
    seen: set[Path] = set()
    errors: list[tuple[Path, str]] = []
    entry_stmts = 0

    def _visit(path: Path, is_entry: bool = False) -> None:
        nonlocal entry_stmts
        resolved = path.resolve()
        if not resolved.exists() and resolved.suffix == "":
            alt = resolved.with_suffix(".lun")
            if alt.exists():
                resolved = alt
        if resolved in seen:
            return
        seen.add(resolved)
        if not resolved.exists():
            errors.append((resolved, "File not found"))
            return
        visited.append(resolved)
        try:
            source = resolved.read_text(encoding="utf-8")
            stmts = Parser(tokenize(source)).parse()
            if is_entry:
                entry_stmts = len(stmts)
        except Exception as exc:
            errors.append((resolved, f"{type(exc).__name__}: {exc}"))
            return

        for rel_import in _collect_local_uses(stmts):
            _visit(resolved.parent / rel_import)

    _visit(entry, is_entry=True)
    return visited, entry_stmts, errors


def _snapshot_mtimes(paths: list[Path]) -> dict[Path, int]:
    snap: dict[Path, int] = {}
    for p in paths:
        try:
            snap[p] = p.stat().st_mtime_ns
        except OSError:
            snap[p] = -1
    return snap


async def _run_with_watch(entry: Path, poll_interval: float = 1.0) -> int:
    entry = entry.resolve()
    files, _, errors = check_project(entry)
    if errors:
        for path, msg in errors:
            print(f"[lun:error] {path}: {msg}")
        return 1

    print(f"[lun:watch] Watching {len(files)} file(s) (Ctrl+C to stop)...")
    tracked_files = files
    last_snap = _snapshot_mtimes(tracked_files)
    active_task = asyncio.create_task(Interpreter().run_file(entry))

    try:
        while True:
            await asyncio.sleep(poll_interval)
            cur_snap = _snapshot_mtimes(tracked_files)
            if cur_snap == last_snap:
                continue

            changed = [p.name for p, mtime in cur_snap.items() if last_snap.get(p) != mtime]
            print(f"\n[lun:watch] Change detected: {', '.join(changed)}")
            last_snap = cur_snap

            new_files, _, new_errors = check_project(entry)
            if new_errors:
                for path, msg in new_errors:
                    print(f"[lun:watch] Reload skipped ({path.name}): {msg}")
                continue

            tracked_files = new_files
            last_snap = _snapshot_mtimes(tracked_files)
            if not active_task.done():
                active_task.cancel()
                try:
                    await active_task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    print(f"[lun:watch] Previous run exited with {type(exc).__name__}: {exc}")

            print("[lun:watch] Restarting runtime...")
            active_task = asyncio.create_task(Interpreter().run_file(entry))
    finally:
        if not active_task.done():
            active_task.cancel()
            try:
                await active_task
            except (asyncio.CancelledError, Exception):
                pass


# ---------- REPL Helpers ----------
def _is_block_incomplete(source: str) -> bool:
    """Return True if braces/parens/brackets, strings, or block comments are still open."""
    i, n = 0, len(source)
    depth = 0
    in_quote: str | None = None
    in_block_comment = False

    while i < n:
        ch = source[i]
        if in_block_comment:
            if source[i : i + 2] == "*/":
                in_block_comment = False
                i += 2
                continue
            i += 1
            continue
        if in_quote is not None:
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == in_quote:
                in_quote = None
            i += 1
            continue
        if source[i : i + 2] == "//":
            while i < n and source[i] != "\n":
                i += 1
            continue
        if source[i : i + 2] == "/*":
            in_block_comment = True
            i += 2
            continue
        if ch in ('"', "'", "`"):
            in_quote = ch
            i += 1
            continue
        if ch in ("{", "(", "["):
            depth += 1
        elif ch in ("}", ")", "]"):
            depth = max(0, depth - 1)
        i += 1

    return depth > 0 or in_quote is not None or in_block_comment


async def _run_repl() -> int:
    interp = Interpreter()
    print(f"lun v{LUN_VERSION} REPL (type ':help' for commands, 'exit' to quit)")
    buffer_lines: list[str] = []

    while True:
        prompt = "...  " if buffer_lines else "lun> "
        try:
            line = input(prompt)
        except EOFError:
            print()
            break
        except KeyboardInterrupt:
            print()
            if buffer_lines:
                buffer_lines.clear()
                continue
            break

        stripped = line.strip()
        if not buffer_lines:
            if stripped.lower() in ("exit", "quit", ":exit", ":quit"):
                break
            if stripped == ":help":
                print("REPL commands:")
                print("  :help           Show this help")
                print("  :vars           List defined variables")
                print("  :load <file>    Run a .lun file in this session")
                print("  :reset          Clear session state")
                print("  :exit / exit    Quit REPL")
                continue
            if stripped == ":vars":
                for name, val in interp.globals.vars.items():
                    if not callable(val):
                        print(f"  {name} = {lun_to_str(val)}")
                continue
            if stripped == ":reset":
                interp = Interpreter()
                print("[repl] Session reset.")
                continue
            if stripped.startswith(":load "):
                target = Path(stripped[6:].strip())
                try:
                    await interp.run_file(target)
                    print(f"[repl] Loaded {target}")
                except Exception as exc:
                    print(f"[error] {type(exc).__name__}: {exc}")
                continue
            if not stripped:
                continue

        if buffer_lines and not stripped:
            # Blank line submits/cancels lingering incomplete buffer
            source = "\n".join(buffer_lines)
            buffer_lines.clear()
        else:
            buffer_lines.append(line)
            source = "\n".join(buffer_lines)
            if _is_block_incomplete(source):
                continue
            buffer_lines.clear()

        try:
            stmts = Parser(tokenize(source)).parse()
            if len(stmts) == 1 and isinstance(stmts[0], ExprStmt):
                result = await interp.eval_expr(stmts[0].expr, interp.globals)
                if result is not None:
                    print(lun_to_str(result))
            else:
                await interp.exec_block(stmts, interp.globals)
        except Exception as exc:
            print(f"[error] {type(exc).__name__}: {exc}")
    return 0


# ---------- Environment Diagnostics ----------
def _pkg_status(dist_name: str, import_name: str) -> str:
    if importlib.util.find_spec(import_name) is None:
        return "missing"
    try:
        ver = importlib.metadata.version(dist_name)
        return f"installed (v{ver})"
    except importlib.metadata.PackageNotFoundError:
        return "installed"


def _cmd_doctor() -> int:
    root = Path(__file__).resolve().parent
    print(f"lun v{LUN_VERSION} Doctor")
    print(f"  Python:         {sys.version.split()[0]} ({sys.executable})")
    print(f"  Package dir:    {root}")

    for filename in ("core.py", "discord_bridge.py", "transpiler.py", "cli.py", "plugin.py"):
        status = "OK" if (root / filename).exists() else "MISSING"
        print(f"  File {filename:<18} {status}")

    discord_status = _pkg_status("discord.py", "discord")
    print(f"  discord.py:     {discord_status}")
    if discord_status != "missing":
        try:
            import discord
            print(f"  LayoutView V2:  {hasattr(discord.ui, 'LayoutView')}")
        except Exception as exc:
            print(f"  LayoutView V2:  error ({exc})")

    print(f"  python-dotenv:  {_pkg_status('python-dotenv', 'dotenv')}")
    print(f"  aiohttp:        {_pkg_status('aiohttp', 'aiohttp')}")

    plugins = list_plugins()
    if plugins:
        names = ", ".join(p["name"] for p in plugins)
        print(f"  Plugins:        {len(plugins)} ({names})")
    else:
        print("  Plugins:        0 installed")

    env_file = Path(".env")
    print(f"  .env file:      {'found' if env_file.exists() else 'not found'}")
    print(f"  DISCORD_TOKEN:  {'set' if os.getenv('DISCORD_TOKEN') else 'missing'}")
    print(f"  DEV_GUILD_ID:   {'set' if os.getenv('DEV_GUILD_ID') else 'not set (global sync)'}")
    return 0


def _cmd_plugins() -> int:
    plugins = list_plugins()
    if not plugins:
        print("[lun] No external plugins installed.")
        return 0
    for item in plugins:
        print(f"  - {item['name']} [{item['kind']}] ({item['source']})")
    return 0


# ---------- Subcommand Handlers ----------
def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.file)
    if target.exists() and not args.force:
        print(f"[lun] {target} already exists (use --force to overwrite).")
        return 1
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(TEMPLATES[args.template], encoding="utf-8")
    print(f"[lun] Created {args.template} template: {target}")

    if args.env:
        env_ex = target.parent / ".env.example"
        if not env_ex.exists() or args.force:
            env_ex.write_text(ENV_EXAMPLE, encoding="utf-8")
            print(f"[lun] Created {env_ex}")
        else:
            print(f"[lun] {env_ex} already exists (skipped).")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    entry = Path(args.file)
    files, stmt_count, errors = check_project(entry)
    if errors:
        for path, msg in errors:
            print(f"[lun:error] {path}: {msg}")
        return 1
    extra = f" + {len(files) - 1} imported module(s)" if len(files) > 1 else ""
    print(f"[lun] OK: {entry} ({stmt_count} top-level statements{extra})")
    return 0


def _cmd_run(args: argparse.Namespace) -> int:
    entry = Path(args.file)
    if not entry.exists():
        print(f"[lun:error] File not found: {entry}")
        return 1
    if args.watch:
        return asyncio.run(_run_with_watch(entry, poll_interval=args.interval))
    asyncio.run(Interpreter().run_file(entry))
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    src_path = Path(args.file)
    if not src_path.exists():
        print(f"[lun:error] File not found: {src_path}")
        return 1
    source = src_path.read_text(encoding="utf-8")

    fmt = args.to
    if fmt == "python":
        result = to_python(source)
        default_ext = ".py"
    elif fmt == "ast":
        result = to_ast_json(source)
        default_ext = ".ast.json"
    else:
        result = to_pretty_lun(source)
        default_ext = ".formatted.lun"

    dest = Path(args.output) if args.output else src_path.with_suffix(default_ext)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(result, encoding="utf-8")
    print(f"[lun] Built {src_path} -> {dest} ({len(result.splitlines())} lines)")
    return 0


def _cmd_fmt(args: argparse.Namespace) -> int:
    src_path = Path(args.file)
    if not src_path.exists():
        print(f"[lun:error] File not found: {src_path}")
        return 1
    source = src_path.read_text(encoding="utf-8")
    formatted = to_pretty_lun(source)

    if args.check:
        if source != formatted:
            print(f"[lun:fmt] Needs formatting: {src_path}")
            return 1
        print(f"[lun:fmt] Already formatted: {src_path}")
        return 0

    if args.write:
        src_path.write_text(formatted, encoding="utf-8")
        print(f"[lun:fmt] Formatted in place: {src_path}")
        return 0

    if args.output:
        dest = Path(args.output)
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(formatted, encoding="utf-8")
        print(f"[lun:fmt] Wrote formatted output: {dest}")
        return 0

    print(formatted, end="")
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    async def _run_once() -> None:
        interp = Interpreter()
        stmts = Parser(tokenize(args.code)).parse()
        if len(stmts) == 1 and isinstance(stmts[0], ExprStmt):
            res = await interp.eval_expr(stmts[0].expr, interp.globals)
            if res is not None:
                print(lun_to_str(res))
        else:
            await interp.exec_block(stmts, interp.globals)

    asyncio.run(_run_once())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lun",
        description=f"lun v{LUN_VERSION} CLI — run, check, format, and build .lun scripts",
    )
    parser.add_argument("-v", "--version", action="version", version=f"lun v{LUN_VERSION}")

    sub = parser.add_subparsers(dest="command")

    p_init = sub.add_parser("init", help="Create a starter .lun file")
    p_init.add_argument("file", nargs="?", default="bot.lun", help="Destination path (default: bot.lun)")
    p_init.add_argument("--template", choices=tuple(TEMPLATES), default="bot", help="Starter template")
    p_init.add_argument("--env", action="store_true", help="Also generate .env.example")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing files")

    p_run = sub.add_parser("run", help="Run a .lun script or Discord bot")
    p_run.add_argument("file", help="Path to .lun file")
    p_run.add_argument("--watch", action="store_true", help="Auto-reload when .lun files change")
    p_run.add_argument("--interval", type=float, default=1.0, help="Watch poll interval in seconds")

    p_check = sub.add_parser("check", help="Check syntax of a .lun file and its local imports")
    p_check.add_argument("file", help="Path to .lun file")

    p_build = sub.add_parser("build", help="Transpile/export a .lun file")
    p_build.add_argument("file", help="Path to .lun file")
    p_build.add_argument("--to", choices=("python", "ast", "lun"), default="python", help="Target format")
    p_build.add_argument("-o", "--output", help="Output file path")

    p_fmt = sub.add_parser("fmt", help="Format a .lun file")
    p_fmt.add_argument("file", help="Path to .lun file")
    p_fmt.add_argument("-w", "--write", action="store_true", help="Format file in place")
    p_fmt.add_argument("-o", "--output", help="Write formatted output to another file")
    p_fmt.add_argument("--check", action="store_true", help="Exit with code 1 if file is not formatted")

    p_eval = sub.add_parser("eval", help="Execute a quick inline .lun snippet")
    p_eval.add_argument("code", help="LunBOT code string")

    sub.add_parser("repl", help="Launch interactive lun REPL")
    sub.add_parser("doctor", help="Inspect Python, packages, plugins, and environment setup")
    sub.add_parser("plugins", help="List installed external lun plugins")

    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    if not args.command:
        parser.print_help()
        return 0

    handlers = {
        "init": _cmd_init,
        "run": _cmd_run,
        "check": _cmd_check,
        "build": _cmd_build,
        "fmt": _cmd_fmt,
        "eval": _cmd_eval,
        "repl": lambda _a: asyncio.run(_run_repl()),
        "doctor": lambda _a: _cmd_doctor(),
        "plugins": lambda _a: _cmd_plugins(),
    }

    try:
        return handlers[args.command](args)
    except KeyboardInterrupt:
        print("\n[lun] Stopped.")
        return 0
    except (LunSyntaxError, LunRuntimeError) as exc:
        print(f"[lun:error] {type(exc).__name__}: {exc}")
        return 1
    except Exception as exc:
        print(f"[lun:error] {type(exc).__name__}: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
