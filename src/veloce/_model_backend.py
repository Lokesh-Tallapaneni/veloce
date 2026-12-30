"""Model-backend detection — Pydantic, msgspec, and Pydantic-adapted types.

Detection is registration-time on the request side (a plan slot is tagged with
the backend once) and a single `isinstance` on the response side. msgspec is an
optional `[fast]` extra: it is probed once at import and never required, so with
it absent every msgspec branch is dead and behaviour is identical to today.
"""

from __future__ import annotations

import contextlib
import dataclasses
import datetime as _datetime
import decimal as _decimal
import operator
import types
import typing
import weakref
from collections.abc import Callable
from enum import IntEnum
from typing import Any, cast, get_args, get_origin

from pydantic import BaseModel as _PydanticModel
from pydantic import TypeAdapter

# Typed `Any`, not `type | None`, so `issubclass` needs no per-call assert.
try:
    import msgspec as _msgspec

    _MSGSPEC_STRUCT: Any = _msgspec.Struct
    _HAS_MSGSPEC = True
except ImportError:  # pragma: no cover - exercised in the no-msgspec CI leg
    _msgspec = cast("Any", None)
    _MSGSPEC_STRUCT = None
    _HAS_MSGSPEC = False


# Recognises `typing_extensions.TypedDict`, which Pydantic requires below 3.12.
try:
    from typing_extensions import is_typeddict as _is_typeddict
except ImportError:  # pragma: no cover - typing_extensions comes with pydantic
    from typing import is_typeddict as _is_typeddict


class ModelBackend(IntEnum):
    """Which validation/serialization backend owns a model type."""

    NONE = 0  # not a model - backend / JSONResponse straight through
    PYDANTIC = 1  # subclass of pydantic.BaseModel
    MSGSPEC = 2  # subclass of msgspec.Struct
    ADAPTED = 3  # stdlib object type Pydantic validates through a TypeAdapter


def is_pydantic_model(tp: Any) -> bool:
    """Return True when `tp` is a `pydantic.BaseModel` subclass."""
    return isinstance(tp, type) and issubclass(tp, _PydanticModel)


def resolve_return_model(handler: Callable[..., Any]) -> Any:
    """Return the model type a handler declares as its return annotation, or `None`.

    Registration-time only. Only a model type is returned: a transport shape,
    `Any`, a bare `dict`, `None`, or an unresolvable annotation degrades to
    `None`, so an unrepresentable return type declares no contract rather than
    needing an explicit opt-out.

    The **base** of the return-annotation contract, so the HTTP door
    (`response_model`, OpenAPI) and the MCP door (`outputSchema`) derive the same
    model from the same handler; `resolve_response_contract` widens it through
    this function rather than restating the base checks.
    """
    return _base_return_model(_return_annotation(handler))


def _strip_annotated(tp: Any) -> Any:
    """Peel `Annotated[T, ...]` wrappers from a return annotation.

    `resolve_type_hints` keeps `include_extras=True` so parameter markers in
    `Annotated` metadata survive for `build_plan` and OpenAPI; peeling extras on
    the return annotation preserves `Annotated[Model, Doc(...)]` as a response
    contract without running `get_type_hints` a second time.
    """
    while get_origin(tp) is typing.Annotated:
        tp = get_args(tp)[0]
    origin = get_origin(tp)
    if origin is list:
        args = get_args(tp)
        if args:
            inner = _strip_annotated(args[0])
            return types.GenericAlias(list, (inner,)) if inner is not args[0] else tp
        return tp
    if origin in (typing.Union, types.UnionType):
        args = get_args(tp)
        if args:
            stripped = tuple(_strip_annotated(a) for a in args)
            if stripped != args:
                return operator.getitem(typing.Union, stripped)
        return tp
    return tp


def _return_annotation(handler: Callable[..., Any]) -> Any:
    """Read the handler's resolved `return` annotation, or `None` if unreadable.

    Resolved through `resolve_type_hints` so a `from __future__ import
    annotations` string annotation yields the real class and shares one
    evaluation with `build_plan` and OpenAPI.
    """
    try:
        # breaks _model_backend -> _handler_plan -> _model_backend cycle
        from veloce._handler_plan import resolve_type_hints

        hints = resolve_type_hints(handler)
    except Exception:
        return None
    return _strip_annotated(hints.get("return"))


def _base_return_model(annotation: Any) -> Any:
    """Return the model an annotation declares directly, or `None`.

    The checks both resolvers share: a Pydantic model, a msgspec struct, or an
    adaptable shape (a dataclass / `TypedDict`).
    """
    if is_pydantic_model(annotation) or is_msgspec_struct(annotation):
        return annotation
    if is_adaptable_model(annotation):
        return annotation
    return None


