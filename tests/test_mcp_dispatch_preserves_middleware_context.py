"""A tool call started from inside the route still sees the middleware's context.

Found by NotesMCP (2026-12-07): `_stream_response`'s dispatch task used to start
only once the SSE body began streaming, by which point every `call_next`
middleware had already returned and reset whatever `ContextVar` it bound. A
caller a middleware had verified ran its tool as if no one had - fixed as a
side effect of `3aa85ec1`, which starts the task from `_begin_dispatch`, called
synchronously from the route while the middleware's context is still bound.
Pinned here on both transports so a later refactor that defers the start again
does not silently reopen it.
"""

from __future__ import annotations

import contextvars

from tests._mcp import initialize
from veloce import Depends, LiveServer, Veloce
from veloce.testclient import AsyncTestClient

INITIALIZE = initialize()
BOTH = "application/json, text/event-stream"

caller_var: contextvars.ContextVar[str | None] = contextvars.ContextVar("caller", default=None)


def _app() -> Veloce:
    app = Veloce(title="ctx", version="1.0.0", openapi_url=None)

    async def bind_caller(request, call_next):
        token = caller_var.set("the-real-caller")
        try:
            return await call_next(request)
        finally:
            caller_var.reset(token)

    app.add_http_middleware(bind_caller)

    seen: dict[str, list[str | None]] = {"guard": [], "handler": []}
    app.state.seen = seen

    async def guard() -> None:
        seen["guard"].append(caller_var.get())

    @app.get(
        "/guarded",
        dependencies=[Depends(guard)],
        expose_as_mcp_tool=True,
        mcp_description="Records the caller seen by its guard and its body",
    )
    async def guarded(x: int = 1) -> dict:
        seen["handler"].append(caller_var.get())
        return {"x": x}

    app.mount_mcp(transport="http", path="/mcp")
    return app


async def _handshake(client: AsyncTestClient) -> dict[str, str]:
    init = await client.post("/mcp", json=INITIALIZE, headers={"Accept": BOTH})
    headers = {"Accept": BOTH}
    session = init.headers.get("mcp-session-id")
    if session:
        headers["mcp-session-id"] = session
    await client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=headers,
    )
    return headers


def _call(tool: str, call_id: int, **extra_params) -> dict:
    return {
        "jsonrpc": "2.0",
        "id": call_id,
        "method": "tools/call",
        "params": {"name": tool, "arguments": {"x": 1}, **extra_params},
    }


async def test_asgi_transport_preserves_the_caller_plain_and_streamed():
    app = _app()
    async with AsyncTestClient(app) as client:
        headers = await _handshake(client)

        await client.post("/mcp", json=_call("guarded", 2), headers=headers)
        # `_meta.progressToken` forces the SSE path regardless of may_stream.
        await client.post(
            "/mcp",
            json=_call("guarded", 3, _meta={"progressToken": "tok-1"}),
            headers=headers,
        )
    seen = app.state.seen
    assert seen["guard"] == ["the-real-caller"] * 2
    assert seen["handler"] == ["the-real-caller"] * 2


async def test_native_transport_preserves_the_caller_plain_and_streamed():
    app = _app()
    async with LiveServer(app) as server:
        init = await server.post("/mcp", json=INITIALIZE, headers={"Accept": BOTH})
        headers = {"Accept": BOTH}
        session = init.headers.get("mcp-session-id")
        if session:
            headers["mcp-session-id"] = session
        await server.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers=headers,
        )

        await server.post("/mcp", json=_call("guarded", 2), headers=headers)
        await server.post(
            "/mcp",
            json=_call("guarded", 3, _meta={"progressToken": "tok-1"}),
            headers=headers,
        )
    seen = app.state.seen
    assert seen["guard"] == ["the-real-caller"] * 2
    assert seen["handler"] == ["the-real-caller"] * 2
