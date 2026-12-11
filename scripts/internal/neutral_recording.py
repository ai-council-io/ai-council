"""A recording names no session, message or request of the run it was taken from (OC-6.3).

A recording is a vendor CLI's stream kept as a test fixture (`*.jsonl`) or what an agent leg's drive
left (`*_leg_evidence/`). Taken from a real run, it carries that run's identifiers: UUIDs of sessions,
turns, messages and installations, and the Messages API's `msg_…`, `req_…`, `toolu_…`.

`neutral_recording.py FILE...` names each file holding an identifier that is not neutral and exits 1.
`--write` replaces every such identifier with a neutral one of the same shape — a UUID keeps its
version and length, a prefixed id its prefix and length — and one value gets one replacement across
every file of the call, so what was equal stays equal and what differed stays different. Give one
call every file of a recording. Neutral is low entropy: what this writes, and the hand-made values
fixtures already use (`11111111-1111-4111-8111-111111111111`); a neutral value is never handed out
twice. An agent leg's drive runs ``Neutralizer`` over its own evidence as it writes it
(``leg_evidence.record``), so a fixture copied from a drive's work directory is neutral already.

What this does not see: an identifier of another shape (an opaque blob, a thinking block's
signature, a vendor id with a prefix not listed here), and names, paths and hosts — the gates of
OC-6.1 and OC-6.2 judge those.
"""

from __future__ import annotations

import argparse
import math
import re
import sys
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

IDENTIFIER = re.compile(
    r"(?<![0-9A-Za-z])(?P<uuid>[0-9a-f]{8}-[0-9a-f]{4}-(?P<version>[0-9a-f])[0-9a-f]{3}-[0-9a-f]{4}-[0-9a-f]{12})"
    r"(?![0-9A-Za-z])"
    r"|(?<![0-9A-Za-z_])(?P<prefix>msg|req|toolu|srvtoolu)_(?P<tail>[0-9A-Za-z]{20,})(?![0-9A-Za-z])"
)
#: Bits per character below which a value is a made-up one: a random UUID carries about 3.7, what this
#: tool writes and the repeated-digit UUIDs of fixtures under 1.
NEUTRAL_ENTROPY = 2.0


def _entropy(text: str) -> float:
    counts = Counter(text)
    return -sum(n / len(text) * math.log2(n / len(text)) for n in counts.values())


def _random_part(match: re.Match[str]) -> str:
    return match["uuid"].replace("-", "") if match["uuid"] else match["tail"]


def is_neutral(match: re.Match[str]) -> bool:
    return _entropy(_random_part(match)) < NEUTRAL_ENTROPY


def _neutral(match: re.Match[str], number: int) -> str:
    if match["uuid"]:
        return f"00000000-0000-{match['version']}000-8000-{number:012d}"
    tail = str(number).rjust(len(match["tail"]), "0")
    return f"{match['prefix']}_{tail}"


class Neutralizer:
    """One replacement per value, across every text it is given."""

    def __init__(self, texts: Iterable[str]) -> None:
        self._taken = {m[0] for text in texts for m in IDENTIFIER.finditer(text) if is_neutral(m)}
        self._given: dict[str, str] = {}
        self._number = 0

    def _replacement(self, match: re.Match[str]) -> str:
        if is_neutral(match):
            return match[0]
        if match[0] not in self._given:
            candidate = match[0]
            while candidate == match[0] or candidate in self._taken:
                self._number += 1
                candidate = _neutral(match, self._number)
            self._taken.add(candidate)
            self._given[match[0]] = candidate
        return self._given[match[0]]

    def rewrite(self, text: str) -> str:
        return IDENTIFIER.sub(self._replacement, text)


def real_identifiers(text: str) -> list[str]:
    return [m[0] for m in IDENTIFIER.finditer(text) if not is_neutral(m)]


def _arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Name or replace the identifiers of a real run in recordings.")
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--write", action="store_true", help="replace every identifier of a real run")
    return parser.parse_args()


def main() -> int:
    args = _arguments()
    texts = {path: path.read_text(encoding="utf-8") for path in args.files}
    if args.write:
        neutralizer = Neutralizer(texts.values())
        for path, text in texts.items():
            rewritten = neutralizer.rewrite(text)
            if rewritten != text:
                path.write_text(rewritten, encoding="utf-8")
    found = {path: real_identifiers(path.read_text(encoding="utf-8")) for path in args.files}
    for path, identifiers in found.items():
        if identifiers:
            print(f"{path}: {len(set(identifiers))} identifier(s) of a real run")
    return 1 if any(found.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
