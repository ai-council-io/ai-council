"""The product's road for a merge request opened from a fork, as an offline stub API answers it.

What the fork road (``scripts/internal/fork-mr-road.sh``, ADR-181 and ADR-184) asks of
Council once the project is analysed: a branch pass that mirrors the forks' heads onto their lines,
the project's branches, Review on a line (and the order it places for a line the graph does not
have yet), the line's review state with a person's request, a review run, and one tick of the MR
sweep. A leg's offline test loads this module into its stub API and hands it the FORGE's half —
which heads the pass brings in, and where a review clones from — so the road is the same on every
forge while the forge stays the forge's own code.

What it is not: the product. It is the shape of the product's answers, built by the gateway's own
schemas, over real git on the leg's clone. It does not run the orchestrator's pass or
review-service; a mode breaks it in exactly one place, and each mode is named after what the
product would then do:

    fork-base-lost            a pass that ends well and leaves no ``main``
    fork-line-unknown         Review cannot find a merge request's line the pass wrote
    fork-unread-unavailable   the state of a line no pass has read answers unavailable
    fork-request-not-kept     a refused press keeps no request (before ADR-184)
    fork-no-pending-order     Review on a line the graph lacks orders nothing
    fork-sweep-does-not-serve the MR sweep's tick serves no request
    fork-heads-only           the review clone fetches branch heads only, not the fork's head
    fork-tip-base             the review is measured from the base line's tip, not the fork point
    fork-builds-all           a pass builds every merge-request line, ordered or not
"""

from __future__ import annotations

import os
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import unquote

from ai_council_shared.merge_request_lines import merge_request_number
from api_gateway.routes.review import (
    CoverageSchema,
    ReviewRunHandleSchema,
    ReviewRunResponse,
    ReviewRunResultSchema,
    ReviewStateResponse,
)
from api_gateway.routes.review_activity import ReviewActivitySchema, ReviewRequestSchema

Answer = tuple[int, dict[str, Any]]

_GIT_ENV_OVERRIDES = {"GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_SYSTEM": "/dev/null", "GIT_TERMINAL_PROMPT": "0"}


@dataclass(frozen=True)
class Head:
    """A merge request's head the forge's half brought into the clone: its line, and where it is."""

    line: str
    number: int
    target_branch: str
    tip: str


class ForgeHalf(Protocol):
    """What the road needs from the forge it runs on."""

    async def mirror(self, project_id: str, clone: Path) -> list[Head]:
        """Bring the forks' heads into ``clone`` as the branch pass does; the heads it brought."""
        ...

    async def clone_url(self, project_id: str) -> str:
        """A URL git clones the project's repository from, credential included."""
        ...


def git(*args: str, cwd: Path | None = None, check: bool = True) -> str:
    done = subprocess.run(  # noqa: S603 — fixed argv
        ["git", *args], cwd=cwd, env={**os.environ, **_GIT_ENV_OVERRIDES},
        capture_output=True, text=True, check=check,
    )
    return done.stdout.strip()


