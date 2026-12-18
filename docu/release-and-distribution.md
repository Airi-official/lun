# Release and Distribution

## Canonical Version

The canonical release version is `2.3.5.0.2-alpha`, defined once in
`src/lun/__init__.py`. Hatch reads it through `pyproject.toml`, and the CLI
imports the same value. The Python distribution is named `lun-lang`; the
Python import package and command remain `lun`.

The version string is valid PEP 440. Python wheel filenames may normalize the
`-alpha` suffix to `a0`, while the package metadata retains the canonical
version. npm requires strict SemVer, so its corresponding prerelease version
is `2.3.5-alpha.0.2`.

## Package Targets

| Target | Package / command | Runtime requirement |
|---|---|---|
| PyPI | `lun-lang`; `lun` console command | Python 3.10+; core has no runtime dependencies |
| npm | `lun-lang`; `lun` executable | Node 16+ plus Python 3.10+ with `lun-lang` installed |
| Termux | `lun-lang` `.deb`; `lun` executable | Termux `python` package |

Install the Python core and optional Discord Components V2 support with:

```sh
python3 -m pip install lun-lang
python3 -m pip install "lun-lang[discord-v2]"
```

The npm launcher delegates to `python -m lun`. It does not bundle or install a
second interpreter:

```sh
python3 -m pip install lun-lang
npm install --global lun-lang
```

On Windows, use `py -3 -m pip install lun-lang`. Set `LUN_PYTHON` to select a
non-default Python executable.

Build a local Termux-compatible package with:

```sh
bash packaging/termux/build.sh
apt install ./packaging/termux/dist/lun-lang_2.3.5.0.2-alpha_all.deb
```

The script builds a `.deb`; it does not publish an APT repository. `pkg install
lun-lang` requires the `.deb` to be uploaded to a signed Termux APT repository
and its package index to be published.

## Publication Status

The packaging configuration and local build paths are prepared, but no
registry/repository publication has been performed:

- The Python wheel builds with the `lun-lang` project name and the canonical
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

1. Update `__version__` in `src/lun/__init__.py`; keep the npm version as a
   valid SemVer mapping.
2. Run the tests and build the Python wheel/sdist.
3. Preview the npm package with `npm pack --dry-run`.
4. Build and inspect the Termux package with `packaging/termux/build.sh`.
5. Publish to PyPI/npm only with an authorized account. For Termux,
   additionally publish the package and index to the configured APT repository.
6. Update this document and the README with the actual publication links and
   registry versions.

## Language Feature Status

Function calls reject missing required and excess positional arguments.
Keyword arguments are not implemented yet. The proposed syntax is
`call(value, guild=server)`. The parser should retain keyword pairs on each
`Call` node; the interpreter should bind them by parameter name and forward
them to Python callables; the transpiler should emit and forward `**kwargs`.
Preserve left-to-right argument evaluation, reject duplicate names, and test
both `lun run` and generated Python before documenting the feature as available.

```lun
fn sync_for_guild(client, server) {
    client.tree.sync(guild=server)
}
```
