# lun

**Lun scripting language (`v2.6.0`)** — An async scripting language designed for Discord bots (with Components V2 support), automation, and CLI tooling. The core runtime has no third-party runtime dependencies; optional integrations and plugins can be installed when needed.

![Lun scripting language project card](docu/assets/lun-project-card.svg)

- **Repository:** https://github.com/Airi-official/lun
- **Issues / Bug Reports:** https://github.com/Airi-official/lun/issues
- **Python Required:** `>= 3.10` (supports 3.10 – 3.14)
- **Author & Copyright:** **Sairi(N)** (ต้นกล้า)
- **Develop and expand domestically.:** **Thailand**
- **License:** See [LICENSE](LICENSE)
- **Discord Server Support:** SOON

---

## Table of Contents

- [Highlights](#highlights)
- [Installation](#installation)
- [Quick Start](#quick-start)
- [.env Configuration and Security](#env-configuration-and-security)
- [Language Guide](#language-guide)
- [Lun User and Developer Guideline](docu/guideline.md)
- [Thai Learning Guide](docu/learning-guide-th.md)
- [Built-in Globals and Methods](#built-in-globals-and-methods)
- [Standard Library Modules](#standard-library-modules)
- [Discord Bot and Components V2](#discord-bot-and-components-v2)
- [CLI Command Reference](#cli-command-reference)
- [Transpiler, AST, and Formatter](#transpiler-ast-and-formatter)
- [Release and Distribution](docu/release-and-distribution.md)
- [Development Roadmap](docu/roadmap.md)
- [Update Notes](docu/Update.md)
- [Using as a `discord.py` Plugin](#using-as-a-discordpy-plugin)
- [Building an External Plugin (`lun.plugins`)](#building-an-external-plugin-lunplugins)
- [Project Structure and Testing](#project-structure-and-testing)
- [Gotchas and Troubleshooting](#gotchas-and-troubleshooting)
- [Copyright and Third-Party Dependencies](#copyright-and-third-party-dependencies)

---

## Highlights

- **Transparent Async:** No need to write `await` in `.lun` scripts — the runtime and transpiler automatically handle async calls (HTTP, SQLite, sleep, Discord API, and more).
- **Zero-Dependency Core:** Built strictly on the Python stdlib, making it lightweight and easy to run on servers, containers, and mobile Python environments.
- **Discord Components V2 Ready:** Build Containers, Sections, Thumbnails, Separators, ActionRows, Buttons, Select Menus, and Modals with clean event handlers (`on bot.slash`, `on bot.button`, `on bot.select`, `on bot.modal`).
- **Two Built-in Databases:**
  - `store` — Key-value JSON store with atomic writes (`fsync` + `os.replace`) and automatic corrupt-file backups.
  - `sqlite` — Async SQLite wrapper with WAL mode (plus fallback), foreign keys, and `transaction()` support.
- **Full CLI and Static Checker:** Includes `--watch` hot-reload, static linting for common errors/warnings (`const` reassignment, `return` outside functions, hardcoded tokens), an interactive REPL, a formatter, and `lun doctor`.
- **Continuous Static Checks:** `lun check bot.lun --watch` re-checks syntax, imports, and diagnostics when files change without executing the program.
- **Project Toolchain Diagnostics:** `lun doctor --json` reports Node.js, Go, .NET, and C++ availability; strict project checks report missing runtimes used by `polyglot.run()`.
- **Project Plugin Manager:** `use plugin_name` can install a matching Python Lun plugin automatically, lock package hashes in `lun.lock`, and cache files per project. Use `lun plugins` to inspect plugins and `lun upgrade` to update them.
- **Polyglot Runtime:** Call Node.js, Go, C#, and C++17 programs through `polyglot.run()` using project-local scripts and JSON stdin/stdout.
- **Built-in Transpiler:** Compile `.lun` scripts into standalone or embeddable (`--no-standalone`) **Async Python (`.py`)**, export **AST JSON**, and format `.lun` source code.

---

## Installation

### 1. Core Runtime Only (Python stdlib)
Best for general scripting, HTTP requests, JSON store, SQLite, and CLI tools.

```bash
pip install lun
```

### 2. With Discord Bot Support
| Extra | Additional Packages | Best For |
|---|---|---|
| `env` | `python-dotenv>=1.0.0` | Optional `.env` package; the core has a stdlib reader |
| `discord` | `discord.py>=2.3.0`, `aiohttp>=3.9.0`, `python-dotenv` | Standard Discord bots (with fallback when `LayoutView` is unavailable) |
| `discord-v2` | `discord.py>=2.6.0`, `aiohttp>=3.9.0`, `python-dotenv` | Discord bots using native Components V2 (`LayoutView`) |
| `all` | Same as `discord` + `env` | Standard full bot installation |
| `dev` | `pytest>=8.0`, `pytest-asyncio>=0.23`, `ruff>=0.6` | Development, linting, and running tests |

```bash
# Discord support (2.3+)
pip install "lun[discord]"

# Discord native Components V2 (discord.py 2.6+)
pip install "lun[discord-v2]"

# Install the current source from GitHub (until the PyPI release is published)
pip install "lun @ git+https://github.com/Airi-official/lun.git"

# Update to the latest commit
pip install --upgrade lun
```

> **Registry status:** Stable package metadata is prepared, but PyPI/npm
> publication has not been performed yet.

### npm launcher

The npm package exposes the same `lun` command by forwarding to Python 3.10+.
Install the runtime and launcher (the npm package must first be published):

```bash
python3 -m pip install lun
npm install --global lun-lang
lun --version
```

Set `LUN_PYTHON` if Python is installed under a non-default executable path.
The Python distribution is `lun`; the separately published npm launcher
remains `lun-lang`. Both target version `2.6.0`.

### Termux package

Build a local `.deb` package on Termux or a Linux host with `dpkg-deb`:

```bash
bash packaging/termux/build.sh
apt install ./packaging/termux/dist/lun_2.6.0_all.deb
```

The `.deb` includes the Python runtime source and depends on Termux's `python`
package. `pkg install lun` becomes available only after the package is
published to a Termux APT repository configured on the device.

See [Release and Distribution](docu/release-and-distribution.md) for registry
status and the release checklist.

### 3. Editable Install for Development
```bash
git clone [https://github.com/Airi-official/lun.git](https://github.com/Airi-official/lun.git)
cd lun
pip install -e ".[discord-v2,dev]"
```

---

## Quick Start

```bash
# 1. Inspect Python, packages, plugins, and .env configuration
lun doctor

# 2. Generate a starter bot file and .env.example
lun init bot.lun --template bot --env

# 3. Check syntax and static diagnostics (including all local imports)
lun check bot.lun

# 4. Run the bot with watch mode (auto-restarts on file changes)
lun run bot.lun --watch

# 5. Inspect installed and project-locked plugins
lun plugins

# 6. Upgrade Lun and project-locked plugins when desired
lun upgrade
```

Create a plain script or a slash-only bot (with privileged intents disabled):

```bash
lun init hello.lun --template script
lun init slash_bot.lun --template minimal --env
```

---

## `.env` Configuration and Security

Using `--env` creates a `.env.example` file. Copy it to `.env` and fill in your real credentials:

```env
DISCORD_TOKEN=your_discord_bot_token_here
# Optional: set a test server ID for instant slash command syncing during development
DEV_GUILD_ID=
```

- The runtime loads `.env` with a built-in Python standard-library reader (checking both the script directory and current working directory).
- **Never hardcode tokens in `.lun` files** — always use `env("DISCORD_TOKEN")` (`lun check` flags hardcoded secrets with the `hardcoded_secret` warning).
- **Never commit `.env` or database files (`*.db`, `bot_data.json`)** to Git.

---

## Language Guide

### 1. Variables, Constants, and Data Types

```js
let count = 0              // Mutable variable
const APP_NAME = "LunBOT"  // Constant (cannot be reassigned)

// Primitive types
let integer = 42
let decimal = 3.14
let color = 0x5865F2       // Hex literal (handy for Discord colors)
let active = true
let empty = null

// Strings and template strings (nesting supported)
let name = "Sairi"
let msg = `Hello ${name}! Theme color: ${color}`
let nested = `Result: ${`Sum = ${10 + 20}`}`
let escaped = `Literal \${name} works directly`

// Lists and dicts
let items = ["a", "b", "c"]
let profile = {
    name: "Luna",
    "max-retries": 3,
    tags: ["bot", "v2"]
}

// Comments
// Single-line comment
/* Multi-line
   block comment */
```

### 2. Operators

| Category | Operators | Notes |
|---|---|---|
| Arithmetic | `+`, `-`, `*`, `/`, `%`, `**` | `+` concatenates when either side is a string; `**` is right-associative (`2 ** 3 ** 2 == 512`, `-2 ** 2 == -4`) |
| Compound Assignment | `+=`, `-=`, `*=`, `/=`, `%=`, `**=` | Evaluates the target object/index only once |
| Comparison | `==`, `!=`, `<`, `>`, `<=`, `>=`, `in`, `not in` | e.g., `"bot" not in tags` |
| Logical | `and` / `&&`, `or` / `||`, `not` / `!` | Supports short-circuit evaluation |
| Null Coalescing | `??` | Returns the right-hand side only when the left-hand side is `null` (preserves `""`, `0`, `false`) |

```js
let prefix = profile.prefix ?? "!"              // "!" because profile.prefix is null
let zero = 0 ?? 99                              // 0 (not overwritten)
let power = 2 ** 3 ** 2                         // 512
let missing = "admin" not in ["mod", "member"]  // true
```

### 3. Conditionals, Loops, and Error Handling

```js
// if / else if / else (parentheses around conditions are optional)
let score = 85
if (score >= 80) {
    print("A")
} else if (score >= 70) {
    print("B")
} else {
    print("C")
}

// while
let i = 0
while (i < 3) {
    i += 1
    if (i == 2) {
        continue
    }
    print(`Round ${i}`)
}

// for-in over a list (1 variable or 2 variables: index, value)
for item in ["x", "y", "z"] {
    print(item)
}
for idx, item in ["x", "y", "z"] {
    print(`${idx}: ${item}`)
}

// for-in over a dict
for k, v in { name: "Luna", ver: "2.2.0" } {
    print(`${k} = ${v}`)
}

// try / catch / throw (error object exposes err.error_type and err.message)
try {
    throw "Sample error message"
} catch (err) {
    print(`[${err.error_type}] ${err.message}`)
}
```

### 4. Functions, Default Parameters, and Closures

```js
fn greet(name, title = "Hello, ") {
    return `${title}${name}`
}
print(greet("Luna"))
print(greet(title = "Welcome, ", name = "Luna"))

// Anonymous functions & higher-order methods
let nums = [1, 2, 3, 4, 5]
let result = nums
    .filter(fn(x) { return x % 2 == 0 })
    .map(fn(x) { return x * 10 })
    .reduce(fn(acc, x) { return acc + x }, 0)

print(result) // 60
```

> **Note:** A bare `return` on its own line will not accidentally consume the statement on the following line.

### 5. Importing Modules and Local `.lun` Files

```js
// Built-in modules or external plugins
use math
use time as t

// Local .lun files (the .lun extension is optional; cached with circular import protection)
use "./utils.lun" as utils
use "./helpers"

print(t.unix())
print(utils.format_name("Sairi"))
```

### 6. Event Handler Syntax (`on`)

```js
// Without spec arguments
on bot.ready() {
    print(`Online as ${bot.user}`)
}

// With spec arguments + handler parameters
on bot.command("ping") (ctx) {
    ctx.reply(`Pong! ${bot.latency_ms}ms`)
}
```

---

## Built-in Globals and Methods

### Global Built-ins
| Function | Description |
|---|---|
| `print(...)` | Prints values formatted via `lun_to_str` (`null`, `true`/`false`, lists, dicts) |
| `len(x)` | Returns the length of a list, string, or dict |
| `str(x)`, `int(x)`, `float(x)`, `bool(x)` | Type conversions |
| `abs(x)`, `min(...)`, `max(...)`, `round(x, n?)`, `sum(seq)`, `sorted(seq)` | Math and sorting helpers |
| `type(x)` | Returns type name (`"null"` for `null`) |
| `range(...)` | Builds a `list` of integers for the given range |
| `keys(dict)`, `values(dict)` | Extracts keys or values as a list from a dict |
| `env(key, default?)` | Reads an environment variable or `.env` entry |
| `sleep(seconds)` | Async pause (`asyncio.sleep`) |

### Built-in Methods & Properties
- **List (`.length`):** `push`/`append`, `unshift`, `pop(idx?)`, `shift`, `join(sep?)`, `includes`, `index_of`, `reverse`, `clear`, `concat`, `unique` (distinguishes `1` from `true`), `sort(desc?)`, `sum`, `slice(start?, end?)`, `map`, `filter`, `for_each`, `find`, `some`/`any`, `every`/`all`, `count`, `reduce(fn, init?)`
- **String (`.length`):** `upper`, `lower`, `trim`, `trim_start`, `trim_end`, `lines`, `chars`, `is_empty`, `split(sep?, maxsplit?)` (supports `split("")`), `replace`/`replace_all(old, new, count?)`, `starts_with`, `ends_with`, `includes`, `index_of`, `repeat`, `pad_start(len, fill?)`, `pad_end(len, fill?)`, `slice(start?, end?)`
- **Dict (`.length`):** `keys`, `values`, `entries`, `has`, `get(k, default?)`, `set(k, v)`, `remove`/`pop(k, default?)`, `clear`, `merge(other?)`, `update(other)`

---

## Standard Library Modules

### `math`
`pi`, `e`, `floor`, `floor_div`, `ceil`, `round`, `sqrt`, `abs`, `pow`, `log`, `sin`, `cos`, `min`, `max`, `sum`, `mean`, `random`, `randint`, `choice`, `shuffle`, `clamp`

### `time`
`now()`, `unix()`, `now_ms()`, `iso()`, `from_iso(str)` (supports trailing `Z`), `format(fmt?, ts?)`, `tag(ts?, style?)` (creates Discord `<t:epoch:style>` timestamps), `sleep(sec)`

### `json`
`parse(raw)`, `try_parse(raw, default?)`, `stringify(obj, indent?)`

### `regex`
`test(pattern, text)`, `match(pattern, text)`, `search(pattern, text)`, `find_all(pattern, text)`, `replace(pattern, repl, text, count?)`, `split(pattern, text, maxsplit?)`, `escape(text)`

### `fs`
`read(p)`, `write(p, data)`, `append(p, data)`, `read_json(p, default?)`, `write_json(p, data, indent?)`, `exists(p)`, `is_file(p)`, `is_dir(p)`, `mkdir(p)`, `list(p?)`, `stat(p)`, `remove(p)`

### `http` (Async)
Provides `get`, `post`, `put`, `patch`, and `delete`, returning `{ ok, status, text, json, headers }` (plus `error` on connection failures).

```js
use http

let res = http.get(
    "[https://api.github.com/repos/Airi-official/lun](https://api.github.com/repos/Airi-official/lun)",
    { "Accept": "application/vnd.github+json" },
    10
)

if (res.ok && res.json != null) {
    print(`${res.json.full_name} — ⭐ ${res.json.stargazers_count}`)
} else {
    print(`HTTP Error ${res.status}: ${res.text}`)
}
```

> **Parameter order:** `http.get/delete(url, headers?, timeout?, params?)` and `http.post/put/patch(url, body?, headers?, timeout?, params?)`

### `term`
`print_table(rows)`, `spinner(text)`, `progress(current, total)`, `box(title, content)`, `style(text, color, bold?)`, and `color_enabled()`. ANSI colors are enabled only for supported terminals and respect `NO_COLOR`.

### `web` (Async, standard library only)
Register routes with `on web.get("/path") (req, res) { ... }` and `on web.post("/path") (req, res) { ... }`. Requests expose `method`, `path`, `params`, `query`, `headers`, `json()`, and `text()`; responses provide `status(code)`, `json(value)`, `html(value)`, and `send(value)`. Middleware is registered with `web.use(fn(req, res, next) { ... })`; serve files with `web.static("/assets", "./public")`; start the server with `web.listen(8080, "127.0.0.1")`.

```js
use web

on web.get("/users/:id") (req, res) {
    res.json({ id: req.params.id, search: req.query.q ?? null })
}

on web.post("/users") (req, res) {
    res.status(201).json(req.json())
}

web.listen(8080)
```

See [`examples/web_api.lun`](examples/web_api.lun) for a combined web API and terminal UI example.

### `store` (Atomic Persistent JSON Store)
`store.open(filename?)` exposes: `get`, `get_or_set`, `has`, `set`, `update`, `push`, `inc`, `delete`, `clear`, `keys`, `values`, `all`

```js
use store

const db = store.open("bot_data.json")
let clicks = db.inc("clicks", 1)
db.push("history", `click #${clicks}`)
print(db.get("history", []))
```

> **Note:** `db.get()` returns a deep copy (`deepcopy`) to prevent silent in-memory mutations. Always persist updates back with `db.push()` or `db.set()`.

### `sqlite` (Zero-Dependency Async SQLite)
`sqlite.open(filename?)` (supports `":memory:"`) and `sqlite.close_all()` expose: `execute`, `executemany`, `transaction`, `fetch_one`, `fetch_all`, `fetch_value`, `executescript`, `tables`, `table_exists`, `close`

```js
use sqlite

const db = sqlite.open("data/economy.db")
db.execute(`
    CREATE TABLE IF NOT EXISTS wallets (
        user_id TEXT PRIMARY KEY,
        balance INTEGER NOT NULL DEFAULT 0
    )
`)

db.execute("INSERT OR IGNORE INTO wallets (user_id, balance) VALUES (?, ?)", ["u1", 100])
db.execute("INSERT OR IGNORE INTO wallets (user_id, balance) VALUES (?, ?)", ["u2", 50])

// Atomic transfer (all commit or all roll back)
db.transaction([
    ["UPDATE wallets SET balance = balance - ? WHERE user_id = ?", [25, "u1"]],
    ["UPDATE wallets SET balance = balance + ? WHERE user_id = ?", [25, "u2"]]
])

let rows = db.fetch_all("SELECT user_id, balance FROM wallets ORDER BY user_id")
for row in rows {
    print(`${row.user_id}: ${row.balance}`)
}
```

---

## Discord Bot and Components V2

The `discord` module is lazily loaded, so non-bot scripts run fine even without `discord.py` installed. Below is a slash-only Components V2 bot (run `lun init bot.lun --template bot --env` to scaffold the full dashboard with Buttons, Select Menus, and Modals):

```js
use discord

const ui = discord.ui
const bot = discord.bot("!", {
    intents: {
        // Keep privileged intents disabled for slash-only bots (Least Privilege)
        message_content: false,
        members: false
    }
})

on bot.ready() {
    print(`[lun] Online as ${bot.user} | Native LayoutView: ${discord.has_native_v2}`)
    bot.set_status(`${bot.guild_count} servers | ${bot.latency_ms}ms`, "watching", "online")
}

on bot.error(err) {
    print(`[lun:hook] ${err.type} (${err.code}): ${err.message}`)
}

on bot.slash("hello", "Greet the user with Components V2") (ctx) {
    ctx.defer(true)
    ctx.send_v2(ui.container([
        ui.text(`### Hello ${ctx.author.mention}!`),
        ui.separator(true, "small"),
        ui.text(`Current latency: \`${bot.latency_ms}ms\``)
    ], { accent: "#5865F2" }), true)
}

const token = env("DISCORD_TOKEN")
if (token == null || token == "") {
    print("[lun:error] Missing DISCORD_TOKEN. Configure it in your .env file.")
} else {
    bot.start(token, env("DEV_GUILD_ID"))
}
```

> **Tip:** Do not call `ctx.defer()` before `ctx.show_modal(...)` — Discord forbids opening a modal after an interaction has already been deferred.

---

## CLI Command Reference

All errors and warnings are written to `stderr` so they never corrupt piped or redirected `stdout` output.

Use the global `--color auto|always|never` option before or after a command.
`auto` is the default and respects terminal capability, `NO_COLOR`, and
`FORCE_COLOR`.

| Command | Usage & Key Flags |
|---|---|
| `lun -v` / `--version` | Show version (`lun v2.6.0`) |
| `lun create <kind> [directory]` | Create a project scaffold (`web\|app\|gateway\|discord\|telegram\|slack\|line\|lavalink\|node\|go\|csharp\|cpp\|automation\|blockchain`, `--force`) |
| `lun init [file]` | Generate a starter file (`--template bot\|minimal\|script`, `--env`, `--force`) |
| `lun run <file>` | Run a `.lun` file (`--watch`, `--interval SEC` min `0.1`, `--no-lint`) |
| `lun check <file>` | Check syntax, recursive imports, and static lint (`--strict`, `--no-lint`, `--json`, `--watch`, `--interval`) |
| `lun build <file>` | Transpile/export (`--to python\|ast\|lun`, `-o PATH`, `--strict-const`, `--no-verify`, `--no-standalone`, `--plugin-dir DIR`, `--compact`, `--stats`, `--force`) |
| `lun fmt <file>` | Format `.lun` source (`-w`/`--write`, `-o PATH`, `--check`, `--diff`, `--force`, `--no-verify`) |
| `lun eval "<code>"` | Execute a quick inline `.lun` snippet, e.g. `lun eval "2 ** 3 ** 2"` |
| `lun repl` | Launch interactive REPL (commands: `:help`, `:vars`, `:load <file>`, `:cancel`, `:reset`, `:exit` / `exit`) |
| `lun doctor` | Inspect Python, SQLite, packages, LayoutView V2, plugins, and `.env` (`--json`, `--card`) |
| `lun plugins` | List installed and project-locked plugins (`--json`, `--card`) |
| `lun upgrade` | Upgrade Lun and project-locked plugins (`--self-only`, `--plugins-only`) |

Use `lun doctor --card` or `lun plugins --card` for bordered terminal cards.
The existing text output remains the default; `--json` remains available for
scripts and CI.

### Platform Scaffolds

Create a runnable foundation for web, PWA-style applications, API gateways,
Discord, Telegram, Slack, LINE, or Lavalink:

```bash
lun create web my-site
lun create app my-app
lun create gateway my-api
lun create discord my-discord-bot
lun create telegram my-telegram-bot
lun create slack my-slack-bot
lun create line my-line-bot
lun create lavalink my-music-bot
lun create node my-node-project
lun create go my-go-project
lun create csharp my-csharp-project
lun create cpp my-cpp-project
lun create automation my-automation
lun create blockchain my-local-chain
```

Scaffolds generate `.lun` entry files and starter assets such as HTML, CSS,
JavaScript, PWA manifest/service worker files, and `.env.example` credentials.
They are starting points and require platform credentials or upstream services
before they can connect externally.

Language scaffolds demonstrate multi-file Lun imports and calling Node.js,
Go, C#, or C++ code over JSON stdin/stdout:

```lun
use polyglot
let result = polyglot.run("node", "worker.mjs", { name: "World" })
print(result.stdout)
```

`polyglot.run(runtime, file, input = null, timeout = 30)` supports `node`,
`go`, `dotnet` (`.csproj`), and `cpp` (compiled as C++17). The child process is
started without a shell, receives JSON input on stdin, and returns captured
`stdout`, `stderr`, and `exit_code`. Scripts must resolve inside the Lun
project directory; runtimes/toolchains must be installed locally. This is
process execution: run only projects you trust.

The `blockchain` scaffold is an educational hash-chain demo for local use; it
does not implement consensus, networking, wallets, or a production blockchain.

### Hello World and Multiple Files

```lun
// hello.lun
use "./src/greeting.lun" as greeting
print(greeting.hello("World"))
```

```lun
// src/greeting.lun
fn hello(name) {
    return `Hello, ${name}!`
}
```

Run with `lun run hello.lun`. A local `.lun` module can contain reusable
functions and values for a project; imports are resolved relative to the
importing file and cached with circular-import detection.

The repository includes runnable examples: `lun run examples/hello_world.lun`,
`lun run examples/multi_file.lun`, and (with Node.js installed)
`lun run examples/polyglot_node.lun`.

### Check & Format Examples

```bash
# Strict check (treat warnings as errors) with JSON output for CI
lun check bot.lun --strict --json

# Re-check on edits without executing the file
lun check bot.lun --watch

# Preview formatted output without overwriting the source file
lun fmt bot.lun

# Inspect formatting changes as a unified diff
lun fmt bot.lun --diff

# Format in place (CLI blocks overwriting files with comments unless --force is passed)
lun fmt bot.lun -w --force
```

---

## Transpiler, AST, and Formatter

```bash
# Build a standalone Async Python script (syntax-verified automatically)
lun build bot.lun --to python -o bot.py --strict-const

# Build an embeddable module (omits if __name__ == "__main__")
lun build welcome.lun --to python --no-standalone -o welcome_mod.py

# Export compact AST JSON with node statistics
lun build bot.lun --to ast --compact --stats -o bot.ast.json
```

### Static Diagnostics Checked by `lun check`
- **Errors:** `duplicate_param`, `const_reassign`, `invalid_return` (`return` outside a function/`on` handler), `invalid_loop_ctl` (`break`/`continue` outside a loop)
- **Warnings:** `hardcoded_secret` (token literal passed to `.start("...")`), `unreachable_code`, `duplicate_binding`, `reserved_name`

### Direct Python API

```python
from lun.transpiler import to_python, to_ast_json, to_pretty_lun, analyze_source, transpile_file

py_code = to_python('const x = 2 ** 3\nprint(`val=${x}`)', strict_const=True)
diags = analyze_source('const a = 1\na = 2')
```

---

## Using as a `discord.py` Plugin

Attach a `.lun` script directly into an existing `commands.Bot`:

```python
import discord
from discord.ext import commands
import lun

class MyBot(commands.Bot):
    async def setup_hook(self):
        await lun.attach_to_bot(self, "plugins/welcome.lun")
        await self.tree.sync()

intents = discord.Intents.default()
bot = MyBot(command_prefix="!", intents=intents)
```

Or compile with `lun build welcome.lun --to python --no-standalone -o welcome_mod.py` and invoke it as a Python module:

```python
import welcome_mod

await welcome_mod.main(attached_bot=bot)
```

---

## Building an External Plugin (`lun.plugins`)

Register an entry point in your plugin's `pyproject.toml`:

```toml
[project]
name = "lun-example-hello"
version = "1.0.0"

[project.entry-points."lun.plugins"]
lun_example_hello = "lun_example_hello:build_module"
```

Expose a `build_module(interp)` callable returning a `dict` of functions/values to expose in `.lun` scripts:

```python
# lun_example_hello.py
def build_module(interp):
    return {
        "version": "1.0.0",
        "greet": lambda name: f"Hello, {name} from plugin!",
    }
```

Publish the plugin distribution on PyPI using the same normalized name as its
entry point (for this example, `lun-example-hello`). When a script runs
`use lun_example_hello`, Lun
installs that distribution without prompting, verifies its `lun.plugins`
entry point, and records the resolved versions and SHA-256 hashes in the
project's `lun.lock`. Keep that lockfile under version control; installed
packages are cached under `.lun/packages/`.

The package must return a dictionary of names to values/callables through its
entry-point builder. Ordinary Python libraries are not automatically treated
as Lun plugins. `LUN_NO_AUTO_INSTALL=1` disables installation during script
execution. Plugin auto-installation requires pip 22.2 or newer for hashed
installation reports. Plugins execute in the Lun process and are not
sandboxed. npm packages are not Python plugins; use `polyglot.run()` for
project-local Node.js and other supported language processes over JSON stdio.

For local development, install the plugin (`pip install -e .`), verify it with
`lun plugins`, and import it from `.lun`:

```js
use lun_example_hello

print(lun_example_hello.version)
print(lun_example_hello.greet("Sairi"))
```

---

## Project Structure and Testing

```text
lun/
├── pyproject.toml
├── README.md
├── LICENSE
├── docu/
│   ├── Update.md
│   ├── learning-guide-th.md
│   ├── release-and-distribution.md
│   └── roadmap.md
├── examples/
│   └── web_api.lun
├── packaging/
│   ├── npm/                 # npm CLI launcher (delegates to Python)
│   └── termux/              # Termux .deb builder
├── tests/
└── src/
    └── lun/
        ├── core.py            # Lexer, Parser, AST, Async Interpreter, stdlib, JSON Store, SQLite
        ├── transpiler.py      # AST -> Async Python, AST JSON, Formatter, Static Analyzer
        ├── cli.py             # CLI commands, watch mode, REPL, doctor
        ├── discord_bridge.py  # discord.py & Components V2 bridge
        ├── plugin.py          # Entry-point & plugin loader
        └── package_manager.py # Auto-install, lockfile, and plugin upgrades
```

```bash
# Run lint and tests (requires the dev extra)
ruff check src tests
pytest
```

---

## Gotchas and Troubleshooting

1. **`lun fmt -w` blocks overwriting files with comments:** The formatter reconstructs code from the AST, which drops comments. Pass `--force` (or back up the file first) if you intentionally want to strip comments.
2. **Floor division:** `//` starts a single-line comment in `.lun`; use `math.floor_div(a, b)` for floor division.
3. **Files from mobile or Windows editors:** The CLI reads source files using `utf-8-sig`, automatically stripping any UTF-8 BOM (`\ufeff`).
4. **Slash commands do not show up after startup:** Set `DEV_GUILD_ID` in `.env` to sync instantly to a test server (global sync can take several minutes).
5. **Prefix command `!ping` does not respond:** Confirm `intents.message_content: true` is set in code **and** that **Message Content Intent** is enabled in the Discord Developer Portal.

---

## Copyright and Third-Party Dependencies

**Copyright (c) 2026 Sairi(N)** — See the [`LICENSE`](LICENSE) file in the repository root for license terms.

### Third-Party Dependencies
Optional packages installed separately remain under their respective owners' licenses:
- [`discord.py`](https://github.com/Rapptz/discord.py) — MIT License
- [`aiohttp`](https://github.com/aio-libs/aiohttp) — Apache-2.0 License
- [`python-dotenv`](https://github.com/theskumar/python-dotenv) — BSD-3-Clause License
