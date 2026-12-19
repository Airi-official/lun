from __future__ import annotations

import argparse
import asyncio
import dataclasses
import difflib
import importlib.metadata
import importlib.util
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import textwrap
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__ as LUN_VERSION
from .core import (
    AssignTarget,
    Binary,
    Call,
    CompoundAssign,
    DictLiteral,
    ExprStmt,
    FnDef,
    FnExpr,
    ForIn,
    If,
    Index,
    Interpreter,
    Let,
    ListLiteral,
    Literal,
    LunFunction,
    LunRuntimeError,
    LunSyntaxError,
    Member,
    On,
    Parser,
    Return,
    TemplateExpr,
    Throw,
    TryCatch,
    Unary,
    Use,
    Var,
    While,
    _load_dotenv_fallback,
    _reset_color_mode,
    _set_color_mode,
    _term_style,
    lun_to_str,
    tokenize,
)
from .package_manager import list_project_plugins, upgrade_project_plugins
from .plugin import list_plugins
from .transpiler import (
    Diagnostic,
    TranspileError,
    analyze_ast,
    to_ast_json,
    to_pretty_lun,
    to_python,
)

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
            ui.text("## LunBOT v2.3 Dashboard"),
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
    let topic = (ctx.field("topic") ?? "").trim()
    let details = (ctx.field("details") ?? "").trim()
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
    let msg = (note ?? "").trim()
    if (msg == "") {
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

print("Hello, World!")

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

SCAFFOLDS: dict[str, dict[str, str]] = {
    "web": {
        "server.lun": r"""use web
use fs

on web.get("/") (req, res) {
    res.html(fs.read_text("public/index.html"))
}

web.static("/assets", "./public/assets")

print("[lun] Web app running at http://127.0.0.1:8080")
web.start(8080)
""",
        "public/index.html": """<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <title>Lun Web App</title>
  <link rel=\"stylesheet\" href=\"/assets/styles.css\">
</head>
<body>
  <main class=\"app\">
    <h1>Lun Web App</h1>
    <p>Designed and generated with Lun.</p>
  </main>
  <script src=\"/assets/app.js\"></script>
</body>
</html>
""",
        "public/assets/styles.css": """* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, sans-serif; background: #0f172a; color: #e2e8f0; }
.app { max-width: 800px; margin: 20vh auto 0; padding: 2rem; text-align: center; }
""",
        "public/assets/app.js": """console.log("Lun web app ready");\n""",
    },
    "app": {
        "server.lun": r"""use web
use fs

on web.get("/") (req, res) {
    res.html(fs.read_text("public/index.html"))
}

web.static("/assets", "./public/assets")

print("[lun] Web application running at http://127.0.0.1:8080")
web.start(8080)
""",
        "public/index.html": """<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <meta name=\"theme-color\" content=\"#111827\">
  <link rel=\"manifest\" href=\"/assets/manifest.json\">
  <link rel=\"stylesheet\" href=\"/assets/styles.css\">
  <title>Lun Application</title>
</head>
<body>
  <main id=\"app\"></main>
  <script src=\"/assets/app.js\"></script>
</body>
</html>
""",
        "public/assets/styles.css": """* { box-sizing: border-box; }
body { margin: 0; font-family: system-ui, sans-serif; background: #111827; color: #f9fafb; }
#app { max-width: 960px; margin: 10vh auto; padding: 2rem; }
""",
        "public/assets/app.js": """const app = document.querySelector("#app");
app.innerHTML = "<h1>Lun Application</h1><p>Web App foundation ready.</p>";
if ("serviceWorker" in navigator) navigator.serviceWorker.register("/assets/sw.js");
""",
        "public/assets/manifest.json": """{
  "name": "Lun Application",
  "short_name": "Lun App",
  "start_url": "/",
  "display": "standalone",
  "background_color": "#111827",
  "theme_color": "#111827"
}
""",
        "public/assets/sw.js": """const cacheName = "lun-app-v1";
self.addEventListener("install", event => event.waitUntil(caches.open(cacheName)));
self.addEventListener("fetch", event => event.respondWith(caches.match(event.request).then(result => result || fetch(event.request))));
""",
    },
    "gateway": {
        "gateway.lun": r"""use web
use http
use json

fn proxy(req, res) {
    let upstream = env("UPSTREAM_URL")
    let result = http.get(upstream + req.path)
    res.status(result.status).json(result.json)
}

on web.get("/health") (req, res) {
    res.json({ status: "ok", service: "lun-gateway" })
}

on web.get("/proxy/*") (req, res) {
    proxy(req, res)
}

print("[lun] API Gateway running at http://127.0.0.1:8080")
web.start(8080)
""",
        ".env.example": "UPSTREAM_URL=https://api.example.com\nGATEWAY_API_KEY=\n",
    },
    "discord": {
        "bot.lun": STARTER_BOT,
        ".env.example": "DISCORD_TOKEN=\nDEV_GUILD_ID=\n",
    },
    "telegram": {
        "bot.lun": r"""use web
use http

const token = env("TELEGRAM_BOT_TOKEN")
const api = "https://api.telegram.org/bot" + token

on web.post("/telegram/webhook") (req, res) {
    let update = req.json()
    let message = update.message
    if (message != null) {
        http.post(api + "/sendMessage", {
            chat_id: message.chat.id,
            text: "Hello from Lun!"
        })
    }
    res.json({ ok: true })
}

print("[lun] Telegram webhook ready at /telegram/webhook")
web.start(8080)
""",
        ".env.example": "TELEGRAM_BOT_TOKEN=\n",
    },
    "slack": {
        "bot.lun": r"""use web

on web.post("/slack/events") (req, res) {
    let event = req.json()
    if (event.type == "url_verification") {
        res.json({ challenge: event.challenge })
    } else {
        res.json({ ok: true })
    }
}

print("[lun] Slack events endpoint ready at /slack/events")
web.start(8080)
""",
        ".env.example": "SLACK_BOT_TOKEN=\nSLACK_SIGNING_SECRET=\n",
    },
    "line": {
        "bot.lun": r"""use web
use http

const channel_token = env("LINE_CHANNEL_TOKEN")

on web.post("/line/webhook") (req, res) {
    let body = req.json()
    res.json({ ok: true })
}

print("[lun] LINE webhook ready at /line/webhook")
web.start(8080)
""",
        ".env.example": "LINE_CHANNEL_TOKEN=\nLINE_CHANNEL_SECRET=\n",
    },
    "lavalink": {
        "bot.lun": r"""use http

const lavalink = "http://" + env("LAVALINK_HOST") + ":" + env("LAVALINK_PORT")
const password = env("LAVALINK_PASSWORD")

fn track(query) {
    return http.get(lavalink + "/loadtracks?identifier=" + query, {
        Authorization: password
    })
}

print(track("ytsearch:lun"))
""",
        ".env.example": "LAVALINK_HOST=127.0.0.1\nLAVALINK_PORT=2333\nLAVALINK_PASSWORD=lavalink\n",
    },
    "node": {
        "main.lun": r"""use polyglot
use "./src/greeting.lun" as greeting

print(greeting.hello("World"))
let result = polyglot.run("node", "worker.mjs", { name: "World" })
print(result.stdout)
""",
        "src/greeting.lun": 'fn hello(name) {\n    return "Hello, " + name + "!"\n}\n',
        "worker.mjs": """import { stdin, stdout } from "node:process";
let input = "";
for await (const chunk of stdin) input += chunk;
const request = input ? JSON.parse(input) : {};
stdout.write(JSON.stringify({ message: `Hello, ${request.name ?? "World"} from Node.js!` }));
""",
        "README.md": "Run with `lun run main.lun`. Requires Node.js. The worker exchanges one JSON value over stdin/stdout.\n",
    },
    "go": {
        "main.lun": r"""use polyglot
use "./src/greeting.lun" as greeting

print(greeting.hello("World"))
let result = polyglot.run("go", "worker.go", { name: "World" })
print(result.stdout)
""",
        "src/greeting.lun": 'fn hello(name) {\n    return "Hello, " + name + "!"\n}\n',
        "worker.go": """package main

import (
    "encoding/json"
    "os"
)

func main() {
    var request struct { Name string `json:"name"` }
    _ = json.NewDecoder(os.Stdin).Decode(&request)
    if request.Name == "" { request.Name = "World" }
    _ = json.NewEncoder(os.Stdout).Encode(map[string]string{"message": "Hello, " + request.Name + " from Go!"})
}
""",
        "README.md": "Run with `lun run main.lun`. Requires Go. The worker exchanges JSON over stdin/stdout.\n",
    },
    "csharp": {
        "main.lun": r"""use polyglot
use "./src/greeting.lun" as greeting

print(greeting.hello("World"))
let result = polyglot.run("dotnet", "Worker/Worker.csproj", { name: "World" })
print(result.stdout)
""",
        "src/greeting.lun": 'fn hello(name) {\n    return "Hello, " + name + "!"\n}\n',
        "Worker/Worker.csproj": """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net8.0</TargetFramework>
    <ImplicitUsings>enable</ImplicitUsings>
    <Nullable>enable</Nullable>
  </PropertyGroup>
</Project>
""",
        "Worker/Program.cs": """using System.Text.Json;

var request = await JsonSerializer.DeserializeAsync<Dictionary<string, string>>(Console.OpenStandardInput());
var name = request?.GetValueOrDefault("name") ?? "World";
Console.Write(JsonSerializer.Serialize(new { message = $"Hello, {name} from C#!" }));
""",
        "README.md": "Run with `lun run main.lun`. Requires the .NET SDK/runtime; the starter targets .NET 8. The worker exchanges JSON over stdin/stdout.\n",
    },
    "cpp": {
        "main.lun": r"""use polyglot
use "./src/greeting.lun" as greeting

print(greeting.hello("World"))
let result = polyglot.run("cpp", "worker.cpp", { name: "World" })
print(result.stdout)
""",
        "src/greeting.lun": 'fn hello(name) {\n    return "Hello, " + name + "!"\n}\n',
        "worker.cpp": """#include <iostream>
#include <string>

int main() {
    std::string input;
    std::getline(std::cin, input);
    std::cout << input;
    return 0;
}
""",
        "README.md": "Run with `lun run main.lun`. Requires a C++17 compiler (`c++` or `g++`). The starter worker echoes JSON over stdin/stdout.\n",
    },
    "automation": {
        "automation.lun": r"""use http
use time
use fs
use json

const endpoint = env("AUTOMATION_URL")
const response = http.get(endpoint, timeout = 15)
fs.write("last-run.json", json.stringify({
    timestamp: time.iso(),
    status: response.status,
    ok: response.ok
}))

print(`Automation finished with HTTP ${response.status}`)
""",
        ".env.example": "AUTOMATION_URL=https://example.com/health\n",
        "README.md": "Run explicitly with `lun run automation.lun`. Schedule it with your operating system scheduler only after reviewing the script and setting `.env`; Lun does not install a background service.\n",
    },
    "blockchain": {
        "chain.lun": r"""use crypto
use json

let chain = [{ index: 0, previous_hash: "0", data: "genesis" }]

fn block_hash(block) {
    return crypto.sha256(json.stringify(block))
}

fn add_block(data) {
    let previous = chain[chain.length - 1]
    let block = {
        index: previous.index + 1,
        previous_hash: block_hash(previous),
        data: data
    }
    chain.push(block)
    return block_hash(block)
}

fn verify_chain() {
    for i in range(1, chain.length) {
        if (chain[i].previous_hash != block_hash(chain[i - 1])) {
            return false
        }
    }
    return true
}

print(add_block({ message: "Hello, local chain!" }))
print(`Valid local demo chain: ${verify_chain()}`)
""",
        "README.md": "Educational, single-process hash-chain demo only. It has no consensus, peers, wallet, token, mining security, or production guarantees. Run locally with `lun run chain.lun`; do not use it to store value or make financial decisions.\n",
    },
}


# ---------- Small IO & Output Helpers ----------
def _err(msg: str) -> None:
    print(f"{_term_style('[lun:error]', 'bright_red', True, stream=sys.stderr)} {msg}", file=sys.stderr)


def _warn(msg: str) -> None:
    print(f"{_term_style('[lun:warn]', 'yellow', True, stream=sys.stderr)} {msg}", file=sys.stderr)


def _banner(title: str, subtitle: str = "") -> None:
    print(_term_style(f"╭─ {title} ─╮", "indigo", True))
    if subtitle:
        print(_term_style(f"│ {subtitle}", "sky"))


def _print_card(title: str, rows: list[tuple[str, Any]], *, accent: str = "indigo") -> None:
    terminal_width = shutil.get_terminal_size((80, 24)).columns
    content_width = max(24, min(76, terminal_width - 4))
    label_width = min(
        max((len(label) for label, _ in rows), default=8),
        max(8, content_width // 3),
    )
    value_width = max(8, content_width - label_width - 3)
    border = _term_style("─", accent, True)

    print(_term_style("╭", accent, True) + border * (content_width + 2) + _term_style("╮", accent, True))
    heading = f" {title}"[:content_width + 2]
    print(
        _term_style("│", accent, True)
        + _term_style(heading.ljust(content_width + 2), accent, True)
        + _term_style("│", accent, True)
    )
    print(_term_style("├", accent, True) + border * (content_width + 2) + _term_style("┤", accent, True))

    for label, raw_value in rows:
        value = str(raw_value)
        lines = textwrap.wrap(value, width=value_width, break_long_words=True) or [""]
        display_label = label[:label_width]
        prefix = f"{display_label:<{label_width}} : "
        for index, line in enumerate(lines):
            if index == 0:
                row = _term_style(f"{display_label:<{label_width}}", "cyan", True) + " : " + line
                visible_width = len(prefix + line)
            else:
                row = " " * len(prefix) + line
                visible_width = len(row)
            row += " " * max(0, content_width - visible_width)
            print(
                _term_style("│", accent, True)
                + " "
                + row
                + " "
                + _term_style("│", accent, True)
            )
    print(_term_style("╰", accent, True) + border * (content_width + 2) + _term_style("╯", accent, True))


def _render_source_diagnostic(message: str, source: str, filename: str) -> None:
    match = re.search(r"\[line (\d+):(\d+)\]", message)
    _err(f"{filename}: {message}")
    if not match:
        return
    line_no, col_no = (int(value) for value in match.groups())
    lines = source.splitlines()
    if not 1 <= line_no <= len(lines):
        return
    line = lines[line_no - 1]
    gutter = str(line_no)
    print(f"  {gutter} | {line}", file=sys.stderr)
    marker = lines[line_no - 1][:max(0, col_no - 1)].expandtabs(4) + "^"
    print(
        f"  {' ' * len(gutter)} | {_term_style(marker, 'bright_red', True, stream=sys.stderr)}",
        file=sys.stderr,
    )
    if "Expected" in message:
        hint = "Check that the preceding expression has the required token or closing delimiter."
    elif "Unexpected token" in message:
        hint = "Check for a missing operator, comma, or unmatched delimiter near this location."
    else:
        hint = "Review the highlighted source location and nearby syntax."
    print(f"  {_term_style('hint:', 'cyan', True, stream=sys.stderr)} {hint}", file=sys.stderr)


def _resolve_lun_path(raw: str | Path) -> Path:
    path = Path(raw)
    if not path.exists() and path.suffix == "":
        alt = path.with_suffix(".lun")
        if alt.exists():
            return alt
    return path


def _read_source(path: Path) -> str:
    # utf-8-sig gracefully strips optional BOM added by mobile/Windows editors
    return path.read_text(encoding="utf-8-sig")


def _write_text_atomic(dest: Path, content: str) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=dest.parent,
            prefix=f".{dest.name}.",
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp.write(content)
            tmp.flush()
            try:
                os.fsync(tmp.fileno())
            except OSError:
                pass
            tmp_path = Path(tmp.name)
        os.replace(tmp_path, dest)
    except Exception:
        if tmp_path is not None:
            tmp_path.unlink(missing_ok=True)
        raise


def _display_rel(path: Path, base: Path) -> str:
    try:
        return str(path.resolve().relative_to(base.resolve()))
    except ValueError:
        return path.name


def _scan_lex_state(source: str) -> tuple[list[str], bool]:
    """Scan `.lun` source tracking nested quotes, backtick templates, braces, and comments.

    Returns (unclosed_stack, found_comment).
    """
    stack: list[str] = []
    found_comment = False
    i, n = 0, len(source)

    while i < n:
        ch = source[i]
        top = stack[-1] if stack else None

        if top == "line_comment":
            if ch == "\n":
                stack.pop()
            i += 1
            continue

        if top == "block_comment":
            if source[i : i + 2] == "*/":
                stack.pop()
                i += 2
                continue
            i += 1
            continue

        if top in ('"', "'"):
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if ch == top:
                stack.pop()
            i += 1
            continue

        if top == "template":
            if ch == "\\" and i + 1 < n:
                i += 2
                continue
            if source[i : i + 2] == "${":
                stack.append("tpl_expr")
                i += 2
                continue
            if ch == "`":
                stack.pop()
            i += 1
            continue

        # Normal code or inside `${...}` template expression
        if source[i : i + 2] == "//":
            found_comment = True
            stack.append("line_comment")
            i += 2
            continue
        if source[i : i + 2] == "/*":
            found_comment = True
            stack.append("block_comment")
            i += 2
            continue
        if ch in ('"', "'"):
            stack.append(ch)
            i += 1
            continue
        if ch == "`":
            stack.append("template")
            i += 1
            continue
        if ch in ("{", "(", "["):
            stack.append(ch)
        elif ch == "}":
            if stack and stack[-1] in ("{", "tpl_expr"):
                stack.pop()
        elif ch == ")":
            if stack and stack[-1] == "(":
                stack.pop()
        elif ch == "]":
            if stack and stack[-1] == "[":
                stack.pop()
        i += 1

    # A single-line comment at EOF without a trailing newline is complete
    if stack and stack[-1] == "line_comment":
        stack.pop()

    return stack, found_comment


def _has_comments(source: str) -> bool:
    return _scan_lex_state(source)[1]


def _is_block_incomplete(source: str) -> bool:
    """Return True if braces/parens/brackets, strings, nested templates, or block comments are open."""
    return len(_scan_lex_state(source)[0]) > 0


# ---------- Project Inspection & Watch Helpers ----------
@dataclass
class ProjectCheckResult:
    files: list[Path] = field(default_factory=list)
    entry_stmts: int = 0
    errors: list[tuple[Path, str]] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)


def _collect_local_uses(stmts: list[Any]) -> list[str]:
    found: list[str] = []
    seen: set[str] = set()

    def _add(rel_path: str) -> None:
        if rel_path not in seen:
            seen.add(rel_path)
            found.append(rel_path)

    def _walk_expr(node: Any) -> None:
        if isinstance(node, FnExpr):
            for p in node.params:
                if p.default is not None:
                    _walk_expr(p.default)
            _walk_stmts(node.body)
        elif isinstance(node, TemplateExpr):
            for kind, val in node.parts:
                if kind == "expr":
                    _walk_expr(val)
        elif isinstance(node, ListLiteral):
            for elem in node.elements:
                _walk_expr(elem)
        elif isinstance(node, DictLiteral):
            for k, v in node.entries:
                if not isinstance(k, str):
                    _walk_expr(k)
                _walk_expr(v)
        elif isinstance(node, Member):
            _walk_expr(node.obj)
        elif isinstance(node, Index):
            _walk_expr(node.obj)
            _walk_expr(node.key)
        elif isinstance(node, Unary):
            _walk_expr(node.operand)
        elif isinstance(node, Binary):
            _walk_expr(node.left)
            _walk_expr(node.right)
        elif isinstance(node, Call):
            _walk_expr(node.callee)
            for arg in node.args:
                _walk_expr(arg.value)

    def _walk_stmts(nodes: list[Any]) -> None:
        for node in nodes:
            if isinstance(node, Use) and node.is_file:
                _add(node.module)
            elif isinstance(node, Let):
                _walk_expr(node.expr)
            elif isinstance(node, (AssignTarget, CompoundAssign)):
                _walk_expr(node.target)
                _walk_expr(node.expr)
            elif isinstance(node, FnDef):
                for p in node.params:
                    if p.default is not None:
                        _walk_expr(p.default)
                _walk_stmts(node.body)
            elif isinstance(node, On):
                for a in node.spec_args:
                    _walk_expr(a)
                for p in node.params:
                    if p.default is not None:
                        _walk_expr(p.default)
                _walk_stmts(node.body)
            elif isinstance(node, While):
                _walk_expr(node.cond)
                _walk_stmts(node.body)
            elif isinstance(node, ForIn):
                _walk_expr(node.iterable)
                _walk_stmts(node.body)
            elif isinstance(node, If):
                _walk_expr(node.cond)
                _walk_stmts(node.then_body)
                _walk_stmts(node.else_body)
            elif isinstance(node, TryCatch):
                _walk_stmts(node.try_body)
                _walk_stmts(node.catch_body)
            elif isinstance(node, (Return, Throw)):
                if node.expr is not None:
                    _walk_expr(node.expr)
            elif isinstance(node, ExprStmt):
                _walk_expr(node.expr)

    _walk_stmts(stmts)
    return found


def inspect_project(entry: Path, *, run_lint: bool = True) -> ProjectCheckResult:
    """Parse entry file, recursively check local `.lun` imports, and optionally lint ASTs."""
    result = ProjectCheckResult()
    seen: set[Path] = set()
    base_dir = entry.resolve().parent

    def _visit(path: Path, is_entry: bool = False) -> None:
        resolved = path.resolve()
        if not resolved.exists() and resolved.suffix == "":
            alt = resolved.with_suffix(".lun")
            if alt.exists():
                resolved = alt
        if resolved in seen:
            return
        seen.add(resolved)
        if not resolved.exists():
            result.errors.append((resolved, "File not found"))
            return
        result.files.append(resolved)
        try:
            source = _read_source(resolved)
            stmts = Parser(tokenize(source)).parse()
            if is_entry:
                result.entry_stmts = len(stmts)
            if run_lint:
                label = _display_rel(resolved, base_dir)
                result.diagnostics.extend(analyze_ast(stmts, source_name=label))
        except Exception as exc:
            result.errors.append((resolved, f"{type(exc).__name__}: {exc}"))
            return

        for rel_import in _collect_local_uses(stmts):
            _visit(resolved.parent / rel_import)

    _visit(entry, is_entry=True)
    return result


def check_project(entry: Path) -> tuple[list[Path], int, list[tuple[Path, str]]]:
    """Backward-compatible syntax check helper returning (files, entry_stmts, errors)."""
    res = inspect_project(entry, run_lint=False)
    return res.files, res.entry_stmts, res.errors


def _snapshot_mtimes(paths: list[Path]) -> dict[Path, int]:
    snap: dict[Path, int] = {}
    for p in paths:
        try:
            snap[p] = p.stat().st_mtime_ns
        except OSError:
            snap[p] = -1
    return snap


def _check_watch_paths(result: ProjectCheckResult) -> list[Path]:
    return list(dict.fromkeys([*result.files, *(path for path, _ in result.errors)]))


def _report_check_result(
    entry: Path, res: ProjectCheckResult, *, strict: bool, prefix: str = "[lun]"
) -> bool:
    lint_errors = [d for d in res.diagnostics if d.severity == "error"]
    lint_warnings = [d for d in res.diagnostics if d.severity == "warning"]
    failed = bool(res.errors or lint_errors or (strict and lint_warnings))

    for path, msg in res.errors:
        try:
            source = _read_source(path)
        except OSError:
            _err(f"{path}: {msg}")
        else:
            _render_source_diagnostic(msg, source, str(path))
    for d in res.diagnostics:
        detail = f"[{d.scope}] ({d.kind}) {d.message}"
        if d.severity == "error":
            _err(detail)
        else:
            _warn(detail)

    if not failed:
        extra = f" + {len(res.files) - 1} imported module(s)" if len(res.files) > 1 else ""
        warn_note = f", {len(lint_warnings)} warning(s)" if lint_warnings else ""
        print(f"{prefix} OK: {entry} ({res.entry_stmts} top-level statements{extra}{warn_note})")
    return failed


async def _run_check_with_watch(
    entry: Path,
    poll_interval: float = 1.0,
    *,
    run_lint: bool = True,
    strict: bool = False,
) -> int:
    entry = _resolve_lun_path(entry).resolve()
    result = inspect_project(entry, run_lint=run_lint)
    _report_check_result(entry, result, strict=strict)
    for diagnostic in _project_toolchain_diagnostics(result.files):
        _warn(f"[{diagnostic['runtime']}] (missing_toolchain) {diagnostic['message']}")
    tracked_files = _check_watch_paths(result)
    last_snap = _snapshot_mtimes(tracked_files)
    print(f"[lun:check] Watching {len(tracked_files)} file(s) (Ctrl+C to stop)...")

    while True:
        await asyncio.sleep(poll_interval)
        current_snap = _snapshot_mtimes(tracked_files)
        if current_snap == last_snap:
            continue

        changed = [
            _display_rel(path, entry.parent)
            for path, mtime in current_snap.items()
            if last_snap.get(path) != mtime
        ]
        print(f"\n[lun:check] Change detected: {', '.join(changed)}")
        result = inspect_project(entry, run_lint=run_lint)
        _report_check_result(entry, result, strict=strict, prefix="[lun:check]")
        for diagnostic in _project_toolchain_diagnostics(result.files):
            _warn(f"[{diagnostic['runtime']}] (missing_toolchain) {diagnostic['message']}")
        tracked_files = _check_watch_paths(result)
        last_snap = _snapshot_mtimes(tracked_files)


async def _run_with_watch(entry: Path, poll_interval: float = 1.0, *, run_lint: bool = True) -> int:
    entry = _resolve_lun_path(entry).resolve()
    poll_interval = max(0.1, float(poll_interval))

    initial = inspect_project(entry, run_lint=run_lint)
    if initial.errors:
        for path, msg in initial.errors:
            _err(f"{path}: {msg}")
        return 1

    lint_errors = [d for d in initial.diagnostics if d.severity == "error"]
    for d in initial.diagnostics:
        msg = f"[{d.scope}] ({d.kind}) {d.message}"
        if d.severity == "error":
            _err(msg)
        else:
            _warn(msg)
    if lint_errors:
        return 1

    print(f"[lun:watch] Watching {len(initial.files)} file(s) (Ctrl+C to stop)...")
    tracked_files = initial.files
    last_snap = _snapshot_mtimes(tracked_files)
    active_task = asyncio.create_task(Interpreter().run_file(entry))
    reported_task_exit = False

    try:
        while True:
            await asyncio.sleep(poll_interval)

            if active_task.done() and not reported_task_exit:
                reported_task_exit = True
                try:
                    active_task.result()
                    print("[lun:watch] Process finished. Waiting for file changes...")
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    _err(f"[watch] Runtime crashed ({type(exc).__name__}): {exc}")
                    print("[lun:watch] Waiting for file changes to restart...", file=sys.stderr)

            cur_snap = _snapshot_mtimes(tracked_files)
            if cur_snap == last_snap:
                continue

            changed = [
                _display_rel(p, entry.parent)
                for p, mtime in cur_snap.items()
                if last_snap.get(p) != mtime
            ]
            print(f"\n[lun:watch] Change detected: {', '.join(changed)}")
            last_snap = cur_snap

            checked = inspect_project(entry, run_lint=run_lint)
            if checked.errors:
                for path, msg in checked.errors:
                    _warn(f"Reload skipped ({_display_rel(path, entry.parent)}): {msg}")
                continue

            new_lint_errors = [d for d in checked.diagnostics if d.severity == "error"]
            for d in checked.diagnostics:
                if d.severity == "warning":
                    _warn(f"[{d.scope}] ({d.kind}) {d.message}")
            if new_lint_errors:
                for d in new_lint_errors:
                    _warn(f"Reload skipped [{d.scope}] ({d.kind}): {d.message}")
                continue

            tracked_files = checked.files
            last_snap = _snapshot_mtimes(tracked_files)
            if not active_task.done():
                active_task.cancel()
                try:
                    await active_task
                except asyncio.CancelledError:
                    pass
                except Exception as exc:
                    _warn(f"Previous run exited with {type(exc).__name__}: {exc}")

            print("[lun:watch] Restarting runtime...")
            active_task = asyncio.create_task(Interpreter().run_file(entry))
            reported_task_exit = False
    finally:
        if not active_task.done():
            active_task.cancel()
            try:
                await active_task
            except (asyncio.CancelledError, Exception):
                pass


# ---------- REPL ----------
def _parse_repl_load_path(raw: str) -> str:
    text = raw.strip()
    if len(text) >= 2 and text[0] == text[-1] and text[0] in ('"', "'"):
        text = text[1:-1]
    return text


async def _run_repl() -> int:
    _load_dotenv_fallback(Path.cwd() / ".env")
    interp = Interpreter()
    _banner(f"lun v{LUN_VERSION} REPL", "type :help for commands, exit to quit")
    buffer_lines: list[str] = []

    try:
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
                    print("[repl] Input cancelled.")
                    continue
                break

            stripped = line.strip()
            if buffer_lines and stripped == ":cancel":
                buffer_lines.clear()
                print("[repl] Input cancelled.")
                continue

            if not buffer_lines:
                if stripped.lower() in ("exit", "quit", ":exit", ":quit"):
                    break
                if stripped == ":help":
                    print("REPL commands:")
                    print("  :help           Show this help")
                    print("  :vars           List defined variables and functions")
                    print("  :load <file>    Run a .lun file in this session")
                    print("  :cancel         Cancel current multi-line buffer")
                    print("  :reset          Clear session state")
                    print("  :exit / exit    Quit REPL")
                    continue
                if stripped == ":vars":
                    for name, val in interp.globals.items():
                        if isinstance(val, LunFunction):
                            print(f"  {name} = <fn {val.name}>")
                        elif not callable(val):
                            print(f"  {name} = {lun_to_str(val)}")
                    continue
                if stripped == ":reset":
                    await interp.close_resources()
                    interp = Interpreter()
                    print("[repl] Session reset.")
                    continue
                if stripped.startswith(":load "):
                    raw_path = _parse_repl_load_path(stripped[6:])
                    if not raw_path:
                        _err("Usage: :load <file.lun>")
                        continue
                    target = _resolve_lun_path(raw_path).resolve()
                    if not target.exists():
                        _err(f"File not found: {target}")
                        continue
                    prev_dir = interp.base_dir
                    _load_dotenv_fallback(target.parent / ".env")
                    interp.base_dir = target.parent
                    try:
                        await interp.run(_read_source(target))
                        print(f"[repl] Loaded {target}")
                    except Exception as exc:
                        _err(f"{type(exc).__name__}: {exc}")
                    finally:
                        interp.base_dir = prev_dir
                    continue
                if not stripped:
                    continue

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
                _err(f"{type(exc).__name__}: {exc}")
    finally:
        await interp.close_resources()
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


def _safe_list_plugins() -> tuple[list[dict[str, Any]], str | None]:
    try:
        installed = list_plugins()
        project = list_project_plugins(Path.cwd())
        project_names = {item["name"] for item in project}
        installed = [item for item in installed if item.get("name") not in project_names]
        return installed + project, None
    except Exception as exc:
        return [], f"{type(exc).__name__}: {exc}"


_POLYGLOT_TOOLCHAINS = ("node", "go", "dotnet", "cpp")


def _toolchain_status(runtime: str) -> dict[str, str]:
    candidates = {
        "node": ("node",),
        "go": ("go",),
        "dotnet": ("dotnet",),
        "cpp": ("g++", "clang++"),
    }
    if runtime not in candidates:
        return {"status": "unsupported", "executable": "", "version": ""}

    for executable_name in candidates[runtime]:
        executable = shutil.which(executable_name)
        if executable is None:
            continue
        version_arg = "--info" if runtime == "dotnet" else "--version"
        try:
            proc = subprocess.run(
                [executable, version_arg],
                check=False,
                capture_output=True,
                text=True,
                timeout=2.5,
            )
            output = (proc.stdout or proc.stderr).strip()
            first_line = output.splitlines()[0].strip() if output else ""
            return {
                "status": "installed",
                "executable": executable,
                "version": first_line,
            }
        except (OSError, subprocess.TimeoutExpired):
            continue
    return {"status": "missing", "executable": "", "version": ""}


def _all_toolchain_statuses() -> dict[str, dict[str, str]]:
    return {runtime: _toolchain_status(runtime) for runtime in _POLYGLOT_TOOLCHAINS}


def _detect_project_runtimes(paths: list[Path]) -> set[str]:
    runtimes: set[str] = set()

    def _walk(node: Any) -> None:
        if isinstance(node, Call):
            if (
                isinstance(node.callee, Member)
                and node.callee.name == "run"
                and isinstance(node.callee.obj, Var)
                and node.callee.obj.name == "polyglot"
                and node.args
                and isinstance(node.args[0].value, Literal)
            ):
                runtime = str(node.args[0].value.value).lower()
                if runtime in _POLYGLOT_TOOLCHAINS:
                    runtimes.add(runtime)
            _walk(node.callee)
            for arg in node.args:
                _walk(arg.value)
        elif isinstance(node, (list, tuple)):
            for item in node:
                _walk(item)
        elif dataclasses.is_dataclass(node) and not isinstance(node, type):
            for field_info in dataclasses.fields(node):
                _walk(getattr(node, field_info.name))

    for path in paths:
        try:
            stmts = Parser(tokenize(_read_source(path))).parse()
        except Exception:
            continue
        _walk(stmts)
    return runtimes


def _project_toolchain_diagnostics(paths: list[Path]) -> list[dict[str, str]]:
    diagnostics: list[dict[str, str]] = []
    for runtime in sorted(_detect_project_runtimes(paths)):
        status = _toolchain_status(runtime)
        if status["status"] == "missing":
            names = {
                "node": "Node.js",
                "go": "Go",
                "dotnet": ".NET SDK",
                "cpp": "C++ compiler (g++ or clang++)",
            }
            diagnostics.append({
                "runtime": runtime,
                "toolchain": names[runtime],
                "message": f"{names[runtime]} is required by polyglot.run(), but no executable was found.",
            })
    return diagnostics


def _cmd_doctor(args: argparse.Namespace) -> int:
    cwd_env = Path.cwd() / ".env"
    _load_dotenv_fallback(cwd_env)

    root = Path(__file__).resolve().parent
    files_status = {
        filename: (root / filename).exists()
        for filename in (
            "core.py",
            "discord_bridge.py",
            "transpiler.py",
            "cli.py",
            "plugin.py",
            "package_manager.py",
        )
    }

    discord_status = _pkg_status("discord.py", "discord")
    layout_v2: Any = False
    if discord_status != "missing":
        try:
            import discord
            layout_v2 = hasattr(discord.ui, "LayoutView")
        except Exception as exc:
            layout_v2 = f"error ({exc})"

    plugins, plugin_err = _safe_list_plugins()
    dotenv_status = _pkg_status("python-dotenv", "dotenv")
    aiohttp_status = _pkg_status("aiohttp", "aiohttp")
    env_found = cwd_env.exists()
    token_set = bool(os.getenv("DISCORD_TOKEN"))
    guild_set = bool(os.getenv("DEV_GUILD_ID"))
    toolchains = _all_toolchain_statuses()

    if args.json:
        payload = {
            "version": LUN_VERSION,
            "python": sys.version.split()[0],
            "executable": sys.executable,
            "sqlite3": sqlite3.sqlite_version,
            "package_dir": str(root),
            "files": files_status,
            "packages": {
                "discord.py": discord_status,
                "layout_view_v2": layout_v2,
                "python-dotenv": dotenv_status,
                "aiohttp": aiohttp_status,
            },
            "plugins": plugins,
            "plugin_error": plugin_err,
            "env": {
                "dotenv_file": str(cwd_env) if env_found else None,
                "discord_token_set": token_set,
                "dev_guild_id_set": guild_set,
            },
            "toolchains": toolchains,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0

    if args.card:
        _print_card(
            f"Lun v{LUN_VERSION} • Runtime",
            [
                ("Python", f"{sys.version.split()[0]} ({sys.executable})"),
                ("SQLite", sqlite3.sqlite_version),
                ("Package", root),
            ],
        )
        _print_card(
            "Core files",
            [(filename, "available" if exists else "missing") for filename, exists in files_status.items()],
            accent="sky",
        )
        integration_rows: list[tuple[str, Any]] = [
            ("discord.py", discord_status),
            ("python-dotenv", dotenv_status),
            ("aiohttp", aiohttp_status),
        ]
        if discord_status != "missing":
            integration_rows.append(("LayoutView V2", layout_v2))
        _print_card("Integrations", integration_rows, accent="cyan")
        _print_card(
            "Plugins",
            [
                ("Status", f"error: {plugin_err}" if plugin_err else f"{len(plugins)} installed"),
                ("Names", ", ".join(str(plugin.get("name", "?")) for plugin in plugins) or "none"),
            ],
            accent="yellow",
        )
        _print_card(
            "Polyglot toolchains",
            [
                (
                    runtime,
                    (
                        f"{status['status']}: {status['version']}"
                        if status["status"] == "installed"
                        else status["status"]
                    ),
                )
                for runtime, status in toolchains.items()
            ],
            accent="cyan",
        )
        _print_card(
            "Environment",
            [
                (".env file", "found" if env_found else "not found"),
                ("DISCORD_TOKEN", "set" if token_set else "missing"),
                ("DEV_GUILD_ID", "set" if guild_set else "not set (global sync)"),
            ],
            accent="green",
        )
        return 0

    _banner(f"lun v{LUN_VERSION} Doctor", "standard library core • environment report")
    print(f"  Python:         {sys.version.split()[0]} ({sys.executable})")
    print(f"  SQLite:         {sqlite3.sqlite_version}")
    print(f"  Package dir:    {root}")

    for filename, exists in files_status.items():
        status = "OK" if exists else "MISSING"
        print(f"  File {filename:<18} {status}")

    print(f"  discord.py:     {discord_status}")
    if discord_status != "missing":
        print(f"  LayoutView V2:  {layout_v2}")
    print(f"  python-dotenv:  {dotenv_status}")
    print(f"  aiohttp:        {aiohttp_status}")

    if plugin_err:
        print(f"  Plugins:        error ({plugin_err})")
    elif plugins:
        names = ", ".join(str(p.get("name", "?")) for p in plugins)
        print(f"  Plugins:        {len(plugins)} ({names})")
    else:
        print("  Plugins:        0 installed")

    print("  Polyglot toolchains:")
    for runtime, status in toolchains.items():
        if status["status"] == "installed":
            detail = f"available ({status['version']})"
        else:
            detail = status["status"]
        print(f"    {runtime:<8} {detail}")

    print(f"  .env file:      {'found' if env_found else 'not found'}")
    print(f"  DISCORD_TOKEN:  {'set' if token_set else 'missing'}")
    print(f"  DEV_GUILD_ID:   {'set' if guild_set else 'not set (global sync)'}")
    return 0


def _cmd_plugins(args: argparse.Namespace) -> int:
    plugins, plugin_err = _safe_list_plugins()
    if plugin_err:
        _err(f"Failed to list plugins: {plugin_err}")
        return 1
    if args.json:
        print(json.dumps(plugins, ensure_ascii=False, indent=2))
        return 0
    if args.card:
        if not plugins:
            _print_card("Plugins", [("Status", "No external plugins installed.")], accent="yellow")
            return 0
        for item in plugins:
            name = str(item.get("name", "?"))
            version = str(item.get("version", ""))
            _print_card(
                f"{name}{' v' + version if version else ''}",
                [
                    ("Kind", item.get("kind", "unknown")),
                    ("Source", item.get("source", "unknown")),
                    ("Status", "missing locally" if item.get("installed") is False else "available"),
                ],
                accent="cyan",
            )
        return 0
    if not plugins:
        print("[lun] No external plugins installed.")
        return 0
    for item in plugins:
        name = item.get("name", "?")
        kind = item.get("kind", "unknown")
        source = item.get("source", "unknown")
        version = f" v{item['version']}" if item.get("version") else ""
        status = " [missing locally]" if item.get("installed") is False else ""
        print(f"  - {name}{version} [{kind}] ({source}){status}")
    return 0


def _cmd_upgrade(args: argparse.Namespace) -> int:
    upgrade_self = not args.plugins_only
    upgrade_plugins = not args.self_only

    if upgrade_self:
        result = subprocess.run(
            [sys.executable, "-m", "pip", "install", "--upgrade", "lun"],
            check=False,
        )
        if result.returncode:
            _err(f"Could not upgrade Lun (pip exited with status {result.returncode}).")
            return result.returncode
        print("[lun] Runtime upgrade complete.")

    if upgrade_plugins:
        updated = asyncio.run(upgrade_project_plugins(Path.cwd()))
        if updated:
            print(f"[lun] Updated locked plugins: {', '.join(updated)}")
        else:
            print("[lun] No project-locked plugins to update.")
    return 0


# ---------- Subcommand Handlers ----------
def _cmd_create(args: argparse.Namespace) -> int:
    scaffold = SCAFFOLDS.get(args.kind)
    if scaffold is None:
        _err(f"Unknown scaffold type: {args.kind}")
        return 2

    target = Path(args.directory)
    if target.exists() and not args.force:
        _err(f"{target} already exists (use --force to overwrite generated files).")
        return 1

    for relative, content in scaffold.items():
        path = target / relative
        if path.exists() and not args.force:
            print(f"[lun] {path} already exists (skipped).")
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_text_atomic(path, content)
        print(f"[lun] Created {path}")

    print(f"[lun] Created {args.kind} scaffold: {target}")
    return 0


def _cmd_init(args: argparse.Namespace) -> int:
    target = Path(args.file)
    if target.exists() and not args.force:
        _err(f"{target} already exists (use --force to overwrite).")
        return 1
    _write_text_atomic(target, TEMPLATES[args.template])
    print(f"[lun] Created {args.template} template: {target}")

    if args.env:
        env_ex = target.parent / ".env.example"
        if not env_ex.exists() or args.force:
            _write_text_atomic(env_ex, ENV_EXAMPLE)
            print(f"[lun] Created {env_ex}")
        else:
            print(f"[lun] {env_ex} already exists (skipped).")
    return 0


def _cmd_check(args: argparse.Namespace) -> int:
    entry = _resolve_lun_path(args.file)
    if args.watch and args.json:
        _err("--watch cannot be combined with --json.")
        return 2
    if args.watch and (not math.isfinite(args.interval) or args.interval < 0.1):
        _err("--interval must be finite and at least 0.1 seconds.")
        return 1
    if args.watch:
        return asyncio.run(
            _run_check_with_watch(
                entry,
                poll_interval=args.interval,
                run_lint=not args.no_lint,
                strict=args.strict,
            )
        )

    res = inspect_project(entry, run_lint=not args.no_lint)
    lint_errors = [d for d in res.diagnostics if d.severity == "error"]
    lint_warnings = [d for d in res.diagnostics if d.severity == "warning"]
    toolchain_warnings = _project_toolchain_diagnostics(res.files)
    failed = bool(
        res.errors
        or lint_errors
        or (args.strict and (lint_warnings or toolchain_warnings))
    )

    if args.json:
        payload = {
            "ok": not failed,
            "entry": str(entry),
            "files": [str(p) for p in res.files],
            "entry_statements": res.entry_stmts,
            "errors": [{"file": str(p), "message": m} for p, m in res.errors],
            "diagnostics": [d.to_dict() for d in res.diagnostics],
            "toolchain_diagnostics": toolchain_warnings,
        }
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 1 if failed else 0

    failed_check = _report_check_result(entry, res, strict=args.strict)
    for diagnostic in toolchain_warnings:
        _warn(f"[{diagnostic['runtime']}] (missing_toolchain) {diagnostic['message']}")
    return int(failed_check or (args.strict and bool(toolchain_warnings)))


def _cmd_run(args: argparse.Namespace) -> int:
    entry = _resolve_lun_path(args.file)
    if not entry.exists():
        _err(f"File not found: {entry}")
        return 1
    if args.watch:
        if not math.isfinite(args.interval) or args.interval < 0.1:
            _err("--interval must be finite and at least 0.1 seconds.")
            return 1
        return asyncio.run(
            _run_with_watch(entry, poll_interval=args.interval, run_lint=not args.no_lint)
        )
    asyncio.run(Interpreter().run_file(entry))
    return 0


def _cmd_build(args: argparse.Namespace) -> int:
    src_path = _resolve_lun_path(args.file)
    if not src_path.exists():
        _err(f"File not found: {src_path}")
        return 1
    source = _read_source(src_path)

    fmt = args.to
    if fmt == "python":
        result = to_python(
            source,
            source_name=src_path.name,
            verify=not args.no_verify,
            strict_const=args.strict_const,
            plugin_dirs=args.plugin_dir,
            standalone=not args.no_standalone,
        )
        default_ext = ".py"
    elif fmt == "ast":
        result = to_ast_json(source, compact=args.compact, include_stats=args.stats)
        default_ext = ".ast.json"
    else:
        if _has_comments(source):
            _warn(f"{src_path.name} contains comments that are not preserved by AST formatting.")
        result = to_pretty_lun(source, verify=not args.no_verify)
        default_ext = ".formatted.lun"

    dest = Path(args.output) if args.output else src_path.with_suffix(default_ext)
    if dest.resolve() == src_path.resolve() and fmt == "lun" and _has_comments(source) and not args.force:
        _err("Refusing to overwrite source containing comments. Pass --force to confirm.")
        return 1
    _write_text_atomic(dest, result)
    print(f"[lun] Built {src_path} -> {dest} ({len(result.splitlines())} lines)")
    return 0


def _cmd_fmt(args: argparse.Namespace) -> int:
    src_path = _resolve_lun_path(args.file)
    if not src_path.exists():
        _err(f"File not found: {src_path}")
        return 1
    if args.diff and (args.check or args.write or args.output):
        _err("--diff cannot be combined with --check, --write, or --output.")
        return 2
    source = _read_source(src_path)
    has_comments = _has_comments(source)
    formatted = to_pretty_lun(source, verify=not args.no_verify)

    if args.diff:
        if has_comments:
            _warn(f"{src_path}: comments are not preserved by AST formatting.")
        diff = difflib.unified_diff(
            source.splitlines(keepends=True),
            formatted.splitlines(keepends=True),
            fromfile=str(src_path),
            tofile=f"{src_path} (formatted)",
        )
        print("".join(diff), end="")
        return 1 if source != formatted else 0

    if args.check:
        if has_comments:
            _warn(f"{src_path}: contains comments that AST formatting would strip.")
        if source != formatted:
            _err(f"[fmt] Needs formatting: {src_path}")
            return 1
        print(f"[lun:fmt] Already formatted: {src_path}")
        return 0

    if args.write:
        if has_comments and not args.force:
            _err(
                f"{src_path} contains comments that AST formatting would strip. "
                "Re-run with --force to format in place anyway."
            )
            return 1
        if has_comments:
            _warn(f"Stripped comments while formatting {src_path}.")
        if formatted != source:
            _write_text_atomic(src_path, formatted)
        print(f"[lun:fmt] Formatted in place: {src_path}")
        return 0

    if args.output:
        dest = Path(args.output)
        if dest.resolve() == src_path.resolve() and has_comments and not args.force:
            _err(
                f"{src_path} contains comments that AST formatting would strip. "
                "Re-run with --force to overwrite."
            )
            return 1
        if has_comments:
            _warn(f"{src_path}: comments were not preserved in formatted output.")
        _write_text_atomic(dest, formatted)
        print(f"[lun:fmt] Wrote formatted output: {dest}")
        return 0

    if has_comments:
        _warn(f"{src_path}: comments were not preserved in formatted output.")
    print(formatted, end="")
    return 0


def _cmd_eval(args: argparse.Namespace) -> int:
    async def _run_once() -> None:
        _load_dotenv_fallback(Path.cwd() / ".env")
        interp = Interpreter()
        try:
            stmts = Parser(tokenize(args.code)).parse()
            if len(stmts) == 1 and isinstance(stmts[0], ExprStmt):
                res = await interp.eval_expr(stmts[0].expr, interp.globals)
                if res is not None:
                    print(lun_to_str(res))
            else:
                await interp.exec_block(stmts, interp.globals)
        finally:
            await interp.close_resources()

    asyncio.run(_run_once())
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lun",
        description=f"lun v{LUN_VERSION} CLI — run, check, format, and build .lun scripts",
    )
    parser.add_argument("-v", "--version", action="version", version=f"lun v{LUN_VERSION}")
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help="Color output policy (default: auto; respects NO_COLOR)",
    )

    sub = parser.add_subparsers(dest="command")

    p_create = sub.add_parser("create", help="Create a web, app, API, bot, or Lavalink scaffold")
    p_create.add_argument("kind", choices=tuple(SCAFFOLDS), help="Project scaffold type")
    p_create.add_argument("directory", nargs="?", default="lun-project", help="Destination directory")
    p_create.add_argument("--force", action="store_true", help="Overwrite existing generated files")

    p_init = sub.add_parser("init", help="Create a starter .lun file")
    p_init.add_argument("file", nargs="?", default="bot.lun", help="Destination path (default: bot.lun)")
    p_init.add_argument("--template", choices=tuple(TEMPLATES), default="bot", help="Starter template")
    p_init.add_argument("--env", action="store_true", help="Also generate .env.example")
    p_init.add_argument("--force", action="store_true", help="Overwrite existing files")

    p_run = sub.add_parser("run", help="Run a .lun script or Discord bot")
    p_run.add_argument("file", help="Path to .lun file")
    p_run.add_argument("--watch", action="store_true", help="Auto-reload when .lun files change")
    p_run.add_argument("--interval", type=float, default=1.0, help="Watch poll interval in seconds (>= 0.1)")
    p_run.add_argument("--no-lint", action="store_true", help="Skip static AST lint checks in watch mode")

    p_check = sub.add_parser("check", help="Check syntax and static diagnostics of a .lun project")
    p_check.add_argument("file", help="Path to .lun file")
    p_check.add_argument("--strict", action="store_true", help="Treat warnings as errors")
    p_check.add_argument("--no-lint", action="store_true", help="Run syntax check only")
    p_check.add_argument("--json", action="store_true", help="Emit JSON check report")
    p_check.add_argument("--watch", action="store_true", help="Re-check files when they change")
    p_check.add_argument(
        "--interval", type=float, default=1.0, help="Watch poll interval in seconds (>= 0.1)"
    )

    p_build = sub.add_parser("build", help="Transpile/export a .lun file")
    p_build.add_argument("file", help="Path to .lun file")
    p_build.add_argument("--to", choices=("python", "ast", "lun"), default="python", help="Target format")
    p_build.add_argument("-o", "--output", help="Output file path")
    p_build.add_argument("--strict-const", action="store_true", help="Fail Python build on const reassignment")
    p_build.add_argument("--no-verify", action="store_true", help="Skip generated Python/lun verification")
    p_build.add_argument("--no-standalone", action="store_true", help="Omit __main__ runner for embeddable async main(bot)")
    p_build.add_argument("--plugin-dir", action="append", default=None, help="Extra plugin directory (repeatable)")
    p_build.add_argument("--compact", action="store_true", help="Minify JSON output for --to ast")
    p_build.add_argument("--stats", action="store_true", help="Include AST node statistics for --to ast")
    p_build.add_argument("--force", action="store_true", help="Allow overwriting source with comments when --to lun")

    p_fmt = sub.add_parser("fmt", help="Format a .lun file")
    p_fmt.add_argument("file", help="Path to .lun file")
    p_fmt.add_argument("-w", "--write", action="store_true", help="Format file in place")
    p_fmt.add_argument("-o", "--output", help="Write formatted output to another file")
    p_fmt.add_argument("--check", action="store_true", help="Exit with code 1 if file is not formatted")
    p_fmt.add_argument("--force", action="store_true", help="Allow stripping comments when writing in place")
    p_fmt.add_argument("--diff", action="store_true", help="Show a unified diff without writing changes")
    p_fmt.add_argument("--no-verify", action="store_true", help="Skip re-parse verification")

    p_eval = sub.add_parser("eval", help="Execute a quick inline .lun snippet")
    p_eval.add_argument("code", help="LunBOT code string")

    sub.add_parser("repl", help="Launch interactive lun REPL")

    p_doctor = sub.add_parser("doctor", help="Inspect Python, packages, plugins, and environment setup")
    doctor_format = p_doctor.add_mutually_exclusive_group()
    doctor_format.add_argument("--json", action="store_true", help="Emit JSON report")
    doctor_format.add_argument("--card", action="store_true", help="Display a color-aware terminal dashboard")

    p_plugins = sub.add_parser("plugins", help="List installed and project-locked plugins")
    plugins_format = p_plugins.add_mutually_exclusive_group()
    plugins_format.add_argument("--json", action="store_true", help="Emit JSON list")
    plugins_format.add_argument("--card", action="store_true", help="Display each plugin in a terminal card")

    p_upgrade = sub.add_parser("upgrade", help="Upgrade Lun and project-locked plugins")
    upgrade_target = p_upgrade.add_mutually_exclusive_group()
    upgrade_target.add_argument("--self-only", action="store_true", help="Upgrade only the Lun runtime")
    upgrade_target.add_argument("--plugins-only", action="store_true", help="Upgrade only locked plugins")

    for subparser in sub.choices.values():
        subparser.add_argument(
            "--color",
            choices=("auto", "always", "never"),
            default=argparse.SUPPRESS,
            help="Color output policy (default: auto; respects NO_COLOR)",
        )

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    if not args.command:
        parser.print_help()
        return 0

    handlers = {
        "create": _cmd_create,
        "init": _cmd_init,
        "run": _cmd_run,
        "check": _cmd_check,
        "build": _cmd_build,
        "fmt": _cmd_fmt,
        "eval": _cmd_eval,
        "repl": lambda _a: asyncio.run(_run_repl()),
        "doctor": _cmd_doctor,
        "plugins": _cmd_plugins,
        "upgrade": _cmd_upgrade,
    }

    color_token = _set_color_mode(args.color)
    try:
        try:
            return handlers[args.command](args)
        except KeyboardInterrupt:
            print("\n[lun] Stopped.", file=sys.stderr)
            return 0
        except (LunSyntaxError, LunRuntimeError, TranspileError) as exc:
            source = ""
            filename = getattr(args, "file", None)
            if filename:
                path = _resolve_lun_path(filename)
                if path.is_file():
                    try:
                        source = _read_source(path)
                        filename = str(path)
                    except OSError:
                        source = ""
            elif hasattr(args, "code"):
                source = args.code
                filename = "<eval>"
            if source:
                _render_source_diagnostic(f"{type(exc).__name__}: {exc}", source, str(filename))
            else:
                _err(f"{type(exc).__name__}: {exc}")
            return 1
        except Exception as exc:
            _err(f"{type(exc).__name__}: {exc}")
            return 1
    finally:
        _reset_color_mode(color_token)


if __name__ == "__main__":
    raise SystemExit(main())
