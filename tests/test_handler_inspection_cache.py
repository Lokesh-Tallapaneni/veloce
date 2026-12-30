"""A handler's type hints are resolved once across registration and introspection.

`inspect.signature` plus `get_type_hints` is the whole cost of `build_plan`,
and `get_type_hints` is also what `resolve_response_contract`,
`resolve_return_model` and OpenAPI introspection read. Because every caller
resolves the same unwrapped hint target, one memoised resolution serves route
registration, `include_router` re-planning, MCP schema derivation, `audit` and
`app.openapi()` without evaluating side-effecting metadata expressions such as
`Annotated[T, Depends(build_client())]` more than once.

The salvage branch is the exception and the reason this file is careful: when
`get_type_hints` fails, the per-parameter rescue reads `path_params` to decide
whether a dropped annotation is load-bearing, and refuses the registration when
it is. Cached, the same handler would be refused under one route template and
quietly accepted under another.
"""

from __future__ import annotations

import functools
import inspect
import typing
import weakref
from typing import Annotated

import pytest
from pydantic import BaseModel

from veloce import Depends, Veloce, _handler_plan
from veloce._handler_plan import build_plan
from veloce._model_backend import resolve_response_contract, resolve_return_model
from veloce.audit import run as run_audit
from veloce.contrib.mcp.registry import build_registry
from veloce.testclient import TestClient


class _Item(BaseModel):
    id: int
    secret: str = "hidden"


class _PublicItem(BaseModel):
    id: int


_CLIENT_BUILDS: list[int] = []


def _build_client():
    """Construct a dependency callable while recording how often it was built."""
    token = len(_CLIENT_BUILDS) + 1
    _CLIENT_BUILDS.append(token)

    def _provide_client() -> int:
        return token

    return _provide_client


# ── the cache hits ──────────────────────────────────────────────────


def test_planning_a_handler_twice_inspects_it_once(monkeypatch):
    calls = []
    real = _handler_plan.get_type_hints

    def counted(*args, **kwargs):
        calls.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(_handler_plan, "get_type_hints", counted)

    async def handler(item_id: int, q: str = "all"):
        return item_id

    build_plan(handler)
    build_plan(handler, path_params=frozenset({"item_id"}))
    assert len(calls) == 1


def test_registering_a_route_constructs_an_annotated_dependency_once():
    """`Depends(build_client())` in a PEP 563 annotation runs once per registration."""
    _CLIENT_BUILDS.clear()
    app = Veloce(title="T", version="1")

    @app.get("/items", expose_as_mcp_tool=True, mcp_description="Read item")
    async def get_item(
        client_id: Annotated[int, Depends(_build_client())],
    ) -> _PublicItem:
        return _Item(id=client_id)  # type: ignore[return-value]

    assert _CLIENT_BUILDS == [1]

    # OpenAPI generation, security audit and MCP registry building reuse the
    # resolved hints rather than re-evaluating the annotation string.
    schema = app.openapi()
    assert "/items" in schema["paths"]
    run_audit(app)
    registry = build_registry(app)
    assert "get_item" in registry.tools
    assert _CLIENT_BUILDS == [1]

    assert TestClient(app).get("/items").json() == {"id": 1}


def test_registering_a_route_calls_get_type_hints_once(monkeypatch):
    """`resolve_response_contract` and `build_plan` share one `get_type_hints` call."""
    calls = []
    real = typing.get_type_hints

    def counted(*args, **kwargs):
        calls.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(_handler_plan, "get_type_hints", counted)
    monkeypatch.setattr(typing, "get_type_hints", counted)

    app = Veloce(openapi_url=None)

    @app.get("/items/{item_id}")
    async def read_item(item_id: int, q: str = "all") -> _PublicItem:
        return _PublicItem(id=item_id)

    assert calls == [read_item]


def test_an_annotated_return_model_still_infers_the_response_contract():
    """Sharing `include_extras=True` hints keeps `Annotated[Model, ...]` contracts."""

    async def single() -> Annotated[_PublicItem, "documented"]:
        return _PublicItem(id=1)

    async def many() -> list[Annotated[_PublicItem, "documented"]]:
        return [_PublicItem(id=1)]

    async def maybe() -> Annotated[_PublicItem, "documented"] | None:
        return None

    assert resolve_return_model(single) is _PublicItem
    assert resolve_response_contract(single) is _PublicItem
    assert resolve_response_contract(many) == list[_PublicItem]
    assert resolve_response_contract(maybe) == typing.Union[_PublicItem, None]  # noqa: UP007