def _is_model_union(tp: Any) -> bool:
    """True when `tp` is a union whose members are all models or `None`."""
    if get_origin(tp) not in (typing.Union, types.UnionType):
        return False
    args = get_args(tp)
    if not args:
        return False
    members = [a for a in args if a is not type(None)]
    return bool(members) and all(is_pydantic_model(a) or is_msgspec_struct(a) for a in members)


def resolve_response_contract(handler: Callable[..., Any]) -> Any:
    """Return the response contract a handler declares in its return annotation.

    Registration-time only. Widens `resolve_return_model` to the shapes a route
    can document and serialize: a model, `list[Model]`, and a union of models
    (including `Model | None`). A union documents its alternatives but does not
    filter, since which member to re-shape through is ambiguous, so only a model
    and `list[Model]` reach the response filter. Anything else returns `None`.
    """
    annotation = _return_annotation(handler)
    if annotation is None:
        return None
    base = _base_return_model(annotation)
    if base is not None:
        return base
    origin = get_origin(annotation)
    if origin is list:
        args = get_args(annotation)
        if args and (is_pydantic_model(args[0]) or is_msgspec_struct(args[0])):
            return annotation
        return None
    if _is_model_union(annotation):
        return annotation
    return None


def is_msgspec_struct(tp: Any) -> bool:
    """Return True when `tp` is a `msgspec.Struct` subclass (and msgspec is installed)."""
    # `_HAS_MSGSPEC` short-circuits first, so `_MSGSPEC_STRUCT` is never None here.
    return _HAS_MSGSPEC and isinstance(tp, type) and issubclass(tp, _MSGSPEC_STRUCT)


def struct_to_dict(obj: Any) -> dict[str, Any]:
    """Return a `msgspec.Struct` instance's fields as a dict.

    Shallow by design: the calling JSON encoder recurses into nested values.
    """
    return dict(_msgspec.structs.asdict(obj))


def is_adaptable_model(tp: Any) -> bool:
    """Return True for a dataclass or `TypedDict` Pydantic can validate.

    These describe an object shape without being a `BaseModel`; untreated they
    fall to the scalar path and are advertised as a string.
    """
    if _is_typeddict(tp):
        return _typeddict_is_adaptable(tp)
    # `is_dataclass` answers True for an instance too; a slot annotation is a type.
    return isinstance(tp, type) and dataclasses.is_dataclass(tp)


# Answered once per type; weak keys so a locally-defined type is collected with it.
_typeddict_support: weakref.WeakKeyDictionary[Any, bool] = weakref.WeakKeyDictionary()


def _typeddict_is_adaptable(tp: Any) -> bool:
    """Whether Pydantic will build an adapter for this `TypedDict`.

    Below Python 3.12 Pydantic refuses a `typing.TypedDict` outright, since only
    `typing_extensions.TypedDict` records the required/optional keys it needs.
    Probed once; when unsupported the type is treated as the plain mapping it is
    rather than promised as a validated object.
    """
    cached = _typeddict_support.get(tp)
    if cached is not None:
        return cached
    try:
        TypeAdapter(tp)
        supported = True
    except Exception:
        supported = False
    with contextlib.suppress(TypeError):
        _typeddict_support[tp] = supported
    return supported


# Construction runs a schema build, so it must never happen per request.
_adapters: weakref.WeakKeyDictionary[Any, TypeAdapter[Any]] = weakref.WeakKeyDictionary()


def adapter_for(tp: Any) -> TypeAdapter[Any]:
    """Return the memoised `TypeAdapter` validating `tp`."""
    try:
        cached = _adapters.get(tp)
    except TypeError:  # pragma: no cover - unhashable annotation
        return TypeAdapter(tp)
    if cached is not None:
        return cached
    built = TypeAdapter(tp)
    with contextlib.suppress(TypeError):
        _adapters[tp] = built
    return built


# `datetime.datetime`/`datetime.time` are checked via `datetime.date`, their
# common base in the `date`/`time` pairing pydantic-core treats alike here.
# `bytes` dumps as a raw (possibly invalid-UTF-8) string rather than base64;
# `timedelta` as an ISO 8601 duration string rather than a number of seconds.
_DUMP_JSON_UNSAFE_TYPES = (
    _datetime.date,
    _datetime.time,
    _datetime.timedelta,
    _decimal.Decimal,
    bytes,
    bytearray,
    set,
    frozenset,
)

