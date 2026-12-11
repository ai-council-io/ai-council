"""What the Stop hook sends for the end-of-turn checklist: `POST /mcp/hooks/completion-check`.

The hook knows what this server cannot: which project rules its reader's context window was handed.
It sends the record it keeps of them (`window`, fqn → version, written once a rulebook or a prompt
reached the reader) and whether a rulebook went out at all (`rulebook_in_window`) — the second
alone when the record is missing, a marker restored from the transcript without it. The checklist
counts what the record holds and shows the rest (`reflection_core.render_completion_check`).

What it does not do: render, or read the person's limits — the checklist is not a delivery channel
of theirs.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class CheckpointRequest:
    edited_files: list[str]
    #: fqn → version the reader's window holds; ``None`` when the hook keeps no record.
    window: dict[str, str] | None
    #: A rulebook reached the window, whether or not its record survived.
    rulebook_in_window: bool
    #: The characters the agent's turn-end channel carries whole; ``None``: no cut.
    budget_chars: int | None


def request_from_wire(body: object) -> tuple[str, CheckpointRequest]:
    """The project and the request a hook's JSON body names; a malformed body raises, naming the field."""
    if not isinstance(body, dict):
        raise TypeError("the body must be a JSON object")
    project = str(body.get("project") or "").strip()
    if not project:
        raise ValueError("missing required field: project")
    rulebook = body.get("rulebook_in_window", False)
    if not isinstance(rulebook, bool):
        raise ValueError("rulebook_in_window must be true or false")
    return project, CheckpointRequest(
        edited_files=_edited_files(body.get("edited_files")), window=_window(body.get("window")),
        rulebook_in_window=rulebook, budget_chars=_budget(body.get("budget_chars")),
    )


def _edited_files(value: object) -> list[str]:
    edited = value or []
    if not isinstance(edited, list) or not all(isinstance(f, str) for f in edited):
        raise ValueError("edited_files must be a list of paths")
    return [f for f in edited if f.strip()]


def _window(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in value.items()):
        raise ValueError("window must map rule FQNs to versions, or be null")
    return value


def _budget(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ValueError("budget_chars must be a positive integer")
    return value