def test_a_slotted_callable_instance_resolves_its_hints_once():
    """A `__slots__`-only callable takes no weakref itself, yet unwraps to `__call__`."""
    _CLIENT_BUILDS.clear()

    class _SlottedHandler:
        __slots__ = ()

        async def __call__(
            self,
            client_id: Annotated[int, Depends(_build_client())],
        ) -> _PublicItem:
            return _PublicItem(id=client_id)

    app = Veloce(openapi_url=None)
    app.add_route("/slotted", _SlottedHandler(), methods=["GET"], name="slotted")
    assert _CLIENT_BUILDS == [1]
    assert TestClient(app).get("/slotted").json() == {"id": 1}


def test_a_functools_partial_handler_resolves_its_hints_once():
    _CLIENT_BUILDS.clear()

    async def base(
        prefix: str,
        client_id: Annotated[int, Depends(_build_client())],
    ) -> _PublicItem:
        return _PublicItem(id=client_id)

    app = Veloce(openapi_url=None)
    app.add_route("/partial", functools.partial(base, "p"), methods=["GET"], name="partial")
    assert _CLIENT_BUILDS == [1]


def test_building_the_docs_reuses_the_registered_signature(monkeypatch):
    """OpenAPI reads the inspection registration kept, for a dependency as well."""
    app = Veloce(title="T", version="1")

    async def current_page(page: int = 1) -> int:
        return page

    @app.get("/items/{item_id}")
    async def read_item(item_id: int, page: int = Depends(current_page)) -> _PublicItem:
        return _PublicItem(id=item_id)

    inspected = []
    real = inspect.signature

    def counted(obj, *args, **kwargs):
        inspected.append(obj)
        return real(obj, *args, **kwargs)

    monkeypatch.setattr(inspect, "signature", counted)
    operation = app.openapi()["paths"]["/items/{item_id}"]["get"]

    assert {p["name"] for p in operation["parameters"]} == {"item_id", "page"}
    assert read_item not in inspected
    assert current_page not in inspected


def test_two_partials_over_one_function_get_their_own_signatures():
    """The key is the object handed in, not the function it unwraps to."""

    def base(a: int, b: int = 2):
        return a + b

    one_bound = functools.partial(base, 1)
    other_bound = functools.partial(base, b=3)
    assert len(build_plan(one_bound).slots) == 1
    assert len(build_plan(other_bound).slots) == 2


# ── the cache must not hold, and must not hit ───────────────────────


def test_an_unresolvable_annotation_is_re_salvaged_every_time():
    """Tolerated under a template naming it, refused under one that does not.

    This order is the discriminating one: the tolerated call would populate a
    cache, and the refusal would then never happen.
    """

    async def handler(x: NoSuchName):  # noqa: F821
        return x

    with pytest.warns(UserWarning, match="could not resolve"):
        build_plan(handler, path_params=frozenset({"x"}))
    with pytest.raises(TypeError, match="could not resolve"):
        build_plan(handler)


def test_an_unresolvable_annotation_on_add_route_still_fails_closed():
    """`resolve_response_contract` degrading first must not poison `build_plan`."""
    app = Veloce(openapi_url=None)

    with pytest.raises(TypeError, match="could not resolve"):

        @app.get("/broken")
        async def broken(x: NoSuchName) -> _PublicItem:  # noqa: F821
            return _PublicItem(id=1)


def test_the_docs_survive_an_annotation_that_does_not_resolve():
    """An unresolved optional parameter is documented without its type."""
    app = Veloce(title="T", version="1")

    with pytest.warns(UserWarning, match="could not resolve"):

        @app.get("/loose")
        async def loose(limit: int = 5, extra: NoSuchName = None) -> dict:  # noqa: F821
            return {}

    operation = app.openapi()["paths"]["/loose"]["get"]
    assert {p["name"] for p in operation["parameters"]} == {"limit", "extra"}


def test_a_callable_that_cannot_be_weak_referenced_still_plans():
    """A builtin takes no weak reference, so the lookup itself must tolerate it.

    Planned twice because the write is what would raise on the first call and
    the read on the second.
    """
    first = build_plan(len)
    second = build_plan(len)
    assert len(first.slots) == len(second.slots)


def test_the_cache_does_not_keep_a_handler_alive():
    """A strong-keyed cache would pin every handler for the process lifetime."""

    async def handler(q: str = "all") -> _PublicItem:
        return _PublicItem(id=1)

    assert resolve_response_contract(handler) is _PublicItem
    build_plan(handler)
    ref = weakref.ref(handler)
    del handler
    assert ref() is None