# Checked by origin, not element type: pydantic-core dumps a set/frozenset in
# its own hash order, the app's encoder in `sorted(obj, key=str)` order - the
# container itself is unsafe regardless of what it holds.
_DUMP_JSON_UNSAFE_ORIGINS = (set, frozenset)

# Keyed by model class, not by instance - the question is about the schema.
_dump_json_matches_cache: weakref.WeakKeyDictionary[type[_PydanticModel], bool] = (
    weakref.WeakKeyDictionary()
)


def dump_json_matches_model_dump(model: type[_PydanticModel]) -> bool:
    """Whether `model`'s fields all serialize the same through both paths.

    pydantic-core's native JSON writer diverges from what the app's own JSON
    encoder writes for the per-item path on several types: a UTC `datetime`
    (`Z` suffix vs `+00:00`), a `Decimal` or `timedelta` (a string vs a
    number), `bytes` (the raw, possibly invalid-UTF-8 string vs base64), and a
    `set`/`frozenset` (its own hash order vs `sorted(obj, key=str)`). A field
    typed `Any`, or a model accepting `extra="allow"` fields, can hold any of
    these at runtime with no declared type to check, so both are treated as
    unsafe outright. A model with none of this anywhere in its field tree -
    including through a nested model, `list`, `dict`, or `X | None` - is
    unaffected either way. Checked once per model class and cached; a
    self-referential model is judged safe at the cycle rather than walked
    forever.
    """
    cached = _dump_json_matches_cache.get(model)
    if cached is not None:
        return cached
    safe = _fields_are_dump_json_safe(model, set())
    with contextlib.suppress(TypeError):
        _dump_json_matches_cache[model] = safe
    return safe


def _fields_are_dump_json_safe(
    model: type[_PydanticModel], seen: set[type[_PydanticModel]]
) -> bool:
    if model in seen:
        return True
    seen.add(model)
    # An extra field under `extra="allow"` has no declared type to check and
    # can hold anything at runtime - not in `model_fields`, so the walk below
    # would never see it.
    if model.model_config.get("extra") == "allow":
        return False
    return all(
        _type_is_dump_json_safe(field.annotation, seen) for field in model.model_fields.values()
    )


def _type_is_dump_json_safe(tp: Any, seen: set[type[_PydanticModel]]) -> bool:
    if tp is None:
        return True
    # An untyped field can hold anything at runtime, unsafe types included;
    # `isinstance(Any, type)` is True (3.11+), so this must come before the
    # `isinstance` branch below or it is wrongly treated as a safe plain type.
    if tp is typing.Any:
        return False
    origin = get_origin(tp)
    if origin is not None:
        if origin in _DUMP_JSON_UNSAFE_ORIGINS:
            return False
        return all(_type_is_dump_json_safe(arg, seen) for arg in get_args(tp))
    if isinstance(tp, type):
        if issubclass(tp, _DUMP_JSON_UNSAFE_TYPES):
            return False
        if is_pydantic_model(tp):
            return _fields_are_dump_json_safe(cast("type[_PydanticModel]", tp), seen)
    return True


def shape_through_model(value: Any, model: Any) -> Any:
    """Validate `value` against `model` and dump it as JSON-compatible data.

    One shaper for every backend. Raises when the value does not conform; the
    caller decides how to report that.
    """
    if is_pydantic_model(model):
        # `model_validate` on a subclass returns that subclass, leaking excluded
        # fields; by alias because `model_validate` accepts one only by alias.
        payload = value.model_dump(by_alias=True) if is_pydantic_model(type(value)) else value
        return model.model_validate(payload).model_dump(mode="json")
    if is_msgspec_struct(model):
        # `TypeAdapter` raises on a Struct; `convert` drops undeclared fields.
        return _msgspec.to_builtins(_msgspec.convert(_msgspec.to_builtins(value), model))
    adapter = adapter_for(model)
    # The adapter refuses a *different* dataclass; the detour also drops extras.
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        value = dataclasses.asdict(value)
    return adapter.dump_python(adapter.validate_python(value), mode="json")


def backend_of(tp: Any) -> ModelBackend:
    """Classify a single, already-unwrapped type. Registration-time only.

    `ADAPTED` is tested last because a Pydantic dataclass is a dataclass too, and
    the dedicated backends describe such a type more precisely.
    """
    if is_pydantic_model(tp):
        return ModelBackend.PYDANTIC
    if is_msgspec_struct(tp):
        return ModelBackend.MSGSPEC
    if is_adaptable_model(tp):
        return ModelBackend.ADAPTED
    return ModelBackend.NONE
