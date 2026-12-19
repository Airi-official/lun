# Development Roadmap

This document proposes a development sequence for Lun after `2.6.0`.
It is a planning document, not a release commitment. New language behavior should
not be described as available until the interpreter and transpiler implement it
consistently and the relevant tests pass.

## Current Baseline

The current implementation combines several responsibilities in a small number
of large modules:

- `core.py` contains tokenization, parsing, AST nodes, the interpreter, built-in
  methods, and standard-library modules including `web`, `store`, and `sqlite`.
- `transpiler.py` contains AST analysis, Python generation, AST JSON export, and
  the `.lun` formatter.
- `cli.py` contains command handling, project/import inspection, watch mode,
  the REPL, diagnostics, and setup/doctor commands.
- `discord_bridge.py` contains Components V2 builders and validation, Discord
  wrappers, event handling, and bot lifecycle integration.
- `plugin.py` handles plugin discovery and registration as well as attaching,
  detaching, and reloading scripts on an existing Discord bot.

The repository currently has focused pytest coverage for packaging, CLI, runtime,
`web`, `term`, polyglot execution, and project scaffolds. The current full Ruff
baseline may include existing findings outside CI-focused paths; re-run Ruff
after changes rather than relying on a fixed historical count.

## Priorities

### Correctness and compatibility

**Keyword arguments** are implemented for Lun calls, built-in methods, Python
callables, plugins, and Discord wrappers through the shared call path.
`call(value, guild=server)` retains ordered call arguments with an optional name:

```python
@dataclass
class CallArg:
    name: str | None
    value: Any

@dataclass
class Call:
    callee: Any
    args: list[CallArg]
```

Argument evaluation is left to right. The parser and binder reject duplicate
names, unknown names, missing required parameters, and positional arguments
after a keyword argument. Built-in methods use explicit supported-parameter
contracts. Also tighten
current function-call handling: `LunFunction.call()` currently fills missing
required parameters with `null` and ignores extra positional arguments.

The lexer treats `//` as a line comment, so it cannot also be floor division.
Keep that comment syntax for compatibility; provide an exact `math.floor_div`
or equivalent helper instead of changing tokenization in a patch release.

The formatter reconstructs source from the AST, which does not retain comments.
The CLI currently warns and protects in-place formatting unless `--force` is
passed. Keep that safety behavior until the formatter can preserve source
trivia; a concrete-syntax or token-trivia representation is a longer-term
solution.

`store.get()` and related methods return deep copies by design, avoiding
unpersisted in-memory edits. Document and test that contract. Also test failed
writes: store mutations currently update memory before saving, so a failed
write can leave the in-memory state ahead of the persisted file. Consider
committing an updated snapshot only after the atomic write succeeds. Since the
store performs synchronous file I/O, measure its impact on the async runtime
before deciding whether to add an async facade or thread-offloaded operations.

### Test coverage and lint

Build focused tests around language behavior before moving code:

| Area | Important cases |
|---|---|
| Lexer and parser | Comment boundaries, escaped strings, nested templates, source locations, precedence and associativity, `on` handler forms, invalid targets, keyword argument errors |
| Interpreter | Function arity/defaults, closures, short-circuiting, async calls and callbacks, error conversion, imports and circular imports, resource cleanup |
| Transpiler and formatter | Generated Python compiles, interpreter/transpiler behavior agrees, closures and compound targets behave correctly, AST JSON remains usable, formatted output reparses, comment safeguards work |
| Standard library | Store persistence/corruption/write failures/deep copies; SQLite transactions, rollback and concurrency; HTTP errors; web request limits, malformed requests and static path boundaries |
| CLI and plugins | Diagnostics and JSON output, watch/reload behavior, plugin conflict resolution, attach/detach rollback and cleanup |
| Discord | Optional-dependency behavior, wrapper conversions, component validation and handler lifecycle; keep tests runnable without connecting to Discord |

Use parametrized tests for syntax and error matrices, and compare interpreter
execution with generated Python for shared language semantics. Keep packaging
tests and add a CI matrix for the declared Python range. For Ruff, capture the
current output, apply safe automatic fixes, then resolve remaining findings
individually. Avoid broad ignores; make `ruff check src tests` and pytest
required CI checks.

## Internal Structure

Refactor incrementally behind the existing public imports. A possible target is:

```text
src/lun/
  ast.py
  lexer.py
  parser.py
  runtime/
    interpreter.py
    calls.py
    methods.py
  stdlib/
    registry.py
    store.py
    sqlite.py
    web.py
    term.py
    fs.py
    http.py
  transpiler/
    __init__.py
    analysis.py
    python.py
    formatter.py
  cli/
    __init__.py
    commands.py
    repl.py
    watch.py
  discord/
    components.py
    wrappers.py
    bot.py
  plugins/
    discovery.py
    registry.py
    attachment.py
```

