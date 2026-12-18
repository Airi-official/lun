import json
from pathlib import Path
from types import SimpleNamespace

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
