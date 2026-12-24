"""A strict scalar parameter takes a JSON value of its own type, on both doors.

Strictness is about JSON, which has types to be strict about. A query string,
header, cookie or form field only ever carries text, so a strict parameter read
from one is still parsed - refusing text there would make it unsatisfiable.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

import orjson
import pytest
from pydantic import Field, StrictBool, StrictFloat, StrictInt, StrictStr

from veloce import Body, Depends, Form, Header, Query, TestClient, Veloce
from veloce.contrib.mcp.server import MCPServer
from veloce.contrib.mcp.session import MCPSession

REFUSED = "refused"

SPELLINGS = {
    "alias": Annotated[StrictBool, Body(embed=True)],
    "field": Annotated[bool, Field(strict=True), Body(embed=True)],
    "optional alias": Annotated[StrictBool | None, Body(embed=True)],
    "optional field": Annotated[bool | None, Field(strict=True), Body(embed=True)],
}

STRICT_CASES = [
    (StrictBool, True, ["yes", "true", 1, 0]),
    (StrictInt, 5, ["5", 5.0, True]),
    (StrictFloat, 5.5, ["5.5", True]),
    (StrictStr, "a", [5, True]),
]


def _app(annotation: Any) -> Veloce:
    app = Veloce(openapi_url=None)

    async def handler(v):
        return {"v": v}

    handler.__annotations__ = {"v": annotation}
    app.post("/x", expose_as_mcp_tool=True, mcp_description="Echo")(handler)
    return app


def _rest(app: Veloce, value: Any) -> Any:
    response = TestClient(app).post("/x", json={"v": value})
    if response.status_code == 422:
        return REFUSED
    assert response.status_code == 200, response.text
    return response.json()["v"]


def _mcp(app: Veloce, value: Any, tool: str = "handler") -> Any:
    message = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": tool, "arguments": {"v": value}},
    }
    reply = asyncio.run(MCPServer(app).handle_message(message, MCPSession()))
    result = reply["result"]
    if result.get("isError"):
        return REFUSED
    return orjson.loads(result["content"][0]["text"])["v"]


# ── JSON values ──────────────────────────────────────────


@pytest.mark.parametrize(
    ("strict", "value"), [(tp, bad) for tp, _good, refused in STRICT_CASES for bad in refused]
)
def test_both_doors_refuse_a_json_value_of_another_type(strict, value):
    app = _app(Annotated[strict, Body(embed=True)])
    assert _rest(app, value) == REFUSED
    assert _mcp(app, value) == REFUSED


@pytest.mark.parametrize(("strict", "value"), [(tp, good) for tp, good, _bad in STRICT_CASES])
def test_both_doors_accept_a_json_value_of_the_declared_type(strict, value):
    app = _app(Annotated[strict, Body(embed=True)])
    assert _rest(app, value) == value
    assert _mcp(app, value) == value


def test_a_strict_float_accepts_an_integer():
    """JSON has one number type, and Pydantic's strict float takes an `int` too."""
    app = _app(Annotated[StrictFloat, Body(embed=True)])
    assert _rest(app, 5) == 5.0
    assert _mcp(app, 5) == 5.0


@pytest.mark.parametrize("spelling", SPELLINGS)
def test_every_spelling_of_strict_is_honoured(spelling):
    app = _app(SPELLINGS[spelling])
    assert _rest(app, "yes") == REFUSED
    assert _mcp(app, "yes") == REFUSED
    assert _rest(app, True) is True
    assert _mcp(app, True) is True


def test_a_marker_in_the_default_position_is_honoured():
    app = Veloce(openapi_url=None)

    @app.post("/x")
    async def handler(v: StrictBool = Body(embed=True)):
        return {"v": v}

    assert _rest(app, "yes") == REFUSED
    assert _rest(app, True) is True


@pytest.mark.parametrize("spelling", ["optional alias", "optional field"])
def test_an_optional_strict_parameter_accepts_null(spelling):
    app = _app(SPELLINGS[spelling])
    assert _rest(app, None) is None
    assert _mcp(app, None) is None


def test_a_plain_scalar_stays_lenient():
    app = _app(Annotated[bool, Body(embed=True)])
    assert _rest(app, "yes") is True
    assert _mcp(app, "yes") is True


def test_a_bound_beside_strict_is_still_enforced():
    app = _app(Annotated[StrictInt, Body(embed=True, ge=3)])
    assert _rest(app, 1) == REFUSED
    assert _mcp(app, 1) == REFUSED
    assert _rest(app, 4) == 4


def test_a_bound_in_the_same_nested_field_is_still_enforced():
    nested = Annotated[int, Field(strict=True, ge=3)] | None
    app = _app(Annotated[nested, Body(embed=True)])
    for refused in (1, "4"):
        assert _rest(app, refused) == REFUSED
        assert _mcp(app, refused) == REFUSED
    assert _rest(app, 4) == 4
    assert _mcp(app, 4) == 4

    client = TestClient(_app(Annotated[nested, Query()]))
    assert client.post("/x?v=4").json() == {"v": 4}
    assert client.post("/x?v=1").status_code == 422


# ── Tools with no body marker ────────────────────────────


def test_a_native_tool_argument_is_strict():
    app = Veloce(openapi_url=None)

    @app.mcp_tool(description="Echo")
    async def echo(v: StrictBool) -> dict:
        return {"v": v}

    assert _mcp(app, "yes", "echo") == REFUSED
    assert _mcp(app, True, "echo") is True


def test_an_argument_behind_depends_is_strict():
    app = Veloce(openapi_url=None)

    def flag(v: Annotated[StrictBool, Query()]) -> bool:
        return v

    @app.mcp_tool(description="Echo")
    async def echo(v: bool = Depends(flag)) -> dict:
        return {"v": v}

    assert _mcp(app, "yes", "echo") == REFUSED
    assert _mcp(app, True, "echo") is True


# ── Text sources ─────────────────────────────────────────


@pytest.mark.parametrize(
    "annotation",
    [
        StrictBool,
        StrictBool | None,
        Annotated[StrictBool, Query()],
        Annotated[StrictBool | None, Query()],
    ],
)
def test_a_strict_query_parameter_parses_its_text(annotation):
    client = TestClient(_app(annotation))
    assert client.post("/x?v=true").json() == {"v": True}
    assert client.post("/x?v=maybe").status_code == 422


def test_strict_list_members_in_a_query_parse_their_text():
    client = TestClient(_app(Annotated[list[StrictInt], Query()]))
    assert client.post("/x?v=1&v=2").json() == {"v": [1, 2]}
    assert client.post("/x?v=1&v=b").status_code == 422


def test_strict_header_and_form_fields_parse_their_text():
    header = TestClient(_app(Annotated[StrictInt | None, Header()]))
    assert header.post("/x", headers={"v": "7"}).json() == {"v": 7}
    form = TestClient(_app(Annotated[StrictInt | None, Form()]))
    assert form.post("/x", data={"v": "7"}).json() == {"v": 7}