Start by moving AST node definitions to a module shared by parser, runtime, and
transpiler. Then move standard-library builders behind a registry so adding a
module does not require editing `Interpreter.__post_init__` in several ways.
Factor repeated AST traversal into visitor helpers where the traversal
semantics match. Split formatter, analyzer, and Python generation only after
their tests exist.

Keep `lun.transpiler` and the currently documented Python API stable through
re-exports. For Discord, extract component construction/validation first, then
wrappers and bot lifecycle. For plugins, separate discovery/selection from
attachment lifecycle and cleanup. Avoid changing all boundaries in one
release.

## Feature Ideas

### Near-term

- Stabilize the polyglot JSON-stdio contract and add optional-runtime CI smoke
  jobs for Node.js, Go, .NET, and C++ on supported runners.
- Project-level polyglot toolchain discovery is available in `lun doctor`;
  `lun check --strict --json` also reports missing runtimes used by a project
  (implemented in `2.6.0`). Optional-runtime CI smoke jobs and explicit SDK
  version compatibility checks remain follow-up work.
- Add reusable automation manifests with explicit triggers, environment
  requirements, dry-run support, and safe secret handling; do not install
  background schedulers implicitly.
- Expand the local blockchain learning example with deterministic tests and
  explain why consensus, networking, signatures, and production security are
  out of scope for the demo.
- Add `lun create` platform foundations for web, app, gateway, bot, and music
  service integrations. Extend each scaffold behind typed adapters instead of
  adding platform-specific monolithic runtime branches.
- Define a shared webhook and outbound-platform protocol for Discord, Telegram,
  Slack, LINE, and future providers. Normalize messages, commands, attachments,
  identities, and reply targets while preserving raw provider payloads.
- Add Lavalink node/session management, track load/search APIs, player state,
  queues, and reconnect lifecycle behind an optional plugin.
- Add API gateway routing, authentication, CORS, rate limits, retries, circuit
  breakers, request/response transforms, and upstream health checks.
- Add web/app project manifests, asset builds, preview servers, PWA checks,
  and visual designer metadata. Treat generated HTML/CSS/JS as inspectable
  source rather than opaque output.
- `lun check --watch` continuously re-checks syntax, imports, and static
  diagnostics without running the program (implemented in `2.5.1`).
- Add reusable fake Discord interactions and bot fixtures for offline script
  tests.
- Measure synchronous store I/O costs and consider an async facade or
  thread-offloaded operations if benchmarks justify the added complexity.

### Longer-term

- Define a versioned plugin protocol and host for npm/Node plugins, including
  process isolation, JSON-compatible value conversion, timeouts, and lifecycle
  cleanup before allowing Node packages into `.lun` scripts.
- Add package signature/provenance checks and platform-aware lockfile hashes
  for project plugins.
- Add a native `.lun` test runner with async tests, assertions, fixtures, and
  deterministic output.
- Preserve comments and source locations through formatting and diagnostics
  using token trivia or a concrete syntax tree.
- Add editor/LSP support using shared parser diagnostics and source spans.
- Provide typed metadata for built-ins and plugins so tooling can validate
  calls and generate completion information.
- Expand Discord testing helpers for Components V2 payloads, interactions, and
  command registration without requiring a live bot connection.

## Step-by-Step Roadmap

1. **Establish the baseline.** Add lexer/parser/runtime/transpiler tests and
   required CI for pytest and Ruff. Record supported Python versions and
   optional Discord dependency jobs.
2. **Fix call semantics and persistence behavior (complete).** Invalid
   positional arity is rejected, default handling is preserved, store write
   failures leave memory and disk consistent, and `math.floor_div` is
   available.
3. **Keyword arguments end to end (complete).** Parser/AST, interpreter binder,
   built-in and Python callable forwarding, transpiler, formatter, AST JSON,
   documentation, and focused regression tests use one compatible call contract.
4. **Improve formatter safety (complete).** `lun fmt --diff` is available for
   read-only inspection, and comment-loss warnings and overwrite protections
   are regression-tested. Plan comment-preserving formatting separately.
5. **Project toolchain diagnostics (complete).** `lun doctor` reports Node.js,
   Go, .NET, and C++ availability. `lun check --strict` identifies missing
   polyglot runtimes used by a project and JSON output exposes the diagnostics.
6. **Extract stable internal seams.** Move AST/lexer/parser first, then stdlib
   registry and transpiler responsibilities. Keep old import paths as
   compatibility facades.
7. **Modularize integrations.** Split Discord component builders, wrappers,
   and bot lifecycle; split plugin discovery from attachment and cleanup.
   Define an npm plugin host protocol only after isolation and serialization
   requirements are specified. Gate each step on focused regression tests.
7. **Ship developer-facing features.** Prioritize `lun test`, editor support,
   and richer Discord test fixtures after parser/runtime interfaces stabilize.

Each milestone should preserve the stdlib-only core and existing `.lun` import
names unless a compatibility change is explicitly versioned and documented.
