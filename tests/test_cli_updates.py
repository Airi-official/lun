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
