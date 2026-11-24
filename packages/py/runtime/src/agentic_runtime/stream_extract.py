"""Incrementally extract one string field from a streamed JSON object.

Agents with structured output produce JSON such as
``{"answer": "...", "citations": [...]}``. Users should see the answer text
appear token by token, not raw JSON. :class:`FieldStreamExtractor` consumes
the raw deltas and yields only the characters of the chosen top level string
field, decoding JSON escapes as it goes. Text that is not a JSON object (a
preamble before a tool call, say) passes through unchanged.
"""

from __future__ import annotations

_ESCAPES = {'"': '"', "\\": "\\", "/": "/", "b": "\b", "f": "\f", "n": "\n", "r": "\r", "t": "\t"}


class FieldStreamExtractor:
    def __init__(self, field: str) -> None:
        self._needle = f'"{field}"'
        self._buffer = ""
        self._mode = "detect"  # detect -> passthrough | seek -> value -> done
        self._escape = False
        self._unicode: str | None = None

    def feed(self, delta: str) -> str:
        if self._mode == "passthrough":
            return delta
        if self._mode == "done":
            return ""
        if self._mode == "value":
            return self._consume(delta)
        self._buffer += delta
        if self._mode == "detect":
            stripped = self._buffer.lstrip()
            if not stripped:
                return ""
            if stripped.startswith("```"):
                # A fenced block may still contain the JSON object; wait for its body.
                newline = stripped.find("\n")
                if newline == -1:
                    return ""
                stripped = stripped[newline + 1 :].lstrip()
                if not stripped:
                    return ""
            if not stripped.startswith("{"):
                self._mode = "passthrough"
                text, self._buffer = self._buffer, ""
                return text
            self._mode = "seek"
        return self._seek()

    def _seek(self) -> str:
        position = self._buffer.find(self._needle)
        if position == -1:
            return ""
        rest = self._buffer[position + len(self._needle) :].lstrip()
        if not rest.startswith(":"):
            return ""
        rest = rest[1:].lstrip()
        if not rest:
            return ""
        if not rest.startswith('"'):
            self._mode = "done"  # the field is not a string (null, number, ...)
            return ""
        self._mode = "value"
        self._buffer = ""
        return self._consume(rest[1:])

    def _consume(self, text: str) -> str:
        out: list[str] = []
        for char in text:
            if self._unicode is not None:
                self._unicode += char
                if len(self._unicode) == 4:
                    try:
                        out.append(chr(int(self._unicode, 16)))
                    except ValueError:
                        out.append("�")
                    self._unicode = None
            elif self._escape:
                self._escape = False
                if char == "u":
                    self._unicode = ""
                else:
                    out.append(_ESCAPES.get(char, char))
            elif char == "\\":
                self._escape = True
            elif char == '"':
                self._mode = "done"
                break
            else:
                out.append(char)
        return "".join(out)
