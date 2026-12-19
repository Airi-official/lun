import json
from pathlib import Path
from types import SimpleNamespace

import pytest

import lun.cli as cli
from lun.cli import main
from lun.transpiler import to_pretty_lun


def test_fmt_diff_shows_changes_without_modifying_source(tmp_path, capsys):
    source_path = tmp_path / "example.lun"
    source = "let value=1\nprint(value)\n"
    source_path.write_text(source, encoding="utf-8")

    result = main(["fmt", str(source_path), "--diff"])

    output = capsys.readouterr().out
    assert result == 1
    assert output.startswith(f"--- {source_path}\n")
    assert "+++ " + str(source_path) + " (formatted)" in output
    assert source_path.read_text(encoding="utf-8") == source


def test_fmt_diff_is_empty_for_formatted_source(tmp_path, capsys):
    source_path = tmp_path / "example.lun"
    source_path.write_text(to_pretty_lun("let value=1\nprint(value)\n"), encoding="utf-8")

    result = main(["fmt", str(source_path), "--diff"])

    assert result == 0
    assert capsys.readouterr().out == ""


def test_fmt_diff_rejects_write_options(tmp_path, capsys):
    source_path = tmp_path / "example.lun"
    source_path.write_text("let value=1\n", encoding="utf-8")

    result = main(["fmt", str(source_path), "--diff", "--write"])

    assert result == 2
    assert "--diff cannot be combined" in capsys.readouterr().err
    assert source_path.read_text(encoding="utf-8") == "let value=1\n"


def test_fmt_write_protects_comments_unless_forced(tmp_path, capsys):
    source_path = tmp_path / "example.lun"
    source = "// Keep this note\nlet value=1\n"
    source_path.write_text(source, encoding="utf-8")

    assert main(["fmt", str(source_path), "--write"]) == 1
    assert "Re-run with --force" in capsys.readouterr().err
    assert source_path.read_text(encoding="utf-8") == source

    assert main(["fmt", str(source_path), "--write", "--force"]) == 0
    output = capsys.readouterr()
    assert "Stripped comments" in output.err
    assert "// Keep this note" not in source_path.read_text(encoding="utf-8")


def test_check_watch_reports_changes_without_running_script(tmp_path, monkeypatch, capsys):
    source_path = tmp_path / "example.lun"
    source_path.write_text('print("before")\n', encoding="utf-8")
    sleeps = 0

    async def fake_sleep(_interval):
        nonlocal sleeps
        sleeps += 1
        if sleeps == 1:
            source_path.write_text("return 1\n", encoding="utf-8")
        else:
            raise KeyboardInterrupt

    monkeypatch.setattr(cli.asyncio, "sleep", fake_sleep)
    snapshots = iter(
        (
            {source_path.resolve(): 1},
            {source_path.resolve(): 2},
            {source_path.resolve(): 2},
        )
    )
    monkeypatch.setattr(cli, "_snapshot_mtimes", lambda _paths: next(snapshots))

    assert main(["check", str(source_path), "--watch", "--interval", "0.1"]) == 0

    output = capsys.readouterr()
    assert "Watching 1 file(s)" in output.out
    assert "Change detected: example.lun" in output.out
    assert "invalid_return" in output.err
    assert "before" not in output.out


@pytest.mark.parametrize(
    ("options", "expected_status", "expected_error"),
    [
        (["--watch", "--json"], 2, "--watch cannot be combined with --json"),
        (["--watch", "--interval", "0"], 1, "--interval must be finite"),
        (["--watch", "--interval", "nan"], 1, "--interval must be finite"),
    ],
)
def test_check_watch_rejects_incompatible_options(
    tmp_path, capsys, options, expected_status, expected_error
):
    source_path = tmp_path / "example.lun"
    source_path.write_text('print("ok")\n', encoding="utf-8")

    assert main(["check", str(source_path), *options]) == expected_status
    assert expected_error in capsys.readouterr().err


def test_run_watch_rejects_nonfinite_interval(tmp_path, capsys):
    source_path = tmp_path / "example.lun"
    source_path.write_text('print("ok")\n', encoding="utf-8")

    assert main(["run", str(source_path), "--watch", "--interval", "nan"]) == 1
    assert "--interval must be finite" in capsys.readouterr().err


def test_upgrade_updates_runtime_and_locked_plugins(monkeypatch, capsys):
    commands = []
    roots = []

    def fake_run(command, check):
        commands.append((command, check))
        return SimpleNamespace(returncode=0)

    async def fake_upgrade_plugins(project_dir):
        roots.append(project_dir)
        return ["example_plugin"]

    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(cli, "upgrade_project_plugins", fake_upgrade_plugins)

    assert main(["upgrade"]) == 0
    assert commands and commands[0][0][-2:] == ["--upgrade", "lun"]
    assert roots == [Path.cwd()]
    assert "Updated locked plugins: example_plugin" in capsys.readouterr().out


def test_plugins_lists_project_lock_entries(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "lun.lock").write_text(
        json.dumps({
            "lockfile_version": 1,
            "plugins": {
                "example_plugin": {
                    "distribution": "example-plugin",
                    "version": "1.2.3",
                    "site_packages": ".lun/packages/example_plugin-abc",
                    "packages": [{
                        "name": "example-plugin",
                        "version": "1.2.3",
                        "sha256": "a" * 64,
                    }],
                }
            },
        }),
        encoding="utf-8",
    )

    assert main(["plugins", "--json"]) == 0
    entries = json.loads(capsys.readouterr().out)
    assert {
        "name": "example_plugin",
        "kind": "project_lock",
        "source": "example-plugin",
        "version": "1.2.3",
        "installed": False,
    } in entries


