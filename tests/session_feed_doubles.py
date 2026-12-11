"""Stand-ins for the two services the session feed is composed from.

They live here, beside `graph_batch_doubles.py`, because two test modules now drive the same
seam: the address resolver (`resolve_feed_addresses`) and the feed that calls it
(`build_session_feed`). Two copies of a double drift, and a drifting double is a fixture that
cannot contradict its author.

Both answer the way the real services answer, and the shape is MEASURED rather than invented
(2026-10-15, against `ai-council-graph-service-1` and `ai-council-telemetry-service-1` on the
stand):

* `list_knowledge_titles(project_id)` → `json_payload` holding `{"entries": [{fqn, title, type}]}` —
  the listing's selection with three properties of each entry (KR-54; the listing it replaced carried
  9 775 667 characters for the largest project, 2026-11-17);
* `get_conventions(project_id)` → `{"conventions": [{fqn, name, …}]}`, 109 rules, 42-627 ms;
* `get_session_timeline(session_id, scope)` → the real `GetSessionTimelineResponse`, whose rows
  carry `address_keys` saying which attributes hold addresses.

The counters are the point of the graph double: what must not grow with the feed's size is how
often the whole project is pulled across the wire.
"""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace


class GraphCandidatesDouble:
    """`list_knowledge_titles` and `get_conventions`, counting how often each is asked."""

    def __init__(
        self,
        entries: list[tuple[str, str, str]],
        rules: list[tuple[str, str]] | None = None,
    ) -> None:
        self._entries = list(entries)
        self._rules = list(rules or [])
        self.list_calls = 0
        self.rule_calls = 0

    def add_entry(self, fqn: str, title: str, type_: str) -> None:
        """An entry written after the list was last pulled — the staleness that matters."""
        self._entries.append((fqn, title, type_))

    async def list_knowledge_titles(self, request: object) -> object:
        # Yields, because the real one does: it is a call on the wire. Without this the double
        # returns inside the caller's own step, nothing ever interleaves, and a test of what
        # concurrent callers cost cannot tell a shared pull from several.
        await asyncio.sleep(0)
        self.list_calls += 1
        payload = {
            "entries": [
                {"fqn": fqn, "title": title, "type": type_}
                for fqn, title, type_ in self._entries
            ],
        }
        return SimpleNamespace(json_payload=json.dumps(payload))

    async def get_conventions(self, request: object) -> object:
        await asyncio.sleep(0)
        self.rule_calls += 1
        payload = {"conventions": [{"fqn": fqn, "name": name} for fqn, name in self._rules]}
        return SimpleNamespace(json_payload=json.dumps(payload))


class TelemetryFeedDouble:
    """`get_session_timeline`, answering with the REAL response message.

    The message is the producer's own type, so a row here cannot carry a field telemetry does
    not emit — the mistake a hand-built dict makes silently.
    """

    def __init__(self, response: object) -> None:
        self._response = response
        self.timeline_calls: list[str] = []

    async def get_session_timeline(self, request: object) -> object:
        await asyncio.sleep(0)
        self.timeline_calls.append(getattr(request, "session_id", ""))
        return self._response
