"""Incremental UTF-8 validation for streamed WebSocket text payloads."""

from __future__ import annotations

import codecs


class _Utf8Validator:
    """Incremental UTF-8 validator for streamed TEXT payloads.

    RFC 6455 Sec. 8.1 requires TEXT payloads to be valid UTF-8 and Sec. 5.6 lets
    a message arrive as several continuation fragments, so this remembers the
    partial multi-byte sequence straddling a fragment boundary and rejects a bad
    byte on the first offending fragment rather than at the end.

    Backed by the stdlib's own incremental UTF-8 decoder (C-accelerated), which
    already rejects overlong encodings, surrogate halves (U+D800-U+DFFF) and
    values past U+10FFFF - except it waits for a surrogate's third byte before
    rejecting it, where RFC 6455 wants the second: `feed` checks the decoder's
    buffered lead bytes for that one case itself. A pure-ASCII chunk arriving
    with nothing buffered skips the decoder entirely. `feed` returns False on
    the first invalid byte; `done` is True only at a codepoint boundary.
    """

    __slots__ = ("_decoder",)

    def __init__(self) -> None:
        self._decoder = codecs.getincrementaldecoder("utf-8")("strict")

    @property
    def done(self) -> bool:
        return not self._decoder.getstate()[0]

    def feed(self, chunk: bytes | bytearray) -> bool:
        if not self._decoder.getstate()[0] and chunk.isascii():
            return True
        try:
            self._decoder.decode(bytes(chunk), False)
        except UnicodeDecodeError:
            return False
        # RFC 6455 Sec. 8.1 fail-fast: the decoder itself waits for a
        # surrogate's third byte to reject it; `ED A0..BF` already commits one.
        pending = self._decoder.getstate()[0]
        return not (len(pending) >= 2 and pending[0] == 0xED and 0xA0 <= pending[1] <= 0xBF)
