"""What a computer tells Council about its hooks install, and how Council shows it back (HK-D11)."""

from __future__ import annotations

from pydantic import BaseModel, Field

#: A computer names a handful of agents and problems; the same bound state-service holds.
MAX_LISTED = 64


class HookMachineFunctionBody(BaseModel):
    """One of Council's functions in one agent, as the computer's hook program judged it (HK-7.11)."""

    id: str = Field(max_length=64)
    name: str = Field(default="", max_length=128)
    what: str = Field(default="", max_length=512)
    #: works, partly, absent, not-yet, unchecked — see ``HookMachineFunction`` in state.proto.
    state: str = Field(default="", max_length=32)
    why: list[str] = Field(default_factory=list, max_length=MAX_LISTED)


class HookMachineFunctionView(BaseModel):
    """A function as stored: the request's bounds are not repeated, so an older row still reads."""

    id: str
    name: str
    what: str
    state: str
    why: list[str]


class HookMachineAgentBody(BaseModel):
    id: str = Field(max_length=64)
    name: str = Field(default="", max_length=128)
    installed: list[str] = Field(default_factory=list, max_length=8)
    #: "<level>: <why>" for each level Council did not put in, and "<hook> hook: <why>" for each hook of
    #: the program the agent cannot run — levels and hooks together, so the bound is the report's own.
    missing: list[str] = Field(default_factory=list, max_length=MAX_LISTED)
    #: "<level>: <why>" for each level Council put in that was never checked in a live agent (HK-D14):
    #: installed, so never among `missing`.
    not_checked_live: list[str] = Field(default_factory=list, max_length=8)
    #: How much of each of Council's functions works there; absent from an install older than it.
    functions: list[HookMachineFunctionBody] = Field(default_factory=list, max_length=16)


class HookMachineAgentView(BaseModel):
    """An agent as stored: the bounds are the request's, so a row written under older ones still reads."""

    id: str
    name: str
    installed: list[str]
    missing: list[str]
    not_checked_live: list[str]
    functions: list[HookMachineFunctionView]


class HookMachineReportBody(BaseModel):
    platform: str = Field(default="", max_length=128)
    os_name: str = Field(default="", max_length=256)
    #: The installer's verdict on the hook program: its platform, or "unavailable: <why>".
    program: str = Field(default="", max_length=2000)
    self_update: str = Field(default="", max_length=2000)
    #: What does not fully work, one sentence each, as the computer's hook says it to a person.
    problems: list[str] = Field(default_factory=list, max_length=MAX_LISTED)
    agents: list[HookMachineAgentBody] = Field(default_factory=list, max_length=MAX_LISTED)
    council_version: str = Field(default="", max_length=64)
    #: When the build of the hook program that computed this report was made, ISO-8601 UTC (HK-7.50).
    built_at: str = Field(default="", max_length=64)
    #: The checkout the hooks are linked to, or empty when the install came from an archive.
    working_copy: str = Field(default="", max_length=64)
    #: That checkout has moved since that build: what the report says is an older program's verdict.
    program_stale: bool = False


class HookMachineResponse(BaseModel):
    machine_id: str
    platform: str
    os_name: str
    program: str
    self_update: str
    problems: list[str]
    agents: list[HookMachineAgentView]
    council_version: str
    built_at: str
    working_copy: str
    program_stale: bool
    #: Whether the computer reported something that does not fully work: its problems, not a
    #: second copy of the rule that found them.
    fully_working: bool
    owner_id: str
    owner_name: str
    owner_email: str
    first_seen_at: str | None
    reported_at: str | None
    #: No report for longer than ``silent_after_hours``: the row is that old, and says nothing of now.
    silent: bool
    silent_after_hours: int


class HookMachineListResponse(BaseModel):
    machines: list[HookMachineResponse]


class HookMachineReportedResponse(BaseModel):
    machine: HookMachineResponse
    first_report: bool
