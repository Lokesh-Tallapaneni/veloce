"""Request package — gateway preserving the `veloce.http.request` import paths.

`Request` is `request.Request` over four layers, each a mixin on the one before
it: `_base` (slotted state, headers and body metadata), `_negotiation` (Accept,
validators, cookies), `_url` (URL, matched route, connection) and `_body` (body,
form, JSON and per-request state). `State` and `Address` are re-exported because
callers have always imported them from here.

`_split_etag_list` is re-exported deliberately: tests reach it through the
package path.
"""

from __future__ import annotations

from typing import Any

from veloce.http.datastructures import Address, State
from veloce.http.request._negotiation import _split_etag_list as _split_etag_list
from veloce.http.request.request import Request

__all__ = ["Address", "Request", "State"]


def __getattr__(name: str) -> Any:
    """`UploadFile` kept reachable here - the flat `request.py` imported it too."""
    if name == "UploadFile":
        import warnings

        from veloce._warnings import VeloceDeprecationWarning
        from veloce.http.datastructures import UploadFile

        warnings.warn(
            "Importing `UploadFile` from `veloce.http.request` is deprecated; "
            "import it from `veloce.http.datastructures` (or `veloce`) instead.",
            VeloceDeprecationWarning,
            stacklevel=2,
        )
        globals()["UploadFile"] = UploadFile
        return UploadFile
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
