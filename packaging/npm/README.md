# lun-lang npm launcher

This package installs the `lun` command and delegates execution to Python; it
does not bundle a second copy of the interpreter. Install the Python runtime
once, then use the npm launcher:

```sh
python3 -m pip install lun
npm install --global lun-lang
lun --version
```

On Windows, use `py -3 -m pip install lun`. The launcher selects Python
3.10 or newer and verifies that `lun` is importable before forwarding all
arguments to `python -m lun`. Set `LUN_PYTHON` to an executable path to choose
a particular Python installation.

The Python runtime distribution is named `lun` on PyPI. The npm launcher is
published separately as `lun-lang`. Both use version `2.6.0`.
