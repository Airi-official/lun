#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
REPO_ROOT="$(CDPATH= cd -- "$SCRIPT_DIR/../.." && pwd)"
SOURCE_VERSION="$(sed -n 's/^__version__ = "\([^"]*\)"$/\1/p' "$REPO_ROOT/src/lun/__init__.py")"
TERMUX_PREFIX="/data/data/com.termux/files/usr"
OUTPUT_DIR="${1:-$SCRIPT_DIR/dist}"

if [ -z "$SOURCE_VERSION" ]; then
    printf 'Could not read the canonical version from src/lun/__init__.py\n' >&2
    exit 1
fi

case "$SOURCE_VERSION" in
    *[!A-Za-z0-9.+~-]*)
        printf 'Unsupported Debian package version: %s\n' "$SOURCE_VERSION" >&2
        exit 1
        ;;
esac

if ! command -v dpkg-deb >/dev/null 2>&1; then
    printf 'dpkg-deb is required to build the Termux package.\n' >&2
    exit 1
fi

WORK_DIR="$(mktemp -d "${TMPDIR:-/tmp}/lun-lang-termux.XXXXXX")"
trap 'rm -rf "$WORK_DIR"' EXIT

PACKAGE_ROOT="$WORK_DIR/package"
SITE_ROOT="$PACKAGE_ROOT$TERMUX_PREFIX/lib/lun-lang"
mkdir -p \
    "$SITE_ROOT" \
    "$PACKAGE_ROOT$TERMUX_PREFIX/bin" \
    "$PACKAGE_ROOT$TERMUX_PREFIX/share/doc/lun-lang"
cp -R "$REPO_ROOT/src/lun" "$SITE_ROOT/"
find "$SITE_ROOT/lun" -type d -name __pycache__ -prune -exec rm -r -- {} +
find "$SITE_ROOT/lun" -type f \( -name '*.pyc' -o -name '*.pyo' \) -delete
cp "$REPO_ROOT/LICENSE" "$PACKAGE_ROOT$TERMUX_PREFIX/share/doc/lun-lang/copyright"

cat >"$PACKAGE_ROOT$TERMUX_PREFIX/bin/lun" <<'LAUNCHER'
#!/data/data/com.termux/files/usr/bin/sh
PREFIX="${PREFIX:-/data/data/com.termux/files/usr}"
PYTHONPATH="$PREFIX/lib/lun-lang${PYTHONPATH:+:$PYTHONPATH}"
export PYTHONPATH
exec python3 -m lun "$@"
LAUNCHER

CONTROL_DIR="$PACKAGE_ROOT/DEBIAN"
mkdir -p "$CONTROL_DIR"
cat >"$CONTROL_DIR/control" <<CONTROL
Package: lun-lang
Version: $SOURCE_VERSION
Section: interpreters
Priority: optional
Architecture: all
Depends: python (>= 3.10)
Maintainer: Airi-official
Description: Lun scripting language runtime and command-line tools
 Async scripting language, interpreter, Python transpiler, and CLI.
CONTROL

find "$PACKAGE_ROOT" -type d -exec chmod 755 {} +
find "$PACKAGE_ROOT" -type f -exec chmod 644 {} +
chmod 755 "$PACKAGE_ROOT$TERMUX_PREFIX/bin/lun"
mkdir -p "$OUTPUT_DIR"
PACKAGE_FILE="$OUTPUT_DIR/lun-lang_${SOURCE_VERSION}_all.deb"
dpkg-deb --build --root-owner-group "$PACKAGE_ROOT" "$PACKAGE_FILE"
printf 'Built %s\n' "$PACKAGE_FILE"
printf 'Install locally with: apt install %s\n' "$PACKAGE_FILE"
printf 'For pkg install lun-lang, publish this package in a configured Termux APT repository.\n'
