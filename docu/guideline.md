# Lun User and Developer Guideline

This guide is for students, users, and developers who are new to the `.lun`
language. It covers the first steps, core syntax, data design, project
structure, Python interoperability, safety, and testing. The goal is to explain
both **how to write Lun** and **what a Lun program should be responsible for**.

> **Scope:** Lun is an async scripting language and runtime for automation,
> Discord bots, web/API projects, and developer tools. Lun is not Python syntax
> with different keywords, and not every Python library or behavior is
> available in `.lun`. The language is evolving; check the README, examples,
> and tests for the version you use before relying on an API.

## Contents

- [1. Getting started](#1-getting-started)
- [2. Language basics](#2-language-basics)
- [3. Data and data design](#3-data-and-data-design)
- [4. Conditions, loops, and functions](#4-conditions-loops-and-functions)
- [5. Files and project structure](#5-files-and-project-structure)
- [6. Choosing the right module](#6-choosing-the-right-module)
- [7. Working with Python](#7-working-with-python)
- [8. Safety and operational cautions](#8-safety-and-operational-cautions)
- [9. Checking, debugging, and testing](#9-checking-debugging-and-testing)
- [10. Common terminology](#10-common-terminology)
- [11. Guidance for instructors and project maintainers](#11-guidance-for-instructors-and-project-maintainers)
- [Further reading](#further-reading)

## 1. Getting started

Lun requires Python 3.10 or later. The core runtime uses the Python standard
library, so ordinary `.lun` scripts do not need additional runtime
dependencies. While the package is not published to PyPI, install it from the
repository:

```bash
python -m pip install "lun @ git+https://github.com/Airi-official/lun.git"
lun --version
```

Create a starter script, check it, then run it:

```bash
lun init hello.lun --template script
lun check hello.lun
lun run hello.lun
```

`lun check` parses and analyzes the program without executing it. `lun run`
executes the file. Check code before running it, especially when it came from
another person or project.

```lun
const greeting = "Hello"
let learner = "Lun"
print(`${greeting}, ${learner}!`)
```

## 2. Language basics

### 2.1 Variables and constants

- Use `let` for a binding whose value may be reassigned.
- Use `const` for a binding that must not be reassigned.
- Prefer `const` when reassignment is not needed.
- `const` does not automatically make a list or dictionary deeply immutable.
  Be deliberate about which functions receive mutable values.

```lun
const MAX_ATTEMPTS = 3
let attempts = 0
attempts += 1
```

Choose names that explain intent, such as `student_name`, `retry_count`, or
`database_path`, rather than vague names like `x` or `data` when the value has a
specific meaning.

### 2.2 Data types

Common values include:

| Type | Examples | Typical use |
|---|---|---|
| Integer / number | `12`, `3.5` | Counts and measurements |
| String | `"hello"` | Text |
| Boolean | `true`, `false` | A yes/no state |
| Null | `null` | No value or an unknown value |
| List | `["red", "blue"]` | An ordered collection |
| Dictionary | `{ name: "Mali", score: 9 }` | Named key-value data |

`null` is not an empty string, zero, or `false`:

```lun
let nickname = null
let display_name = nickname ?? "New user"
let zero = 0 ?? 10              // Still 0
let empty_text = "" ?? "Replace" // Still ""
```

Use `??` to provide a fallback only for `null`. Do not use it as if it replaced
all empty or false-like values: `""`, `0`, and `false` may be valid values.

### 2.3 Strings, templates, and comments

Use template strings to interpolate values:

```lun
let name = "Mali"
let message = `Welcome, ${name}`
let calculation = `The sum is ${10 + 20}`
```

Interpolation uses `${...}`. Escape it when you need the literal `${`
characters. Make sure quotes and backticks are properly closed.

Single-line comments begin with `//`; block comments use `/* ... */`:

```lun
// Explain the reason or a constraint, not just what the next line says.
let timeout_seconds = 10
```

`//` starts a comment; it is not floor division. Use
`math.floor_div(a, b)` when integer floor division is intended.

### 2.4 Operators and evaluation

Lun supports arithmetic operators `+ - * / % **`, comparisons
`== != < > <= >= in not in`, logical operators `and or not` (with `&& || !`
aliases), compound assignment, and null coalescing `??`:

```lun
let has_access = "admin" in roles
let should_skip = not is_active or attempts >= MAX_ATTEMPTS
let squared = 4 ** 2
```

Use parentheses to make intent clear when expressions combine several
operators:

```lun
let total = (unit_price * quantity) + shipping_fee
```

`and` and `or` short-circuit: the right-hand expression may not be evaluated
when the left-hand side already determines the result. Avoid putting required
side effects in the right-hand side of a logical expression.

## 3. Data and data design

Before choosing a data structure, ask who owns the data, how it changes, and
how to recover if it is missing or malformed. Avoid placing every concern in
one large dictionary.

### 3.1 Choose a list or dictionary

- Use a **list** when order matters or you have multiple items, such as tasks.
- Use a **dictionary** when each value has a meaningful name, such as profile
  fields or settings.
- Prefer stable, descriptive keys (`"user_id"`, `"created_at"`).
- Keep field types consistent. Do not sometimes store a string and sometimes a
  list in the same field without a clear contract.

```lun
let student = {
    id: "stu-1042",
    name: "Mali",
    active: true,
    courses: ["LUN101", "LUN102"]
}

let assignments = [
    { id: "a1", title: "Variables", completed: false },
    { id: "a2", title: "Functions", completed: true }
]
```

Use `.get(key, default)` when a key may be absent, and `??` when the value may
be `null`:

```lun
let course = student.get("course", "Not enrolled")
let label = student.nickname ?? student.name
```

### 3.2 Update data deliberately

Read the value you need, compute the change, then write it back with an
operation that makes the intent clear:

```lun
let profile = {
    name: "Mali",
    preferences: { theme: "dark" }
}

profile.name = "Mali S."
profile.preferences.theme = "light"
```

For `store`, do not assume that mutating an object returned by `get()` saves it
back. Values returned by reads are copies to prevent unpersisted edits to live
state. Write the updated value with `set()` or use a store mutation method:

```lun
use store
const db = store.open("classroom.json")

db.set("course", { title: "Lun Basics", enrolled: 24 })
db.inc("visits", 1)
db.push("announcements", "Submit by Friday")
```

The JSON store performs synchronous file I/O. It is suitable for small local
data, but measure its impact before using it for frequent or large writes.
Choose SQLite when you need relational queries, multiple tables, or
transactions.

### 3.3 Design data for external systems

Before sending data to HTTP services, databases, or a polyglot process, check:

1. Which values are required and which are optional?
2. Do the data types match the external API contract?
3. Is the value supplied by an untrusted user?
4. What should happen when a value is missing or malformed?
5. Is it necessary to store or transmit sensitive or personal information?

`polyglot.run()` passes JSON through stdin and captures stdout/stderr and the
exit code. Send only JSON-compatible values such as strings, numbers, booleans,
null, lists, and dictionaries. Do not pass runtime objects, credentials, or
unnecessary user data to a child process.

## 4. Conditions, loops, and functions

### 4.1 Conditions and loops

```lun
if (score >= 80) {
    print("Pass")
} else if (score >= 50) {
    print("Needs revision")
} else {
    print("Try again")
}

for index, assignment in assignments {
    print(`${index}: ${assignment.title}`)
}
```

`for item in list` visits values. `for index, item in list` visits an index and
value; iterating over a dictionary with two variables visits keys and values.
Use `while` when the number of iterations depends on a condition, and make sure
there is a reachable exit to avoid an infinite loop:

```lun
let attempt = 0
while (attempt < MAX_ATTEMPTS) {
    attempt += 1
}
```

### 4.2 Functions and named arguments

Put a coherent responsibility in a function, accept its inputs as parameters,
and return the result:

```lun
fn calculate_average(scores) {
    if (len(scores) == 0) {
        return null
    }
    return sum(scores) / len(scores)
}

let average = calculate_average([8, 9, 10])
```

Use defaults for optional values and named arguments when they improve
readability:

```lun
fn create_label(name, prefix = "Learner") {
    return `${prefix}: ${name}`
}

let label = create_label(name = "Mali", prefix = "Student")
```

Lun reports missing required arguments, excess arguments, unknown or duplicate
keyword names, and positional arguments after a keyword argument. Fix the call
site rather than hiding the problem behind an inappropriate default.

Anonymous functions are useful as callbacks to methods such as `map`, `filter`,
and `reduce`:

```lun
let passing_scores = [45, 80, 91].filter(fn(score) {
    return score >= 50
})
```

### 4.3 Handle errors

Use `try`/`catch` when there is a meaningful recovery or user-facing response:

```lun
try {
    let config = json.parse(fs.read("settings.json"))
    print(config.theme)
} catch (err) {
    print(`Could not read settings: ${err.message}`)
}
```

Do not catch an error and silently pretend the operation succeeded. If an error
cannot be recovered from, report useful context or rethrow it. Fix the first
syntax diagnostic before investigating later errors, since they may be
cascading errors from the same source location.

### 4.4 Async behavior without `await`

Several built-ins, including HTTP, web, SQLite, and `sleep()`, use async
operations. The Lun runtime handles awaiting these operations when called from
`.lun`, so Lun scripts do not use Python-style `await`:

```lun
use http

let response = http.get("https://example.com", {}, 10)
if (response.ok) {
    print(response.status)
}
```

This does not make every operation non-blocking. Some filesystem and JSON
store APIs perform synchronous I/O, and CPU-heavy work can still block the
event loop. Keep long-running work out of request handlers or use a suitable
service/process boundary.

## 5. Files and project structure

Separate files by responsibility, such as the entry point, configuration,
domain logic, and integrations. Avoid putting every route, database operation,
and formatter in one file.

```text
course-app/
├── main.lun
├── modules/
│   ├── students.lun
│   └── grading.lun
├── public/
├── .env.example
└── .gitignore
```

Import a local module using a path relative to the importing file:

```lun
use "./modules/grading.lun" as grading
let result = grading.calculate_average([8, 9, 10])
```

The `.lun` extension may be omitted. Use aliases to avoid name collisions.
Avoid circular imports such as A → B → A because initialization order and
dependencies become difficult to reason about.

Keep `.env`, databases, caches, and generated outputs out of source control.
Use `.env.example` for key names and placeholders only:

```env
SERVICE_TOKEN=
PORT=8080
```

### Recommended daily workflow

```bash
lun check main.lun --strict --watch
# Edit the source in another terminal.
lun run main.lun
```

`check --watch` reruns syntax, import, and static checks when files change; it
does not execute the program. Use `run --watch` only when you intend the
program to restart after each source change.

## 6. Choosing the right module

| Task | Start with | Notes |
|---|---|---|
| General calculations | Global helpers or `use math` | Use `math.floor_div`, not `//` |
| JSON encoding/decoding | `use json` | Handle malformed data and choose defaults deliberately |
| File access | `use fs` | Validate paths and handle errors; avoid overwriting important files |
| HTTP client | `use http` | Set a timeout; inspect `ok`, status, and response body |
| Key-value persistence | `use store` | Best for small JSON-backed local data |
| Queries/transactions | `use sqlite` | Manage connection and resource lifecycles |
| Web/API server | `use web` | Validate input, limit requests, and protect internal data |
| Terminal output | `use term` | Improves presentation; it is not a substitute for persistent logs |
| Node/Go/.NET/C++ | `use polyglot` | Requires a local toolchain; run trusted source only |
| Discord bot | `use discord` | Install optional extras, configure intents, protect the token |

Check the [README](../README.md) for supported APIs and signatures before using
them in production. Some integrations require SDKs, credentials, or external
services.

## 7. Working with Python

Lun uses Python as its runtime host and can transpile `.lun` to Python, but
`.lun` is not Python syntax. Do not assume that every Python API can be called
from Lun.

| Concept | Lun | Python | Difference |
|---|---|---|---|
| Mutable binding | `let count = 1` | `count = 1` | `let` is Lun syntax |
| Constant binding | `const LIMIT = 10` | Conventionally uppercase names | Lun prevents reassignment of the binding |
| Function | `fn add(a, b) { ... }` | `def add(a, b): ...` | Lun uses braces for blocks |
| Conditional | `if (ok) { ... }` | `if ok: ...` | Parentheses are accepted in Lun |
| Null | `null` | `None` | Different spelling |
| Boolean | `true`, `false` | `True`, `False` | Lowercase in Lun |
| Null fallback | `value ?? fallback` | `value if value is not None else fallback` | `??` checks null, not falsiness |
| Anonymous function | `fn(x) { return x * 2 }` | `lambda x: x * 2` or `def` | Lun functions can contain multiple statements |
| Local module import | `use "./mod.lun" as mod` | `import mod` | Lun imports `.lun` files using a path |
| Async call | Call supported APIs normally | `await` inside an async function | Lun runtime handles async calls |
| Exception handling | `try { ... } catch (err) { ... }` | `try: ... except ...:` | Syntax and error objects differ |
| Floor division | `math.floor_div(a, b)` | `a // b` | In Lun, `//` begins a comment |

### Choosing which parts to write in each language

- Use `.lun` for orchestration, small business rules, automation, and glue code
  where a readable script is useful.
- Use Python packages when you need a large library ecosystem, specialized
  type checking, data science, or an integration not available in Lun.
- Use `lun build file.lun --to python` to inspect or generate Python output,
  but treat generated Python as an artifact when `.lun` is your source of truth.
- Use the Python API (`lun.run_file`, `lun.run_code`, or
  `lun.attach_to_bot`) when embedding the runtime in a Python application,
  following the documented API.
- Do not expect edits to generated Python to update the original `.lun` file.

Python callables and plugins may receive arguments according to their Python
signatures and can run in the same process. Lun does not sandbox Python code.

### Polyglot bridge

`polyglot.run(runtime, file, input = null, timeout = 30)` uses JSON
stdin/stdout to invoke Node.js, Go, a .NET project, or C++17 source:

```lun
use polyglot
let result = polyglot.run("node", "worker.mjs", { name: "Mali" }, 10)
print(result.stdout)
```

The result contains `stdout`, `stderr`, and `exit_code`. A failed child process
raises an error rather than returning a success-shaped result. Choose a
reasonable timeout and send only required input. A subprocess executes a real
program; the bridge is not a sandbox or a security scan.

## 8. Safety and operational cautions

### 8.1 Secrets and configuration

- Never hardcode API keys, Discord tokens, passwords, or private URLs in `.lun`.
- Read configuration using `env("SERVICE_TOKEN")` and keep real values in an
  uncommitted `.env` file.
- `.env.example` should contain key names and placeholders only, never real
  credentials.
- Run `lun check` and fix `hardcoded_secret` warnings. Static analysis is not a
  secret scanner and cannot detect every case.
- If a secret was committed, revoke or rotate it with the provider immediately.
  Removing it from the current file does not invalidate copies in Git history.

### 8.2 Input and network

- Treat request bodies, query strings, forms, files, and user-provided values as
  untrusted. Validate types, sizes, ranges, and formats before use.
- Set timeouts for HTTP and upstream services.
- Do not expose internal errors, stack traces, environment values, or
  filesystem paths to end users.
- Consider rate limits, authentication, and CORS for externally accessible
  services.
- Avoid building shell commands from user input. Never run user-submitted
  scripts as subprocesses.

### 8.3 Filesystem, database, and plugins

- Validate paths, especially those derived from requests. Restrict reads and
  writes to the intended project area, and avoid overwriting system files.
- Back up data before migrations or destructive edits. Add a schema/version
  strategy when the stored format changes.
- Use SQLite when relational constraints, queries, or transactions are needed;
  test rollback and failure paths.
- Python plugins run with the same permissions as Lun and are not sandboxed.
  Review their source, package, permissions, and dependencies before install.
- Set `LUN_NO_AUTO_INSTALL=1` to disable automatic Python plugin installation
  in environments where dependency changes must be controlled.
- `polyglot.run()` launches real processes. Use trusted project files and do
  not include secrets in JSON input unless strictly necessary.

## 9. Checking, debugging, and testing

### 9.1 Useful CLI commands

```bash
lun --version
lun check main.lun
lun check main.lun --strict
lun check main.lun --json
lun check main.lun --watch
lun run main.lun
lun run main.lun --watch
lun fmt main.lun --diff
lun build main.lun --to python -o main.py
lun doctor --json
```

- `check` parses the entry file and local imports and runs static diagnostics.
  `--strict` makes warnings fail the check.
- `check --watch` repeats checks when source changes without executing the
  program. Watch mode cannot be combined with `--json`.
- `run` executes the script; run watch mode restarts it after changes.
- `fmt --diff` shows proposed changes before editing a file.
- `doctor` checks Python, optional integrations, plugins, and toolchains.

The formatter reconstructs source from the AST and may remove comments. The CLI
protects in-place formatting of files with comments unless `--force` is
provided. Review the diff and commit or back up the source first.

### 9.2 Write useful tests

Test behavior users can observe, not just whether a function was called:

- Normal cases: valid input produces the expected result.
- Boundaries: empty lists, null, zero, empty strings, maximum/minimum values.
- Errors: missing arguments or keys, missing files, network timeouts, malformed
  JSON.
- Side effects: files/store contain expected values on success and remain
  consistent after failure.
- Safety: paths outside the project, secrets in output, and unusual input.

Before submitting work, run:

```bash
lun check main.lun --strict
python -m pytest
ruff check src tests
git diff --check
```

For a new feature, add a regression test under `tests/` that fails with the old
behavior and passes with the fix. Prefer tests that run without a live Discord
connection or production service; use mocks, fakes, and non-sensitive fixtures.

## 10. Common terminology

| Term | Meaning in software development |
|---|---|
| Runtime | The system that evaluates Lun programs and manages async calls |
| Interpreter | The part that directly processes Lun source/AST |
| Transpiler | A tool that converts Lun source to Python or AST JSON |
| AST | A tree representation of statements and expressions after parsing |
| Parser | The component that checks token order and builds an AST |
| Lexer / tokenizer | The component that splits source into tokens such as identifiers, operators, and strings |
| Static diagnostic | An issue found by source analysis without running the program |
| Import | Bringing another module or file into a program |
| Callable | A value that can be invoked, such as a function, method, or plugin |
| Callback | A function passed to an API to be called later, such as `map(fn(x) {...})` |
| Async / asynchronous | Work that can wait for I/O without blocking the entire event loop |
| Event loop | The scheduler for coroutines and asynchronous tasks |
| Exception | A signal that an operation failed and needs handling or propagation |
| Persistence | Keeping data after a program exits, such as in JSON or SQLite |
| Atomic write | A write strategy that reduces the risk of leaving a partially written file |
| Environment variable | Configuration supplied to a process rather than embedded in source |
| Plugin | A Python package that adds runtime capabilities; it is trusted code |
| Polyglot | A multi-language program; Lun calls child runtimes through a JSON protocol |
| Scaffold | Generated starter files, not a finished production system |
| Regression test | A test that prevents a previously fixed bug from returning |

## 11. Guidance for instructors and project maintainers

### For lessons

1. Start with output, variables, and data types before teaching HTTP, bots, or
   plugins.
2. Ask learners to predict expression results before running them to practice
   precedence and null behavior.
3. Teach the difference between syntax errors, runtime errors, and incorrect
   results; each requires a different debugging approach.
4. Build exercises in stages: input → validation → calculation → output →
   error handling → persistence.
5. Use fixtures and sample data. Never use students' real credentials.
6. Ask students to explain data-structure and error-handling decisions rather
   than only memorizing syntax.

### For feature and project design

Before implementation, define:

- **Users and goals:** Who uses the feature, and what outcome do they need?
- **Input/output contract:** What is accepted, returned, or displayed, and in
  what format?
- **Data model:** Fields, types, optionality, unique keys, and lifecycle.
- **Failure behavior:** What happens on network failure, missing files, invalid
  input, or duplicate work?
- **Security boundary:** What is trusted, where are secrets stored, and what
  permissions does the process have?
- **Test plan:** Normal, edge, error, and side-effect cases to verify.
- **Operational needs:** Logging, timeouts, backups, migrations, and recovery.

Start with the smallest feature that proves the end-to-end flow. Add retries,
caching, automation, or platform integrations only when requirements justify
them. Avoid putting an entire system into one handler, and do not assume a
project scaffold already includes authentication, monitoring, rate limiting,
or deployment.

## Further reading

- [README: language, built-ins, and APIs](../README.md)
- [Step-by-step learning guide](learning-guide-th.md)
- [Runnable examples](../examples/)
- [Development roadmap](roadmap.md)
- [Update notes](Update.md)
- [Package build and distribution](release-and-distribution.md)
