"""A name a flat module used to leak is still reachable, with a warning.

The module-split refactor curated each new package's `__init__.py` to its
deliberate public surface, which silently dropped names a pre-split module
only ever imported for its own use (`UploadFile` into `request.py`,
`InMemorySessionStore` into `sessions.py`) but that third-party code could
still have imported from that path. Each stays reachable through a
deprecation-warning `__getattr__`, pointing at the name's real home, rather
than breaking outright.
"""

from __future__ import annotations

import warnings

import pytest

import veloce.http.request as request_pkg
from veloce._warnings import VeloceDeprecationWarning
from veloce.http.datastructures import UploadFile as RealUploadFile
from veloce.sessions import InMemorySessionStore as RealInMemorySessionStore


def test_uploadfile_is_still_reachable_from_http_request():
    with pytest.warns(VeloceDeprecationWarning, match="datastructures"):
        # Deferred: the warning must fire inside this context, not at collection.
        from veloce.http.request import UploadFile

    assert UploadFile is RealUploadFile


def test_in_memory_session_store_is_still_reachable_from_middleware_sessions():
    with pytest.warns(VeloceDeprecationWarning, match="sessions"):
        # Deferred: the warning must fire inside this context, not at collection.
        from veloce.middleware.sessions import InMemorySessionStore

    assert InMemorySessionStore is RealInMemorySessionStore


def test_a_genuinely_missing_name_still_raises_import_error():
    with pytest.raises(ImportError):
        from veloce.http.request import ThisNameDoesNotExist  # noqa: F401


def test_warnings_are_not_repeated_once_the_name_is_cached():
    # The first access warns and caches; a second access on the same already-
    # imported module must not warn again.
    request_pkg.__dict__.pop("UploadFile", None)  # a sibling test may have cached it
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        request_pkg.UploadFile
        request_pkg.UploadFile  # second access: from the cached attribute
    deprecation_warnings = [w for w in caught if issubclass(w.category, VeloceDeprecationWarning)]
    assert len(deprecation_warnings) == 1
