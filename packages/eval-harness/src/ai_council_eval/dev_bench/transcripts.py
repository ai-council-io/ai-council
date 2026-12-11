"""A task's transcripts beside its stream: the spend counted request by request, and what Council put into the
session — the two readings the pilot of the keycloak measurement asks for (plan
`knowledge/decision/b25eac15b5624adaaa0afabaaffae2d9`, step 7).

**Spend.** The client's `modelUsage` (`cli_stream`) is the task's spend. The transcripts are a second reading,
independent of it: every request of the session's main agent (`<session>.jsonl`) and of its subagents
(`<session>/subagents/agent-*.jsonl`), each counted once. The client writes one record per content block of a
response, each carrying the request's whole `usage` (measured 2026-10-30 on a transcript of this machine: 1 398
of 1 987 requests in two or three records), so the last record of a `message.id` + `requestId` is the request.
What the client counts and the transcripts do not — a compaction is a call with no request in the transcript
(measured 2026-10-28, `knowledge/note/f54ff5921c6f4d29a70e99ac64668712`) — is the `difference`, named, never
folded in. Other sessions in the same tree (earlier tasks of the series) are in the archive too and are not
counted.

**Traces.** What reached the session from Council: the MCP servers the client connected (the stream's `init`),
its `mcp__<server>__*` calls, and the hooks' records in the transcripts (`hook_*`, `async_hook_response`; in the
VM no other hook runs). A's must be nothing; B's must not be — a zero in B says this reads the wrong place, not
that Council was silent.

A task whose archive holds no file of its session is "not measured", never zero.
"""

from __future__ import annotations

import json
import tarfile
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from ai_council_eval.cli_stream import totalled
from ai_council_eval.dev_bench.series import load_series

#: Where each kind of `cli_stream.SPEND_KINDS` sits in a request's `usage`.
USAGE_PATHS = {
    "input_tokens": ("input_tokens",),
    "output_tokens": ("output_tokens",),
    "cache_read_input_tokens": ("cache_read_input_tokens",),
    "cache_creation_input_tokens": ("cache_creation_input_tokens",),
    "cache_creation_5m_input_tokens": ("cache_creation", "ephemeral_5m_input_tokens"),
    "cache_creation_1h_input_tokens": ("cache_creation", "ephemeral_1h_input_tokens"),
    "thinking_tokens": ("output_tokens_details", "thinking_tokens"),
}
#: The model the client names on a message it made up itself (an API error shown as a reply): not a request.
SYNTHETIC = "<synthetic>"


def records(lines: Iterable[str]) -> Iterable[dict[str, Any]]:
    """The JSON objects of a transcript or a stream, one per line; a line that is not one is skipped."""
    for line in lines:
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            yield record


def _belongs(name: str, sessions: list[str]) -> bool:
    for session in sessions:
        if name.endswith(f"/{session}.jsonl"):
            return True
        _, found, rest = name.partition(f"/{session}/subagents/")
        if found and rest.startswith("agent-") and rest.endswith(".jsonl") and "/" not in rest:
            return True
    return False


def session_files(archive: Path, sessions: list[str]) -> dict[str, list[str]]:
    """The sessions' main transcripts and their subagents', by path in the archive; nothing else."""
    out: dict[str, list[str]] = {}
    if not archive.is_file():
        return out
    with tarfile.open(archive, "r:gz") as tar:
        for member in tar.getmembers():
            name = member.name.removeprefix("./")
            handle = tar.extractfile(member) if member.isfile() and _belongs(name, sessions) else None
            if handle is not None:
                out[name] = handle.read().decode(errors="replace").splitlines()
    return out


def _requests(files: Iterable[list[str]]) -> list[dict[str, Any]]:
    """Each request's message once: the last record of its `message.id` + `requestId`."""
    last: dict[tuple[str, str], dict[str, Any]] = {}
    for lines in files:
        for record in records(lines):
            message = record.get("message")
            if record.get("type") == "assistant" and isinstance(message, dict) and isinstance(message.get("usage"),
                                                                                                dict):
                last[(str(message.get("id")), str(record.get("requestId")))] = message
    return list(last.values())


