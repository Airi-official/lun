import asyncio
import json
import tempfile
from pathlib import Path

from lun.core import Interpreter, _WebRequest, _WebResponse
from lun.transpiler import to_python


def test_term_module_renders_table_and_box(capsys):
    async def run():
        interp = Interpreter()
        await interp.run(
            'use term\n'
            'term.print_table([["name", "count"], ["lun", 2]])\n'
            'term.box("title", "content")'
        )

    asyncio.run(run())
    output = capsys.readouterr().out
    assert "name" in output and "count" in output and "lun" in output
    assert "title" in output and "content" in output


def test_web_routes_middleware_and_json_response():
    async def run():
        interp = Interpreter()
        await interp.run(
            'use web\n'
            'web.use(fn(req, res, next) { res.headers["X-Test"] = "yes"; next() })\n'
            'on web.get("/users/:id") (req, res) {\n'
            '    res.json({ id: req.params.id, term: req.query.q })\n'
            '}\n'
            'on web.post("/users") (req, res) {\n'
            '    let data = req.json()\n'
            '    res.status(201).json(data)\n'
            '}'
        )
        web = interp.globals.get("web")
        req = _WebRequest("GET", "/users/a b", {"q": "value"}, {}, b"")
        res = _WebResponse()
        await web._dispatch(req, res)
        assert res.status_code == 200
        assert json.loads(res.body) == {"id": "a b", "term": "value"}
        assert res.headers["X-Test"] == "yes"

        payload = json.dumps({"name": "Luna"}).encode()
        post_req = _WebRequest("POST", "/users", {}, {}, payload)
        post_res = _WebResponse()
        await web._dispatch(post_req, post_res)
        assert post_res.status_code == 201
        assert json.loads(post_res.body) == {"name": "Luna"}

    asyncio.run(run())


def test_async_server_serves_http_requests():
    async def run():
        interp = Interpreter()
        await interp.run(
            'use web\n'
            'on web.get("/users/:id") (req, res) {\n'
            '    res.json({ id: req.params.id })\n'
            '}\n'
            'on web.post("/users") (req, res) {\n'
            '    res.json(req.json())\n'
            '}'
        )
        web = interp.globals.get("web")
        server = await asyncio.start_server(web._handle_client, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        async with server:
            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(b"GET /users/luna HTTP/1.1\r\nHost: localhost\r\n\r\n")
            await writer.drain()
            payload = await reader.read()
            writer.close()
            await writer.wait_closed()
            assert b"HTTP/1.1 200 OK" in payload
            assert json.loads(payload.split(b"\r\n\r\n", 1)[1]) == {"id": "luna"}

            reader, writer = await asyncio.open_connection("127.0.0.1", port)
            writer.write(
                b"POST /users HTTP/1.1\r\nHost: localhost\r\n"
                b"Content-Type: application/json\r\nContent-Length: 1\r\n\r\n{"
            )
            await writer.drain()
            payload = await reader.read()
            writer.close()
            await writer.wait_closed()
            assert b"HTTP/1.1 400 Bad Request" in payload

    asyncio.run(run())


def test_static_files_are_served_without_path_traversal():
    async def run():
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "public").mkdir()
            (root / "public" / "hello.txt").write_text("hello", encoding="utf-8")
            (root / "secret.txt").write_text("secret", encoding="utf-8")
            interp = Interpreter(base_dir=root)
            await interp.run('use web\nweb.static("/assets", "./public")')
            web = interp.globals.get("web")

            response = _WebResponse()
            await web._dispatch(_WebRequest("GET", "/assets/hello.txt", {}, {}, b""), response)
            assert response.body == b"hello"

            response = _WebResponse()
            await web._dispatch(_WebRequest("GET", "/assets/../secret.txt", {}, {}, b""), response)
            assert response.status_code == 404

    asyncio.run(run())


def test_web_example_transpiles_to_python():
    from pathlib import Path

    source = Path(__file__).parents[1].joinpath("examples/web_api.lun").read_text()
    generated = to_python(source)
    compile(generated, "web_api.py", "exec")
    assert "_lun_use_module('web')" in generated


def test_transpiled_web_route_registers_and_dispatches():
    source = (
        'use web\n'
        'on web.get("/users/:id") (req, res) {\n'
        '    res.json({ id: req.params.id })\n'
        '}'
    )
    namespace = {}
    exec(to_python(source, standalone=False), namespace)
    interp = namespace["_interp"]
    web = interp.modules["web"](interp)
    interp.modules["web"] = lambda _runtime: web
    asyncio.run(namespace["main"]())

    async def dispatch():
        response = _WebResponse()
        await web._dispatch(_WebRequest("GET", "/users/luna", {}, {}, b""), response)
        assert json.loads(response.body) == {"id": "luna"}

    asyncio.run(dispatch())
