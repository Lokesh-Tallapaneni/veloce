"""Contrib sub-package — optional integrations.

Names resolve on first attribute access, so an optional integration is not
imported until one of its names is used. The `mcp` sub-package exports nothing
through `_EXPORTS`; import `veloce.contrib.mcp` directly to reach it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from veloce._internal import _reown_reexports

if TYPE_CHECKING:  # pragma: no cover
    from veloce.contrib.docs_ui import setup_openapi_routes
    from veloce.contrib.openapi import get_openapi_schema
    from veloce.contrib.redis import RedisCache, RedisRateLimitBackend, RedisSessionStore
    from veloce.contrib.staticfiles import StaticFiles
    from veloce.contrib.templating import (
        Jinja2Templates,
        render_template,
        render_template_string,
        stream_template,
    )

# Resolved once per name per process, never on a per-request path.
_EXPORTS: dict[str, str] = {
    "Jinja2Templates": "veloce.contrib.templating",
    "RedisCache": "veloce.contrib.redis",
    "RedisRateLimitBackend": "veloce.contrib.redis",
    "RedisSessionStore": "veloce.contrib.redis",
    "StaticFiles": "veloce.contrib.staticfiles",
    "get_openapi_schema": "veloce.contrib.openapi",
    "render_template": "veloce.contrib.templating",
    "render_template_string": "veloce.contrib.templating",
    "setup_openapi_routes": "veloce.contrib.docs_ui",
    "stream_template": "veloce.contrib.templating",
}

__all__ = [
    "Jinja2Templates",
    "RedisCache",
    "RedisRateLimitBackend",
    "RedisSessionStore",
    "StaticFiles",
    "get_openapi_schema",
    "render_template",
    "render_template_string",
    "setup_openapi_routes",
    "stream_template",
]


def __getattr__(name: str) -> Any:
    """Import the module owning `name` on first access, then cache it here."""
    module_name = _EXPORTS.get(name)
    if module_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    import importlib

    value = getattr(importlib.import_module(module_name), name)
    _reown_reexports(__name__, (name,), {name: value})
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(__all__)
