import asyncio
import json

import pytest

from lun.core import Interpreter, JsonStore, LunRuntimeError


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
