# Update Notes

## 2026-12-19 — `2.5.0`

### CLI experience

- Added consistent terminal color control with `--color auto|always|never`,
  while respecting `NO_COLOR` and `FORCE_COLOR`.
- Added opt-in card dashboards for `lun doctor --card` and
  `lun plugins --card`, preserving their existing text and JSON formats.
- Promoted Lun to stable SemVer `2.5.0` across Python, npm, Termux metadata,
  tests, and current documentation.
- Published the GitHub source release. Python wheel, npm launcher, and Termux
  package artifacts were verified locally; they are not published to PyPI,
  npm, or a Termux APT repository.

### Polyglot scripts and project starters

- Added `polyglot.run()` for Node.js, Go, C# project, and C++17 subprocesses
  using JSON stdin/stdout, timeouts, captured output, and project-root path
  checks; child processes are invoked without a shell.
- Added `use crypto` with SHA-256 for local educational examples.
- Added `lun create` starters for Node.js, Go, C#, C++, automation scripts, and
  an explicitly non-production local blockchain hash-chain demonstration.
- Added Hello World and multi-file import examples.
- Added runnable Hello World, local-module, and Node.js bridge examples under
  `examples/`.

### Platform foundations

- Added `lun create` scaffolds for web sites, PWA-style applications, API
  gateways, Discord, Telegram, Slack, LINE, and Lavalink integrations.
- Web and app scaffolds include starter HTML, CSS, JavaScript, server entry
  points, and PWA manifest/service-worker assets where applicable.
- Bot and integration scaffolds include `.env.example` placeholders and a
  runnable or configurable Lun entry point.
- Platform scaffolds are foundations rather than hosted deployments; external
  credentials, webhook registration, and upstream services remain explicit.

### Language calls

- Added keyword arguments for Lun function calls, built-in methods, Python
  callables, plugins, and Discord wrappers.
- Added parser and runtime validation for duplicate names, unknown names,
  missing required parameters, and positional arguments after keyword
  arguments.
- Updated transpilation, formatting, and AST JSON to preserve named call
  arguments.
- Added interpreter/transpiler parity and built-in method regression tests.

## 2026-12-18 — `2.4.0`

### Stable packaging and CLI

- Promoted the canonical version to stable `2.4.0` and renamed the PyPI
  distribution to `lun`, enabling `pip install lun`. The npm launcher remains
  `lun-lang` because `lun` is already registered on npm.
- Added `lun upgrade` for the runtime and project-locked plugins, with
  `--self-only` and `--plugins-only` scopes.
- Added GitHub Actions tests for Python 3.10–3.14 and focused Ruff checks for
  the new package manager and its regression tests.
- Added project-local automatic Python plugin installation on `use
  <plugin_name>`. Only packages exposing the matching `lun.plugins` entry point
  are accepted. Resolved package versions and SHA-256 hashes are recorded in
  `lun.lock`; package files are cached under `.lun/packages/`.
- Added `LUN_NO_AUTO_INSTALL=1` to disable runtime installation. Scripts that
  use automatic plugin installation should only be run when trusted.
- Transpiled Python now uses the same asynchronous module loader and plugin
  manager as interpreted `.lun` scripts.
- npm package installation remains a Python CLI launcher; an npm-to-Lun plugin
  bridge is deferred until a separate protocol is designed.

### Publication status

- The stable Python, npm, and Termux package metadata is prepared locally.
  Nothing has been published to PyPI, npm, or a Termux APT repository.

## 2025-12-18 — `2.3.5.0.2-alpha`

### Runtime and developer tools

- Lun functions now report missing required and excess positional arguments
  instead of silently inserting `null` or ignoring extra values. Optional
  defaults, including explicit `null`, continue to work; collection callbacks
  still receive only the arguments their Lun function declares.
- Made JSON store mutations transactional in memory: a failed atomic file write
  leaves the live data and persisted file unchanged.
- Added `math.floor_div(a, b)` for exact floor division, including negative
  operands, without changing `//` comment syntax.
- Added read-only `lun fmt --diff` output. It returns 1 when formatting changes
  are present, 0 when there are none, and rejects write-related options.

### Version and publication

- Bumped the canonical version to `2.3.5.0.2-alpha`; npm's corresponding
  SemVer version is `2.3.5-alpha.0.2`.
- The Python package, npm launcher, and Termux package have not been published.

## 2023-3-18 — `2.3.5.0.1-alpha`

### Release identity and packaging

- Set `src/lun/__init__.py` as the canonical source for the version. The CLI
  imports this version, and Hatch reads it for Python package metadata.
- Renamed the published Python distribution to `lun-lang` while preserving the
  `lun` import namespace and `lun` command.
- Kept Discord support optional; the core Python package has no mandatory
  third-party runtime dependencies.
- Added an npm package and `lun` launcher. It forwards arguments to
  `python -m lun` and requires Python 3.10+ with `lun-lang` already installed.
  The npm SemVer mapping for the canonical version is `2.3.5-alpha.0.1`.
- Added `packaging/termux/build.sh` to produce a Termux-compatible `.deb` with
  the Python sources and CLI launcher.

### Language and CLI updates

- Added the standard-library `term` module with styled output, tables, boxes,
  spinner and progress rendering.
- Added the async standard-library `web` server with route handlers, path
  parameters, query strings, JSON requests and responses, middleware, and
  static file serving.
- Added `examples/web_api.lun` showing a small JSON API and terminal output.
- Improved CLI syntax diagnostics with source excerpts, line/column carets,
  color-aware labels, and hints; updated the REPL and doctor banners.

### Documentation and compatibility

- Updated the README installation commands, version display, project layout,
  npm requirements, and Termux instructions.
- Added [release and distribution guidance](release-and-distribution.md),
  including publication requirements and the canonical/npm version mapping.
- Existing `.lun` import names and CLI command remain unchanged.
- Keyword arguments remain a design proposal; the syntax
  `call(value, guild=server)` is not implemented in this release.

### Verification and publication status

- The pytest suite passed: 10 tests.
- `lun-lang` wheel metadata, npm package contents, and the Termux `.deb` were
  built and inspected locally.
- The npm launcher ran the Python CLI and reported the canonical version.
- No package was published to PyPI, npm, or a Termux APT repository. `pkg
  install lun-lang` requires publication to a configured Termux APT repository.
- The focused tests lint cleanly. The full repository Ruff check still reports
  11 findings in existing source areas; these were not part of this update.
