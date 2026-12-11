"""Transport-agnostic resumable turn stream core (AI Council).

One implementation of the "resumable turn stream" plumbing shared by BOTH
transports that stream an LLM turn:

* ``agent-gateway`` (workspace chat — VM agent → gRPC reverse stream), and
* ``claude-bridge`` (project AI chat — in-process Claude Code runner).

Before this package each service carried its own copy of the per-turn replay
buffer + multi-subscriber fan-out + completion marker, so a fix had to be made
twice and the two drifted (the gaps that caused "messages disappear / completion
unknown"). The core lives here once; each service injects its own persistence /
transport around it.

See ADR-043 in the knowledge base (``knowledge/decision/b7ba004835524233966593fc45fdde53``) and the
contract invariants exercised in ``tests/``.
"""
from __future__ import annotations

from .hub import EOF, ReplayHub

__all__ = ["EOF", "ReplayHub"]
