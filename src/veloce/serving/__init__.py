"""Serving sub-package — HTTP protocol implementation."""

from __future__ import annotations

from veloce._internal import _reown_reexports
from veloce.serving.protocol import HttpProtocol

__all__ = ["HttpProtocol"]

_reown_reexports(__name__, __all__, globals())
