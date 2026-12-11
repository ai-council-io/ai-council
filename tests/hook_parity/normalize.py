"""What a hook makes up on each run — a time, a run's id — written as a token, so two runs of one hook
compare on what it decided rather than on when it ran (HK-3.0, part 0e).

A value becomes a token only when the case did not hand it to the hook: a session id or a time the
payload or a planted file carries stays literal, so a hook that passes on the wrong one is still
DIFFERENT. Tokens are numbered per kind by first appearance within one dimension of an observation —
`<time-1>`, `<id-1>`, `<epoch-1>` — so one value written twice is one token and two values are two,
which a hook that should reuse one id and mints two cannot hide. The caller fixes the order: the
requests in an order their values cannot change, the files by path. One numbering per dimension keeps
a difference in one dimension from renumbering — and so reddening — another; the price is that one
value shared by a request and a file is not checked to be the same value in both.

What it does not do: tell a time from another value of its shape — a ten- or thirteen-digit number
in the epoch range of 2017–2049 is taken for one; compare two times (one second apart, they are two
tokens, not "close"); see a moving value of another kind — a random hex name, a counter, `$RANDOM` —
which leaves the case UNSTABLE, as before. A duration is known by its KEY, not its shape: a number under
a key ending `_ms` that names no moment (`waited_ms`, not `occurred_at_ms`) is a `<duration>`, unnumbered —
so a hook that stops reporting it, or reports it under another key, is still DIFFERENT, and one that waits
a different time is not.
"""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

#: A key whose number is how long something took: milliseconds, and not the moment something happened.
_DURATION_KEY = re.compile(r"(?<!_at)_ms$")
_KINDS = re.compile(
    r"(?P<time>\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d+)?(?:Z|[+-]\d{2}:?\d{2})?)"
    r"|(?P<id>\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b)"
    r"|(?P<epoch>(?<![\d.])(?:1[5-9]|2[0-4])\d{8}(?:\d{3})?(?:\.\d+)?(?!\d|\.\d))",
)


def shape(text: str) -> str:
    """``text`` with every moving value as its kind alone: an order that the values cannot change."""
    return _KINDS.sub(lambda match: f"<{match.lastgroup}>", text)


class Normalizer:
    """One observation's tokens. ``given`` is everything the case handed the hook, as text."""

    def __init__(self, given: str) -> None:
        self._given = given
        self._tokens: dict[tuple[str, str], str] = {}
        self._counts: Counter[str] = Counter()

    def text(self, text: str) -> str:
        return _KINDS.sub(self._token, text)

    def value(self, value: Any) -> Any:  # noqa: ANN401 — a JSON value, of whatever type
        """A JSON value with its strings, keys and epoch-range numbers made tokens."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, list):
            return [self.value(item) for item in value]
        if isinstance(value, dict):
            return {self.text(str(key)): self._duration(str(key), item) for key, item in value.items()}
        if isinstance(value, int | float) and not isinstance(value, bool):
            token = self.text(str(value))
            return value if token == str(value) else token
        return value

    def _duration(self, key: str, item: Any) -> Any:  # noqa: ANN401 — a JSON value, of whatever type
        measured = isinstance(item, int | str) and not isinstance(item, bool) and str(item).isdigit()
        if measured and _DURATION_KEY.search(key) and f'"{key}": "{item}"' not in self._given \
                and f'"{key}": {item}' not in self._given:
            return "<duration>"
        return self.value(item)

    def _token(self, match: re.Match[str]) -> str:
        value, kind = match.group(0), str(match.lastgroup)
        if value in self._given:
            return value
        if (kind, value) not in self._tokens:
            self._counts[kind] += 1
            self._tokens[(kind, value)] = f"<{kind}-{self._counts[kind]}>"
        return self._tokens[(kind, value)]