def _dig(usage: dict[str, Any], path: tuple[str, ...]) -> int | None:
    value: Any = usage
    for key in path:
        value = value.get(key) if isinstance(value, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def request_spend(files: Iterable[list[str]]) -> dict[str, object]:
    """The requests' tokens per model and kind, in `cli_stream`'s shape; a kind no request names is absent."""
    by_model: dict[str, dict[str, int | float]] = {}
    for message in _requests(files):
        model = str(message.get("model") or "")
        if model == SYNTHETIC:
            continue
        counts = by_model.setdefault(model, {})
        for kind, path in USAGE_PATHS.items():
            if (n := _dig(message["usage"], path)) is not None:
                counts[kind] = counts.get(kind, 0) + n
    return totalled(by_model)


def difference(client: dict[str, Any], counted: dict[str, Any]) -> dict[str, dict[str, int | float]]:
    """What the client counted beyond the requests in the transcripts, per model and kind."""
    theirs, ours = client.get("by_model") or {}, counted.get("by_model") or {}
    return {model: {kind: theirs.get(model, {}).get(kind, 0) - ours.get(model, {}).get(kind, 0)
                    for kind in {*theirs.get(model, {}), *ours.get(model, {})}}
            for model in {*theirs, *ours}}


def _servers(stream_lines: Iterable[str]) -> list[str]:
    return sorted({f"{s.get('name')}: {s.get('status')}" for event in records(stream_lines)
                   if event.get("type") == "system" and event.get("subtype") == "init"
                   for s in event.get("mcp_servers") or [] if isinstance(s, dict)})


def _tool_uses(record: dict[str, Any]) -> Iterable[dict[str, Any]]:
    message = record.get("message")
    if record.get("type") == "assistant" and isinstance(message, dict):
        yield from (b for b in message.get("content") or [] if isinstance(b, dict) and b.get("type") == "tool_use")


def _is_hook(record: dict[str, Any]) -> bool:
    attachment = record.get("attachment")
    kind = str(attachment.get("type") or "") if isinstance(attachment, dict) else ""
    return record.get("type") == "attachment" and (kind.startswith("hook_") or kind == "async_hook_response")


def traces(stream_lines: list[str], files: Iterable[list[str]]) -> dict[str, Any]:
    """The MCP servers, the MCP calls by server and tool, and the hooks' records with their characters."""
    calls: dict[str, dict[str, int]] = {}
    seen: set[str] = set()
    hooks = chars = 0
    for record in (r for lines in files for r in records(lines)):
        if _is_hook(record):
            hooks += 1
            chars += len(str(record["attachment"].get("content") or ""))
        for use in _tool_uses(record):
            name, use_id = str(use.get("name") or ""), str(use.get("id"))
            if name.startswith("mcp__") and use_id not in seen:
                seen.add(use_id)
                _, server, tool = name.split("__", 2)
                calls.setdefault(server, {})[tool] = calls.get(server, {}).get(tool, 0) + 1
    return {"mcp_servers": _servers(stream_lines), "mcp_calls": calls, "hook_records": hooks, "hook_chars": chars}


def reconcile_task(series_dir: Path, ticket: str) -> dict[str, Any]:
    """One task: its client spend beside its transcripts, and its traces; written to `reconcile.json`."""
    task_dir = series_dir / ticket
    record = json.loads((task_dir / "run.json").read_text(encoding="utf-8"))
    calls = [c for c in record["calls"] if not c.get("pending")]
    sessions = list(dict.fromkeys(str(c["session_id"]) for c in calls if c.get("session_id")))
    archive = task_dir / f"transcripts-{calls[-1]['n']}.tgz" if calls else task_dir / "transcripts.tgz"
    files = session_files(archive, sessions)
    reading: dict[str, Any] = {"ticket": ticket, "session_ids": sessions, "archive": archive.name,
                               "client": record.get("spend") or {}}
    if not files:
        why = f"not measured: {archive.name} holds no transcript of session {', '.join(sessions) or '(none named)'}"
        reading |= {"transcripts": why, "traces": why}
    else:
        stream = [line for c in calls for line in _lines(task_dir / f"call-{c['n']}.ndjson")]
        counted = request_spend(files.values())
        reading |= {"transcripts": counted, "difference": difference(reading["client"], counted),
                    "subagent_files": sum("/subagents/" in name for name in files),
                    "traces": traces(stream, files.values())}
    (task_dir / "reconcile.json").write_text(json.dumps(reading, indent=2) + "\n", encoding="utf-8")
    return reading


def _lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines() if path.is_file() else []


def reconcile_series(series_dir: Path) -> dict[str, Any]:
    """Every task of the series that ran; one that did not is named."""
    series = load_series(series_dir)
    summary: dict[str, Any] = {}
    for ticket in series["tasks"]:
        if not (series_dir / ticket / "run.json").is_file():
            summary[ticket] = "not run"
            continue
        reading = reconcile_task(series_dir, ticket)
        summary[ticket] = {key: reading.get(key) for key in ("difference", "subagent_files", "traces")}
    return {"series": series["id"], "tasks": summary}
