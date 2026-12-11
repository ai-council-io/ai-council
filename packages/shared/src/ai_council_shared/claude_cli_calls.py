"""How a host process's real `claude` calls ended — the passive half of RN-1.0.

The Council host runs two processes that spawn the CLI: ``claude-bridge`` (the AI chat) and
``agent-job-worker`` (host jobs: review, distillation, ingest, branch names). Each records here
how every call it made ended, and Prometheus scrapes both, so System health can say whether the
model answers through each of them without spending a single call of its own.

The outcomes, chosen by who has to act on them:

* ``answered`` — the model replied (the stream carried its message).
* ``error_result`` — the CLI ended on an error result and gave its words. Usually they are the
  address's own refusal (a wrong model id, an expired token, a proxy that is down behind a live
  port); the meter does not judge whose words they are, it carries them.
* ``account_limit`` — the account behind the address is at its limit; it lifts by itself.
* ``cli_failed`` — the CLI ended before the model said anything: it could not start, could not
  connect, or died.

**What this does not see — read before relying on it.**

* Only calls that HAPPENED. A process that made no call reports nothing, and the reader must
  show that as "not measured", never as zero failures.
* A refusal written by the model itself (``claude_bridge.llm_output``) is an answer here: the
  address worked.
* The CLI version and the checks a person asks for by button belong to the connection check
  (RN-1.3), not to this meter.

The series are labelled by ``process``: an importer that never meters publishes nothing — the
lesson of `knowledge/decision/49cc77f054834cd0a58da294dffedcc5`, where an unlabelled gauge in
this package read 0 from every service and raised ten false alarms.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Sequence
from urllib.parse import urlsplit, urlunsplit

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Gauge,
    generate_latest,
    start_http_server,
)

#: Every way a call can end, in the order a person reads them.
OUTCOMES: tuple[str, ...] = ("answered", "error_result", "account_limit", "cli_failed")

#: A reason longer than this is cut: it travels as a label value, and the screen shows a line.
_REASON_CHARS = 300


class ClaudeCliSeries:
    """The four series, bound to one registry (tests use a registry of their own)."""

    def __init__(self, registry: CollectorRegistry) -> None:
        self.calls = Counter(
            "claude_cli_calls_total",
            "Real claude CLI calls this process made, by how they ended",
            ["process", "outcome"],
            registry=registry,
        )
        self.last_call = Gauge(
            "claude_cli_last_call_timestamp_seconds",
            "When this process last made a claude CLI call that ended this way",
            ["process", "outcome"],
            registry=registry,
        )
        self.last_failure = Gauge(
            "claude_cli_last_failure",
            "The latest claude CLI call of this process that did not reach an answer, with its reason",
            ["process", "outcome", "reason"],
            registry=registry,
        )
        self.last_answer = Gauge(
            "claude_cli_last_answer",
            "Where this process's latest answered claude CLI call went and which model said it answered",
            ["process", "base_url", "answered_by"],
            registry=registry,
        )


_default: ClaudeCliSeries | None = None


def default_series() -> ClaudeCliSeries:
    """The series on the process registry — made once, by the first meter that needs them."""
    global _default
    if _default is None:
        _default = ClaudeCliSeries(REGISTRY)
    return _default


class ClaudeCallMeter:
    """Records one process's calls. Make one per process, at start."""

    def __init__(
        self,
        process: str,
        *,
        series: ClaudeCliSeries | None = None,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._process = process
        self._series = series or default_series()
        self._clock = clock
        self._failure_labels: tuple[str, str, str] | None = None
        self._answer_labels: tuple[str, str, str] | None = None
        for outcome in OUTCOMES:
            # Born at 0, so the first increment is an increase Prometheus can see.
            self._series.calls.labels(process, outcome)

    def record(
        self,
        outcome: str,
        *,
        reason: str = "",
        answered_by: Sequence[str] = (),
        base_url: str = "",
    ) -> None:
        """Count one call that ended with ``outcome``."""
        if outcome not in OUTCOMES:
            msg = f"unknown claude call outcome {outcome!r}; known: {', '.join(OUTCOMES)}"
            raise ValueError(msg)
        self._series.calls.labels(self._process, outcome).inc()
        self._series.last_call.labels(self._process, outcome).set(self._clock())
        if outcome == "answered":
            self._show_answer(", ".join(answered_by), shown_address(base_url))
        else:
            self._show_failure(outcome, _one_line(reason))

    def _show_answer(self, answered_by: str, base_url: str) -> None:
        labels = (self._process, base_url, answered_by)
        if self._answer_labels is not None and self._answer_labels != labels:
            self._series.last_answer.remove(*self._answer_labels)
        self._series.last_answer.labels(*labels).set(1)
        self._answer_labels = labels

    def _show_failure(self, outcome: str, reason: str) -> None:
        labels = (self._process, outcome, reason)
        if self._failure_labels is not None and self._failure_labels != labels:
            self._series.last_failure.remove(*self._failure_labels)
        self._series.last_failure.labels(*labels).set(self._clock())
        self._failure_labels = labels


def serve_metrics(host: str, port: int) -> None:
    """Answer ``GET /metrics`` on ``host:port`` from a thread of this process.

    For a process with no HTTP server of its own (agent-job-worker): the stack's Prometheus
    reaches the Council host as ``host.docker.internal`` and scrapes it here.
    """
    start_http_server(port, addr=host)


def exposition() -> tuple[bytes, str]:
    """This process's metrics and their content type, for a process that answers HTTP itself."""
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST


def shown_address(base_url: str) -> str:
    """``ANTHROPIC_BASE_URL`` as a screen may show it: no userinfo, no query, no fragment.

    "" stays "" — the CLI then goes to Anthropic itself. A value that is not a URL is shown
    as written: it is what the CLI was given, and hiding it would hide the misconfiguration.
    """
    raw = base_url.strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    if not parts.scheme or not parts.hostname:
        return raw
    host = parts.hostname
    if parts.port is not None:
        host = f"{host}:{parts.port}"
    return urlunsplit((parts.scheme, host, parts.path, "", ""))


def _one_line(reason: str) -> str:
    flat = " ".join(reason.split())
    if len(flat) <= _REASON_CHARS:
        return flat
    return flat[: _REASON_CHARS - 1] + "…"


__all__ = [
    "OUTCOMES",
    "ClaudeCallMeter",
    "ClaudeCliSeries",
    "default_series",
    "exposition",
    "serve_metrics",
    "shown_address",
]