@dataclass
class ForkRoad:
    """The stub API's half that answers the road; :meth:`answer` returns ``None`` for any other call."""

    mode: str
    forge: ForgeHalf
    clones: Path
    leg_token: str
    leg_user_id: str
    branches: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    demanded: set[tuple[str, str]] = field(default_factory=set)
    pending: set[tuple[str, str]] = field(default_factory=set)
    runs: dict[str, dict[str, Any]] = field(default_factory=dict)
    requests: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict)

    async def answer(self, method: str, path: str, body: dict[str, Any], token: str) -> Answer | None:
        parts = [p for p in path.split("/") if p]
        if method == "POST" and parts == ["__tick"]:
            await self._sweep_tick()
            return 200, {"ticked": True}
        if parts[:3] != ["api", "v1", "projects"] or len(parts) < 5:
            return None
        pid = parts[3]
        if method == "POST" and parts[4:] == ["branches", "sync"]:
            return await self._sync(pid, body)
        if method == "GET" and parts[4:] == ["branches"]:
            return 200, {"branches": self.branches.get(pid, [])}
        if method == "GET" and len(parts) == 6 and parts[4] == "review-runs":
            return self._run(parts[5])
        if len(parts) > 8 and parts[4] == "repos" and parts[6] == "branches":
            line = unquote("/".join(parts[7:-1]))
            if method == "POST" and parts[-1] == "review-branch":
                return await self._review_branch(pid, line, token)
            if method == "GET" and parts[-1] == "review-state":
                return self._review_state(pid, line)
        return None

    # --- the branch pass -----------------------------------------------------------------------

    async def _sync(self, pid: str, body: dict[str, Any]) -> Answer:
        # The first ask starts a run and is told it is still running; the follow ends it (ADR-168).
        run = str(body.get("follow_run_id") or "")
        if not run:
            return 200, {"still_running": True, "run_id": "pass-" + uuid.uuid4().hex[:8], "failed": False,
                         "failure": ""}
        try:
            await self._branch_pass(pid)
        except Exception as exc:  # noqa: BLE001 — the pass's failure is its answer, as the product's is
            return 200, {"still_running": False, "run_id": run, "failed": True, "failure": str(exc)[:300]}
        return 200, {"still_running": False, "run_id": run, "failed": False, "failure": ""}

    async def _branch_pass(self, pid: str) -> None:
        clone = self.clones / pid
        git("fetch", "-q", "origin", "+refs/heads/*:refs/remotes/origin/*", cwd=clone)
        base = git("rev-parse", "refs/remotes/origin/main", cwd=clone)
        rows: list[dict[str, Any]] = [] if self.mode == "fork-base-lost" else [_row("main", base, base_line=True)]
        for head in await self.forge.mirror(pid, clone):
            # An order placed before the line existed lands on it as the pass writes it.
            if (pid, head.line) in self.pending:
                self.pending.discard((pid, head.line))
                self.demanded.add((pid, head.line))
            built = (pid, head.line) in self.demanded or self.mode == "fork-builds-all"
            rows.append(_row(head.line, head.tip, parent=head.target_branch, number=head.number,
                             computed_from=head.tip if built else "", base_computed_from=base if built else ""))
        self.branches[pid] = rows

    # --- Review, its state, a person's request and the sweep (ADR-181, ADR-184) ------------------

    def _row(self, pid: str, line: str) -> dict[str, Any] | None:
        if self.mode == "fork-line-unknown" and merge_request_number(line) > 0:
            return None
        return {r["name"]: r for r in self.branches.get(pid, [])}.get(line)

    async def _review_branch(self, pid: str, line: str, token: str) -> Answer:
        row = self._row(pid, line)
        if row is None:
            ordered = (self.mode not in ("fork-no-pending-order", "fork-line-unknown")
                       and merge_request_number(line) > 0)
            if ordered:
                self.pending.add((pid, line))
            self._keep(pid, line, token)
            reason = (f"Council has not read merge request #{merge_request_number(line)} yet: its analysis has "
                      "been ordered" if ordered else f"the graph knows no branch {line}")
            return 200, ReviewRunHandleSchema(not_started="LINE_UNKNOWN", unavailable_reason=reason).model_dump()
        if not row["overlay"].get("computed_from"):
            self.demanded.add((pid, line))
            self._keep(pid, line, token)
            return 200, ReviewRunHandleSchema(
                not_started="LINE_NOT_ANALYSED", unavailable_reason="this line has not been analysed yet",
            ).model_dump()
        return 200, ReviewRunHandleSchema(run_id=await self._start_run(pid, row), state="RUNNING").model_dump()

    def _keep(self, pid: str, line: str, token: str) -> None:
        """ADR-184: a person's refused press is kept as their request — unless this product forgets."""
        if self.mode == "fork-request-not-kept":
            return
        by = self.leg_user_id if token == self.leg_token else "operator"
        self.requests[(pid, line)] = {"state": "open", "by": by, "run_id": ""}

    def _review_state(self, pid: str, line: str) -> Answer:
        known = line in {r["name"] for r in self.branches.get(pid, [])}
        unread_answered = self.mode != "fork-unread-unavailable" and merge_request_number(line) > 0
        asked = self.requests.get((pid, line))
        activity = ReviewActivitySchema(request=None if asked is None else ReviewRequestSchema(
            state=asked["state"], requested_by=asked["by"], run_id=asked["run_id"],
        ))
        if known or unread_answered:
            return 200, ReviewStateResponse(activity=activity).model_dump()
        return 200, ReviewStateResponse(unavailable_reason=(
            f"the graph knows no branch {line!r} in this repository, so whether it was reviewed cannot be "
            "answered"), activity=activity).model_dump()

    async def _sweep_tick(self) -> None:
        """One tick of the MR sweep serving the open requests — unless this product does not."""
        if self.mode == "fork-sweep-does-not-serve":
            return
        for (pid, line), asked in list(self.requests.items()):
            row = {r["name"]: r for r in self.branches.get(pid, [])}.get(line)
            if asked["state"] == "open" and row and row["overlay"].get("computed_from"):
                await self._start_run(pid, row)

    async def _start_run(self, pid: str, row: dict[str, Any]) -> str:
        run = "run-" + uuid.uuid4().hex[:8]
        self.runs[run] = {"answer": await self._review(pid, row), "reads": 0}
        # A run that starts closes the line's open request, whoever started it.
        asked = self.requests.get((pid, row["name"]))
        if asked and asked["state"] == "open":
            asked.update(state="dispatched", run_id=run)
        return run

    def _run(self, run: str) -> Answer:
        held = self.runs[run]
        held["reads"] += 1
        if held["reads"] == 1:
            return 200, ReviewRunResponse(state="RUNNING", run_id=run).model_dump()
        return 200, {**held["answer"], "run_id": run}

    async def _review(self, pid: str, row: dict[str, Any]) -> dict[str, Any]:
        """A review's own clone: the base line's heads, then the line's head fetched by its id."""
        material = self.clones / f"{pid}-review"
        shutil.rmtree(material, ignore_errors=True)
        git("clone", "-q", "--depth=5", "--branch=main", await self.forge.clone_url(pid), str(material))
        head = str(row["tip_sha"])
        if self.mode != "fork-heads-only":
            git("-c", "protocol.version=2", "fetch", "-q", "--depth=5", "origin", head, cwd=material, check=False)
        if not git("cat-file", "-t", head, cwd=material, check=False):
            return ReviewRunResponse(state="FAILED", failure_reason=(
                f"the review material could not be prepared: commit {head[:12]} is not reachable within 5 "
                "commits of the fetched heads")).model_dump()
        tip = git("rev-parse", "HEAD", cwd=material)
        base = tip if self.mode == "fork-tip-base" else git("merge-base", head, tip, cwd=material)
        files = [f for f in git("diff", "--name-only", base, head, cwd=material).splitlines() if f]
        coverage = CoverageSchema(selected=len(files), reused=0, checked=len(files), failed=0, waived=0,
                                  verdict="complete", reviewed_sha=head, reviewed_from_sha=base)
        return ReviewRunResponse(state="COMPLETED",
                                 result=ReviewRunResultSchema(coverage=coverage, stored=True)).model_dump()


def _row(  # noqa: PLR0913 — one row of graph-service's branch listing, keyword by keyword
    name: str, tip: str, *, base_line: bool = False, parent: str = "", number: int = 0,
    computed_from: str = "", base_computed_from: str = "",
) -> dict[str, Any]:
    """A row of the project's branch listing in graph-service's shape (``list_project_branches``)."""
    overlay = ({"computed_from": computed_from, "base_computed_from": base_computed_from, "reason": "",
                "stale": "false"} if computed_from or base_line else
               {"computed_from": "", "base_computed_from": "", "reason": "never_computed", "stale": "true"})
    return {"repo_id": "repo-1", "name": name, "status": "active", "parent": parent, "parent_inferred": False,
            "is_default": base_line, "is_base": base_line, "merge_request": number, "tip_sha": tip,
            "overlay": overlay}
