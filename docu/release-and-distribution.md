# Release and Distribution

## Canonical Version

The canonical stable release version is `2.6.0`, defined once in
`src/lun/__init__.py`. Hatch reads it through `pyproject.toml`, and the CLI
imports the same value. The Python distribution, import package, and command
are named `lun`. The npm launcher remains `lun-lang` because the npm name
`lun` is already registered by another publisher.

`2.6.0` is valid for both PEP 440 and npm SemVer.

The stable 2.x line follows Semantic Versioning: compatible `.lun`, CLI, and
plugin API additions use minor releases; compatible fixes use patch releases;
breaking changes require a new major version. The `lun.plugins` entry-point
contract is supported throughout 2.x.

## Package Targets

| Target | Package / command | Runtime requirement |
|---|---|---|
| PyPI | `lun`; `lun` console command | Python 3.10+; core has no runtime dependencies |
| npm | `lun-lang`; `lun` executable | Node 16+ plus Python 3.10+ with `lun` installed |
| Termux | `lun` `.deb`; `lun` executable | Termux `python` package |

Install the Python core and optional Discord Components V2 support with:

```sh
python3 -m pip install lun
python3 -m pip install "lun[discord-v2]"
```

The npm launcher delegates to `python -m lun`. It does not bundle or install a
second interpreter:

```sh
python3 -m pip install lun
npm install --global lun-lang
```

On Windows, use `py -3 -m pip install lun`. Set `LUN_PYTHON` to select a
non-default Python executable.

Build a local Termux-compatible package with:

```sh
bash packaging/termux/build.sh
apt install ./packaging/termux/dist/lun_2.6.0_all.deb
```

The script builds a `.deb`; it does not publish an APT repository. `pkg install
lun` requires the `.deb` to be uploaded to a signed Termux APT repository
and its package index to be published.

## Publication Status

The GitHub source release for `v2.5.0` is published. Version `2.6.0` is the
current local release target; package registry publication has not been
performed:

- The Python wheel builds with the `lun` project name and the canonical
  version metadata.
- The npm tarball can be previewed with `npm pack --dry-run` from
  `packaging/npm/`; it has not been published to npm.
- The Termux `.deb` can be built locally; it has not been added to an APT
  repository.

Registry publication requires an authorized publisher and credentials. Before
publishing, verify the release contents and account/package ownership, then
publish each ecosystem independently. Do not treat a successful local package
build as a registry release.

## Release Checklist

1. Update `__version__` in `src/lun/__init__.py` and the matching `version` in
   `packaging/npm/package.json`; keep both values in sync.
2. Run `python -m pytest tests/test_packaging.py` to verify version metadata,
   then run the test suite and build the Python wheel/sdist.
3. Preview the npm package with `npm pack --dry-run`.
4. Build and inspect the Termux package with `packaging/termux/build.sh`.
5. Publish to PyPI/npm only with an authorized account. For Termux,
   additionally publish the package and index to the configured APT repository.
6. Update this document and the README with the actual publication links and
   registry versions.

## Language Feature Status

Function calls reject missing required and excess positional arguments.
Keyword arguments use `call(value, guild=server)`. The parser retains ordered
`CallArg` nodes, the interpreter binds names by parameter contract, and the
transpiler emits the same keyword arguments to generated Python. Arguments are
evaluated left to right; duplicate names, unknown names, missing required
parameters, and positional arguments after keyword arguments are rejected.
Tests cover Lun functions, built-in methods, AST JSON, formatting, and
interpreter/transpiler parity.

```lun
fn sync_for_guild(client, server) {
    client.tree.sync(guild=server)
}
```

## Platform Scaffold Status

`lun create` provides local starting projects for web, app, gateway, Discord,
Telegram, Slack, LINE, and Lavalink use cases. Scaffolds use the existing
`web`, `http`, Discord, filesystem, and environment facilities; they do not
claim hosted deployment or imply that external credentials are available.
Live platform integrations require provider credentials and webhook or
application configuration outside the Lun runtime.

The `polyglot` module can run Node.js, Go, C# project, and C++17 files with
JSON input over stdin and captured process output. It does not invoke a shell,
limits execution time, and requires the resolved script to stay under the
project root. This is still arbitrary program execution: projects must be
reviewed and trusted before running.

## Project Plugin Management

When `use <plugin_name>` names an unavailable module, Lun installs the
same-named Python distribution into `.lun/packages/`, verifies its
`lun.plugins` entry point, and records the resolved artifacts and SHA-256
hashes in the project-root `lun.lock`. Commit `lun.lock` for reproducible
installs. This is automatic and executes third-party Python code; only run
scripts from trusted sources. Plugins run in Lun's Python process and are not
a security sandbox; incompatible dependency versions may conflict. Set
`LUN_NO_AUTO_INSTALL=1` to disable automatic installation.
Automatic installation requires pip 22.2 or newer.

`lun upgrade --plugins-only` refreshes locked plugins. npm packages are not
loaded into the Python runtime; a separate plugin protocol is planned before
adding that capability.
