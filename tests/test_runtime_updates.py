import asyncio
import json

import pytest

from lun.core import Interpreter, JsonStore, LunRuntimeError, LunSyntaxError
from lun.transpiler import to_ast_json, to_pretty_lun, to_python


@pytest.mark.parametrize(
    "source",
    [
        "fn add(a, b) { return a + b }\nadd(1)",
        "fn add(a, b) { return a + b }\nadd(1, 2, 3)",
    ],
)
def test_lun_functions_reject_missing_and_extra_arguments(source):
    async def run():
        await Interpreter().run(source)

    with pytest.raises(LunRuntimeError, match="argument"):
        asyncio.run(run())


def test_lun_function_defaults_and_callback_arity_are_preserved():
    async def run():
        interp = Interpreter()
        await interp.run(
            "fn add_next(value, next = value + 1, empty = null) { return next }\n"
            "let result = [2, 4].map(fn(value) { return value + 1 })\n"
            "let defaulted = add_next(5)\n"
            "let explicit_null = add_next(5, null, null)"
        )
        assert interp.globals.get("result") == [3, 5]
        assert interp.globals.get("defaulted") == 6
        assert interp.globals.get("explicit_null") is None

    asyncio.run(run())


def test_math_floor_div_handles_negative_values_and_large_integers():
    async def run():
        interp = Interpreter()
        await interp.run(
            "use math\n"
            "let positive = math.floor_div(7, 3)\n"
            "let negative = math.floor_div(-7, 3)\n"
            "let precise = math.floor_div(9007199254740993, 3)"
        )
        assert interp.globals.get("positive") == 2
        assert interp.globals.get("negative") == -3
        assert interp.globals.get("precise") == 3002399751580331

    asyncio.run(run())


@pytest.mark.parametrize(
    "mutation",
    [
        lambda store: store.set("new", 1),
        lambda store: store.get_or_set("new", 1),
        lambda store: store.update({"new": 1}),
        lambda store: store.push("items", 1),
        lambda store: store.inc("counter"),
        lambda store: store.delete("remove"),
        lambda store: store.clear(),
    ],
)
def test_store_write_failure_keeps_memory_and_disk_unchanged(tmp_path, monkeypatch, mutation):
    path = tmp_path / "store.json"
    store = JsonStore(path)
    store.update({"items": [0], "counter": 4, "remove": True})
    before_data = store.all()
    before_file = path.read_bytes()

    def fail_save(_data=None):
        raise OSError("simulated write failure")

    monkeypatch.setattr(store, "_save", fail_save)
    with pytest.raises(OSError, match="simulated write failure"):
        mutation(store)

    assert store.all() == before_data
    assert json.loads(path.read_text(encoding="utf-8")) == before_data
    assert path.read_bytes() == before_file


def test_lun_functions_accept_out_of_order_keyword_arguments():
    async def run():
        interp = Interpreter()
        await interp.run(
            "fn build(a, b = 2, c = null) { return [a, b, c] }\n"
            "let result = build(c=7, a=1)\n"
            "let result2 = build(b=5, a=3)"
        )
        assert interp.globals.get("result") == [1, 2, 7]
        assert interp.globals.get("result2") == [3, 5, None]

    asyncio.run(run())


@pytest.mark.parametrize(
    ("source", "error"),
    [
        (
            "fn build(a, b) { return a + b }\nbuild(a=1)",
            "missing|required",
        ),
        (
            "fn build(a, b) { return a + b }\nbuild(a=1, unknown=2)",
            "unknown keyword",
        ),
        (
            "fn build(a, b) { return a + b }\nbuild(a=1, a=2)",
            "Duplicate keyword",
        ),
        (
            "fn build(a, b) { return a + b }\nbuild(a=1, 2)",
            "Positional argument",
        ),
    ],
)
def test_keyword_argument_errors_are_reported(source, error):
    async def run():
        await Interpreter().run(source)

    with pytest.raises((LunRuntimeError, LunSyntaxError), match=error):
        asyncio.run(run())


def test_builtin_methods_accept_keyword_arguments():
    async def run():
        interp = Interpreter()
        await interp.run(
            'let parts = ["a", "b"].join(separator="-")\n'
            'let value = {"a": 1}.get(key="a", default=9)\n'
            'let fallback = {"a": 1}.get(key="missing", default=9)\n'
            'let sliced = "abcdef".slice(start=1, end=4)'
        )
        assert interp.globals.get("parts") == "a-b"
        assert interp.globals.get("value") == 1
        assert interp.globals.get("fallback") == 9
        assert interp.globals.get("sliced") == "bcd"

    asyncio.run(run())


def test_keyword_calls_transpile_and_format_consistently():
    source = "fn build(a, b=2) { return [a, b] }\nlet result = build(b=5, a=3)\n"

    generated = to_python(source)
    compile(generated, "keyword_calls.py", "exec")
    assert "_lun_call(build, b=5, a=3)" in generated

    namespace = {}
    exec(to_python(source, standalone=False), namespace)
    asyncio.run(namespace["main"]())

    ast = json.loads(to_ast_json(source))
    call = ast[1]["expr"]
    assert call["_type"] == "Call"
    assert call["args"][0]["name"] == "b"
    assert call["args"][1]["name"] == "a"

    formatted = to_pretty_lun(source)
    assert "build(b = 5, a = 3)" in formatted


def test_polyglot_runs_json_stdio_without_shell(tmp_path, monkeypatch):
    from lun import core

    script = tmp_path / "worker.mjs"
    script.write_text("process", encoding="utf-8")
    calls = {}

    class FakeProcess:
        returncode = 0

        async def communicate(self, payload):
            calls["input"] = payload
            return b'{"message":"Hello Lun"}', b""

    async def fake_create_subprocess_exec(*argv, **kwargs):
        calls["argv"] = argv
        calls["kwargs"] = kwargs
        return FakeProcess()

    monkeypatch.setattr(core.shutil, "which", lambda executable: f"/tools/{executable}")
    monkeypatch.setattr(core.asyncio, "create_subprocess_exec", fake_create_subprocess_exec)

    async def run():
        interp = Interpreter(base_dir=tmp_path)
        await interp.run(
            'use polyglot\n'
            'let reply = polyglot.run("node", "worker.mjs", { name: "Lun" })'
        )
        return interp.globals.get("reply")

    reply = asyncio.run(run())
    assert json.loads(reply["stdout"]) == {"message": "Hello Lun"}
    assert reply["stderr"] == ""
    assert reply["exit_code"] == 0
    assert calls["argv"] == ("/tools/node", str(script))
    assert json.loads(calls["input"]) == {"name": "Lun"}
    assert calls["kwargs"]["cwd"] == str(tmp_path)
    assert "shell" not in calls["kwargs"]


def test_polyglot_rejects_paths_outside_project(tmp_path):
    async def run():
        interp = Interpreter(base_dir=tmp_path)
        await interp.run('use polyglot\npolyglot.run("node", "../outside.mjs")')

    with pytest.raises(LunRuntimeError, match="inside the project"):
        asyncio.run(run())


def test_crypto_sha256_is_available_to_lun():
    async def run():
        interp = Interpreter()
        await interp.run('use crypto\nlet digest = crypto.sha256("hello")')
        assert interp.globals.get("digest") == (
            "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
        )

    asyncio.run(run())
