"""Response shape for the admin system-health page.

Every field the route computes is declared here. A key the producer returns and
a schema does not name is dropped silently by pydantic — this surface has two
that would be invisible if lost (`reachable`, `unreachable_reason`), and losing
them turns "we could not ask" into "nothing is wrong".
"""
from __future__ import annotations

from pydantic import BaseModel, Field


class AlertView(BaseModel):
    """One alert as Prometheus reports it, renamed for a reader."""

    name: str = Field(description="Alert rule name, e.g. ServiceDown.")
    severity: str = Field(description="critical / warning, from the rule's labels.")
    state: str = Field(description="firing or pending.")
    target: str = Field(description="The scrape job or instance the alert is about.")
    summary: str = Field(description="One line: what happened.")
    description: str = Field(description="What to do about it, from the rule.")
    active_since: str = Field(description="RFC3339 instant the alert became active.")
    labels: dict[str, str] = Field(
        default_factory=dict,
        description="Every label, so a reader can see what the summary omitted.",
    )


class SystemHealthResponse(BaseModel):
    """What the watchdog says, and whether it could be asked.

    `reachable` is load-bearing and is NOT derivable from `alerts`: an empty
    list means "nothing is firing" only when `reachable` is true. When it is
    false the list is empty because nobody answered, and a page that renders
    the two the same way reports health it never measured.
    """

    reachable: bool = Field(
        description="False means Prometheus did not answer — the lists below say NOTHING.",
    )
    unreachable_reason: str = Field(
        default="",
        description="Why it did not answer. Empty when reachable.",
    )
    alerts: list[AlertView] = Field(default_factory=list)
    targets_up: int = Field(
        default=0,
        description="Scrape targets answering. NOT the number of services in the stack.",
    )
    targets_down: int = Field(
        default=0,
        description="Scrape targets Prometheus knows about and cannot reach.",
    )


class HostProcessView(BaseModel):
    """One process on the Council host that spawns the claude CLI (RN-1.0).

    Facts read off Prometheus, nothing decided: the page says what they mean. A process whose
    scrape did not answer carries no counts — they went stale with the scrape, and numbers here
    would be the last ones it had, not what it does now.
    """

    process: str = Field(description="The scrape job: claude-bridge or agent-job-worker.")
    instance: str = Field(description="Where Prometheus reaches it on the host.")
    scrape_up: bool = Field(description="Prometheus' latest scrape of it answered.")
    calls: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Real claude calls since the process started, by how they ended "
            "(answered / error_result / account_limit / cli_failed). Empty when not scraped."
        ),
    )
    latest_call_outcome: str = Field(
        default="",
        description="How its most recent call ended. Empty: no call since it started — not measured.",
    )
    latest_call_at: str = Field(default="", description="RFC3339 instant of that call, or empty.")
    latest_answer_at: str = Field(
        default="", description="RFC3339 instant of its latest answered call, or empty.",
    )
    latest_failure_at: str = Field(
        default="", description="RFC3339 instant of its latest call that did not answer, or empty.",
    )
    latest_failure_outcome: str = Field(default="", description="How that failure ended, or empty.")
    latest_failure_reason: str = Field(default="", description="The words it ended with, or empty.")
    base_url: str = Field(
        default="",
        description=(
            "ANTHROPIC_BASE_URL of its latest answered call, without userinfo; "
            "empty: Anthropic itself or no answer yet."
        ),
    )
    answered_by: str = Field(
        default="",
        description=(
            "The model the address said answered (message.model); "
            "empty when the process does not report it."
        ),
    )


class ConnectionCheckResponse(BaseModel):
    """What one «Check now» saw through the host worker's claude (RN-1.0). Facts, nothing decided."""

    verdict: str = Field(description="answered | not_answered | account_limit.")
    reason: str = Field(default="", description="The words that ended a run no model answered.")
    answered_by: list[str] = Field(
        default_factory=list, description="The models the address said answered (message.model).",
    )
    base_url: str = Field(
        default="",
        description="ANTHROPIC_BASE_URL the CLI was given, without userinfo; empty: Anthropic itself.",
    )
    cli_version: str = Field(default="", description="What `claude --version` printed, or empty.")
    cli_version_problem: str = Field(
        default="", description="Why the version could not be read; empty when it was.",
    )
    seconds: float = Field(default=0.0, description="How long the model call took.")
    process: str = Field(default="", description="The host process whose claude was asked.")


class HostProcessesResponse(BaseModel):
    """The host processes Prometheus scrapes, and whether it could be asked."""

    reachable: bool = Field(
        description="False means Prometheus did not answer — the list below says NOTHING.",
    )
    unreachable_reason: str = Field(default="", description="Why it did not answer. Empty when reachable.")
    processes: list[HostProcessView] = Field(default_factory=list)


class ForgeDestinationView(BaseModel):
    provider: str
    role: str
    host: str
    verdict: str
    refused_ip: str


class ForgePreflightResponse(BaseModel):
    checked_at: str
    complete: bool
    issues: list[str]
    checks: list[ForgeDestinationView]
