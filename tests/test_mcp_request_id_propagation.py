"""The carrier request's id survives the replay of a route as an MCP tool.

`Request.request_id` correlates a log line to the request that produced it, but
a route-backed tool call runs against a synthetic `Request` built fresh for
that call - so before this, a handler reached through `tools/call` saw a
different id than the `POST /mcp` request that carried it, breaking that
correlation across the one door where it matters most: an agent's call is
exactly the kind of request a human operator later needs to trace through logs
that span both the transport request and the replayed handler.

The fix mirrors `test_mcp_caller_identity.py`'s `client_host` propagation: the
carrier's *resolved* `request_id` crosses onto the synthetic request, so a
`RequestIDMiddleware`-assigned (or lazily generated) id is the same on both
sides. Without a carrier at all - a stdio server, or a native tool with no
route - there is nothing to inherit, so each request still gets its own id.
"""

from __future__ import annotations

from veloce import Middleware, Request, Veloce
from veloce.contrib.mcp.plan_bridge import _build_request
from veloce.middleware import RequestIDMiddleware
from veloce.testclient import TestClient


def _call(client: TestClient, tool: str, ident: int = 1, **headers: str):
    body = {
        "jsonrpc": "2.0",
        "id": ident,
        "method": "tools/call",
        "params": {"name": tool, "arguments": {}},
    }
    return client.post("/mcp", json=body, headers={"Accept": "application/json", **headers})


def test_the_replayed_tool_call_reports_the_carriers_request_id():
    seen: list[tuple[str, str]] = []

    class Probe(Middleware):
        async def process_request(self, request):
            seen.append((request.path, request.request_id))
            return None

    app = Veloce(title="T", version="1", openapi_url=None)
    app.add_middleware(RequestIDMiddleware())
    app.add_middleware(Probe())

    @app.get("/who", expose_as_mcp_tool=True, mcp_description="who")
    async def who() -> dict:
        return {}

    app.mount_mcp(transport="http", path="/mcp")
    client = TestClient(app)
    _call(client, "who")
    observed = dict(seen)
    assert observed["/mcp"] is not None
    assert observed["/who"] == observed["/mcp"]


def test_the_response_header_matches_the_id_the_tool_call_saw():
    app = Veloce(title="T", version="1", openapi_url=None)
    app.add_middleware(RequestIDMiddleware())
    seen: dict[str, str] = {}

    @app.get("/who", expose_as_mcp_tool=True, mcp_description="who")
    async def who(request: Request) -> dict:
        seen["id"] = request.request_id
        return {}

    app.mount_mcp(transport="http", path="/mcp")
    client = TestClient(app)
    response = _call(client, "who")
    assert seen["id"] == response.headers["X-Request-ID"]


def test_a_custom_inbound_request_id_header_also_propagates():
    app = Veloce(title="T", version="1", openapi_url=None)
    app.add_middleware(RequestIDMiddleware())
    seen: dict[str, str] = {}

    @app.get("/who", expose_as_mcp_tool=True, mcp_description="who")
    async def who(request: Request) -> dict:
        seen["id"] = request.request_id
        return {}

    app.mount_mcp(transport="http", path="/mcp")
    client = TestClient(app)
    _call(client, "who", **{"x-request-id": "custom-id-123"})
    assert seen["id"] == "custom-id-123"


def test_a_native_tool_call_also_carries_the_id():
    """A tool with no route builds the same request and must not be exempt."""
    app = Veloce(title="T", version="1", openapi_url=None)
    app.add_middleware(RequestIDMiddleware())

    @app.mcp_tool(description="native")
    async def native(request: Request) -> str:
        return request.request_id

    app.mount_mcp(transport="http", path="/mcp")
    client = TestClient(app)
    response = _call(client, "native")
    text = response.json()["result"]["content"][0]["text"]
    assert text == response.headers["X-Request-ID"]


def test_without_a_carrier_each_call_still_gets_its_own_id():
    """Off-transport (stdio-shaped: no `_current_request_var` bound), nothing to inherit."""
    first = _build_request("tool")
    second = _build_request("tool")
    assert first.request_id != second.request_id
