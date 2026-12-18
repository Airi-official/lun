# Update Notes

## 2026-12-18 — `2.3.5.0.2-alpha`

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

## 2026-12-18 — `2.3.5.0.1-alpha`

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
