"""The app's validation handler shapes a route-backed tool's argument errors.

The lookup is the one an HTTP validation failure uses, so one registered handler
answers both doors. With none registered the agent reads Veloce's own text.
"""

from __future__ import annotations

import asyncio
from typing import Any

import orjson
import pytest
from pydantic import BaseModel

from veloce import (
    Blueprint,
    Depends,
    HTTPException,
    JSONResponse,
    RequestValidationError,
    TestClient,
    Veloce,
)
from veloce.contrib.mcp.server import MCPServer
from veloce.contrib.mcp.session import MCPSession


class Note(BaseModel):
    title: str


def _shape(request, exc):
    fields = [err["loc"][-1] for err in exc.errors]
    return JSONResponse({"code": "invalid", "fields": fields}, status_code=422)


def _app(handler: Any = _shape, key: Any = RequestValidationError) -> Veloce:
    app = Veloce(openapi_url=None)
    if handler is not None:
        app.add_exception_handler(key, handler)

    @app.post("/n/{nid}", expose_as_mcp_tool=True, mcp_description="Read a note")
    async def note(nid: int):
        return {"nid": nid}

    @app.post("/c/{cid:int}", expose_as_mcp_tool=True, mcp_description="Read by typed path")
    async def typed(cid):
        return {"cid": cid}

    @app.post("/m", expose_as_mcp_tool=True, mcp_description="Create a note")
    async def create(note: Note):
        return note

    @app.mcp_tool(description="No route")
    async def native(nid: int) -> dict:
        return {"nid": nid}

    return app


def _rpc(app: Veloce, method: str, params: dict[str, Any]) -> dict[str, Any]:
    message = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params}
    return asyncio.run(MCPServer(app).handle_message(message, MCPSession()))


def _call(app: Veloce, name: str, arguments: dict[str, Any]) -> tuple[bool, str]:
    result = _rpc(app, "tools/call", {"name": name, "arguments": arguments})["result"]
    return result.get("isError", False), result["content"][0]["text"]


@pytest.mark.parametrize(
    ("tool", "arguments", "field"),
    [
        ("note", {"nid": "abc"}, "nid"),
        ("note", {}, "nid"),
        ("typed", {"cid": "abc"}, "cid"),
        ("create", {"note": {}}, "title"),
    ],
)
def test_the_registered_handler_shapes_the_error(tool, arguments, field):
    is_error, text = _call(_app(), tool, arguments)
    assert is_error
    assert orjson.loads(text) == {"code": "invalid", "fields": [field]}


def test_both_doors_answer_with_the_same_body():
    app = _app()
    _is_error, text = _call(app, "note", {"nid": "abc"})
    assert orjson.loads(text) == TestClient(app).post("/n/abc").json()


def test_an_undeclared_argument_reaches_the_handler():
    app = _app()
    app.config["MCP_CLOSED_INPUT_SCHEMAS"] = True
    is_error, text = _call(app, "note", {"nid": 1, "typo": 2})
    assert is_error
    assert orjson.loads(text) == {"code": "invalid", "fields": ["typo"]}


@pytest.mark.parametrize("key", [422, HTTPException])
def test_the_lookup_is_the_one_http_uses(key):
    is_error, text = _call(_app(key=key), "note", {"nid": "abc"})
    assert is_error
    assert orjson.loads(text)["code"] == "invalid"


def test_a_blueprint_handler_is_preferred():
    app = Veloce(openapi_url=None)
    app.add_exception_handler(RequestValidationError, _shape)
    bp = Blueprint("bp", url_prefix="/bp")

    @bp.errorhandler(RequestValidationError)
    async def scoped(request, exc):
        return JSONResponse({"code": "scoped"}, status_code=422)

    @bp.post("/n/{nid}", expose_as_mcp_tool=True, mcp_description="Read a note")
    async def note(nid: int):
        return {"nid": nid}

    app.register_blueprint(bp)
    _is_error, text = _call(app, "bp_note", {"nid": "abc"})
    assert orjson.loads(text) == {"code": "scoped"}


def test_a_handler_answering_200_is_still_an_error():
    def lenient(request, exc):
        return {"code": "invalid"}

    is_error, text = _call(_app(lenient), "note", {"nid": "abc"})
    assert is_error
    assert orjson.loads(text) == {"code": "invalid"}


def test_without_a_handler_the_text_is_unchanged():
    is_error, text = _call(_app(None), "note", {"nid": "abc"})
    assert is_error
    assert text == "Invalid arguments - nid: Invalid value for nid: expected int"
    assert _call(_app(None), "note", {}) == (True, "missing required argument: 'nid'")


def test_a_native_tool_keeps_the_text():
    """It has no route, so no HTTP handler ever answers for it."""
    is_error, text = _call(_app(), "native", {"nid": "abc"})
    assert is_error
    assert text.startswith("Invalid arguments - nid")


def test_a_dependency_value_error_is_not_reported_as_an_argument_error():
    seen = []

    def handler(request, exc):
        seen.append(exc)
        return JSONResponse({}, status_code=422)

    def guard():
        raise ValueError("config broken")

    app = Veloce(openapi_url=None)
    app.add_exception_handler(RequestValidationError, handler)

    @app.get("/g", expose_as_mcp_tool=True, mcp_description="Guarded")
    async def guarded(g=Depends(guard)):
        return {}

    is_error, _text = _call(app, "guarded", {})
    assert is_error
    assert seen == []


def test_a_resource_read_keeps_its_protocol_error():
    app = Veloce(openapi_url=None)
    app.add_exception_handler(RequestValidationError, _shape)

    @app.get(
        "/r/{rid}",
        expose_as_mcp_resource=True,
        mcp_resource_uri="record://{rid}",
        mcp_description="A record",
    )
    async def record(rid: int):
        return {"rid": rid}

    reply = _rpc(app, "resources/read", {"uri": "record://abc"})
    assert reply["error"]["code"] == -32602