def test_create_web_scaffold(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    assert main(["create", "web", "my-web"]) == 0

    assert (tmp_path / "my-web" / "server.lun").is_file()
    assert (tmp_path / "my-web" / "public" / "index.html").is_file()
    assert (tmp_path / "my-web" / "public" / "assets" / "styles.css").is_file()
    assert "Created web scaffold" in capsys.readouterr().out


def test_create_app_scaffold_includes_pwa_files(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert main(["create", "app", "my-app"]) == 0

    assert (tmp_path / "my-app" / "public" / "assets" / "manifest.json").is_file()
    assert (tmp_path / "my-app" / "public" / "assets" / "sw.js").is_file()


def test_create_gateway_scaffold(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert main(["create", "gateway", "my-gateway"]) == 0

    gateway = tmp_path / "my-gateway" / "gateway.lun"
    assert gateway.is_file()
    assert "service: \"lun-gateway\"" in gateway.read_text(encoding="utf-8")


@pytest.mark.parametrize(
    ("kind", "main_file"),
    [
        ("node", "main.lun"),
        ("go", "main.lun"),
        ("csharp", "main.lun"),
        ("cpp", "main.lun"),
        ("automation", "automation.lun"),
        ("blockchain", "chain.lun"),
    ],
)
def test_create_language_and_script_scaffolds(tmp_path, monkeypatch, kind, main_file):
    monkeypatch.chdir(tmp_path)

    assert main(["create", kind, kind + "-project"]) == 0

    assert (tmp_path / (kind + "-project") / main_file).is_file()


def test_script_template_includes_hello_world(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    assert main(["init", "hello.lun", "--template", "script"]) == 0

    source = (tmp_path / "hello.lun").read_text(encoding="utf-8")
    assert 'print("Hello, World!")' in source


def test_doctor_card_view_preserves_plain_output_by_default(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_pkg_status", lambda _distribution, _module: "missing")
    monkeypatch.setattr(cli, "_safe_list_plugins", lambda: ([], None))

    assert main(["doctor", "--card"]) == 0

    output = capsys.readouterr().out
    assert "Runtime" in output
    assert "Core files" in output
    assert "Environment" in output
    assert "\x1b[" not in output


def test_color_always_enables_ansi_for_card_view(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_pkg_status", lambda _distribution, _module: "missing")
    monkeypatch.setattr(cli, "_safe_list_plugins", lambda: ([], None))

    assert main(["doctor", "--card", "--color", "always"]) == 0

    assert "\x1b[" in capsys.readouterr().out


def test_color_never_overrides_force_color(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("FORCE_COLOR", "1")
    monkeypatch.setattr(cli, "_pkg_status", lambda _distribution, _module: "missing")
    monkeypatch.setattr(cli, "_safe_list_plugins", lambda: ([], None))

    assert main(["doctor", "--card", "--color", "never"]) == 0

    assert "\x1b[" not in capsys.readouterr().out


def test_json_output_stays_plain_with_forced_color(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_pkg_status", lambda _distribution, _module: "missing")
    monkeypatch.setattr(cli, "_safe_list_plugins", lambda: ([], None))

    assert main(["--color", "always", "doctor", "--json"]) == 0

    output = capsys.readouterr().out
    assert "\x1b[" not in output
    assert json.loads(output)["version"] == cli.LUN_VERSION


def test_doctor_json_reports_polyglot_toolchains(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_pkg_status", lambda _distribution, _module: "missing")
    monkeypatch.setattr(cli, "_safe_list_plugins", lambda: ([], None))
    monkeypatch.setattr(
        cli,
        "_toolchain_status",
        lambda runtime: (
            {"status": "installed", "executable": f"/tools/{runtime}", "version": "test"}
            if runtime == "node"
            else {"status": "missing", "executable": "", "version": ""}
        ),
    )

    assert main(["doctor", "--json"]) == 0

    payload = json.loads(capsys.readouterr().out)
    assert payload["toolchains"]["node"]["status"] == "installed"
    assert payload["toolchains"]["go"]["status"] == "missing"


def test_check_reports_missing_project_polyglot_toolchain(tmp_path, monkeypatch, capsys):
    source_path = tmp_path / "main.lun"
    source_path.write_text(
        'use polyglot\n'
        'let reply = polyglot.run("node", "worker.mjs")\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        cli,
        "_toolchain_status",
        lambda _runtime: {"status": "missing", "executable": "", "version": ""},
    )

    assert main(["check", str(source_path), "--strict", "--json"]) == 1

    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is False
    assert payload["toolchain_diagnostics"][0]["runtime"] == "node"


def test_plugins_card_view_lists_plugin_fields(monkeypatch, capsys):
    monkeypatch.setattr(
        cli,
        "_safe_list_plugins",
        lambda: ([{
            "name": "example",
            "version": "1.2.3",
            "kind": "entry_point",
            "source": "example-package",
            "installed": True,
        }], None),
    )

    assert main(["plugins", "--card"]) == 0

    output = capsys.readouterr().out
    assert "example v1.2.3" in output
    assert "entry_point" in output
    assert "example-package" in output


def test_create_bot_scaffolds(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    for kind in ("telegram", "slack", "line", "discord", "lavalink"):
        assert main(["create", kind, kind + "-project"]) == 0
        assert (tmp_path / (kind + "-project") / ".env.example").is_file()
