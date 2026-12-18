# lun-lang npm launcher

This package installs the `lun` command and delegates execution to Python; it
does not bundle a second copy of the interpreter. Install the Python runtime
once, then use the npm launcher:

```sh
python3 -m pip install lun-lang
npm install --global lun-lang
lun --version
```

On Windows, use `py -3 -m pip install lun-lang`. The launcher selects Python
3.10 or newer and verifies that `lun` is importable before forwarding all
arguments to `python -m lun`. Set `LUN_PYTHON` to an executable path to choose
a particular Python installation.

The canonical project version is `2.3.5.0.2-alpha`. npm requires SemVer's
three-part release version, so its corresponding prerelease version is
`2.3.5-alpha.0.2`.
