"""The accepted result of a task moved into its bench copy, and Council's analysis of it (owner decision 2026-10-29).

A series of tasks is one line of development: task 2 starts from the accepted result of task 1. Between tasks
that result reaches Council the way a merge reaches a team's Council — the commit lands on the analysed branch,
and the files it changed are analysed (plan `knowledge/decision/b25eac15b5624adaaa0afabaaffae2d9`). Inside a
task Council knows only what was moved here before it.

`advance`, in order:

1. refuses a project this tool did not mark, and a copy without a tree of its own (`own_tree`);
2. fetches the VM's bundle into the tree. The commit must descend from the tree's head, and so from the one
   Council analysed: a result that rewrites what Council knows is refused before anything moves;
3. fast-forwards the tree's branch, and sends every file between the analysed commit and this one to
   `StartAnalysis` as `changed_files` — the road the hooks' session batch takes. Each path goes under its
   repository's name (`<repo>/<path>`, the form the analysis root and the graph's file paths take), a deleted
   one too: a path the analysis cannot find on disk is still the key to the nodes it must drop;
4. follows the job to its end. Only a COMPLETED job moves the analysed commit (`.git/kc-bench-analysed`); a
   failed or unfinished one leaves it where it was, and the next `advance` asks for the same files again
   rather than call them known.

What it cannot see: whether the analysis read the new head. The job records the commit it checked out for some
runs (`commits_json`, ADR-203) and not for others. A recorded commit other than this one is not taken as
knowing it; an unrecorded one is reported as `analysed_head: null`. The tree stands at the commit before the
analysis is asked for, and nothing else writes to it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ai_council_proto.ai_council.orchestrator.v1 import StartAnalysisRequest
from ai_council_proto.ai_council.state.v1 import AnalysisJob, GetJobRequest, JobStatus, Project

from ai_council_eval.dev_bench import own_tree
from ai_council_eval.dev_bench.own_tree import OwnTree, ProjectsDir
from ai_council_eval.dev_bench.project_copy import (
    CopyRefusedError,
    Polling,
    Stubs,
    copy_mark,
    read_project,
    refuse_unmarked,
    retried_call,
)

_TERMINAL = frozenset({JobStatus.COMPLETED, JobStatus.FAILED, JobStatus.CANCELLED})
#: An incremental analysis of keycloak is minutes, a full one ~31 min; two hours is a bound, not an estimate.
ANALYSIS_POLLING = Polling(wait_s=7_200.0, poll_s=15.0)


@dataclass(frozen=True)
class Accepted:
    """An accepted result: the commit, and the bundle from the VM that carries it."""

    bundle: Path
    commit: str


def status_name(status: int) -> str:
    """`COMPLETED`, `FAILED`, …; a value this client's enum does not know is named by its number."""
    return JobStatus(status).name or f"status {int(status)}"


@dataclass
class AdvanceReport:
    project_id: str
    tree: str
    analysed_before: str
    commit: str
    changed_files: list[str] = field(default_factory=list)
    job_id: str = ""
    status: str = ""
    error: str = ""
    analysed_head: str | None = None

    @property
    def asked(self) -> bool:
        """Whether this commit was new to Council."""
        return self.analysed_before != self.commit

    @property
    def known(self) -> bool:
        """Whether the copy's graph now describes `commit`: nothing new, nothing changed, or a COMPLETED
        analysis that did not record checking out another commit."""
        if not self.asked or not self.changed_files:
            return True
        return self.status == "COMPLETED" and self.analysed_head in (None, self.commit)


def _tree_of(projects: ProjectsDir, project: Project) -> tuple[OwnTree, str]:
    """The copy's tree and the name of the repository it is the tree of."""
    refuse_unmarked(project, "advanced")
    tree = own_tree.held_tree(projects, copy_mark(project))
    if tree is None:
        msg = (f"{project.name} ({project.id}) has no tree of its own: it analyses its source's frozen tree; "
               "make the copy with --tree to take accepted results")
        raise CopyRefusedError(msg)
    if not tree.path.is_dir():
        msg = f"the tree of {project.name} ({project.id}), {tree.path}, is gone"
        raise CopyRefusedError(msg)
    repos = [r.name for r in project.repositories if r.local_path == tree.local_path]
    if len(repos) != 1:
        msg = f"{project.name} has {len(repos)} repositories at {tree.local_path}; its tree belongs to one"
        raise CopyRefusedError(msg)
    return tree, repos[0]


async def follow_job(state: Any, job_id: str, polling: Polling) -> AnalysisJob:  # noqa: ANN401 — a betterproto stub
    waited = 0.0
    while (job := (await retried_call(state.get_job, GetJobRequest(id=job_id))).job).status not in _TERMINAL:
        if waited >= polling.wait_s:
            msg = (f"analysis job {job_id} is still {status_name(job.status)} after {polling.wait_s:.0f} s; it "
                   "goes on, follow it on the copy's analysis page. The analysed commit was not moved: advance "
                   "again once it ends and the same files are asked for")
            raise CopyRefusedError(msg)
        await polling.sleep(polling.poll_s)
        waited += polling.poll_s
    return job


def checked_out(job: AnalysisJob, repo: str) -> str | None:
    """The commit the job recorded checking `repo` out at, None when it recorded none."""
    commits = json.loads(job.commits_json) if job.commits_json else {}
    return (commits.get(repo) or {}).get("sha") or None


async def _analyse(stubs: Stubs, project: Project, repo: str, report: AdvanceReport, polling: Polling) -> None:
    # Not retried: a second StartAnalysis is a second job, and a lost answer is no proof the first did not start.
    started = await stubs.orchestrator.start_analysis(StartAnalysisRequest(
        project_id=project.id, changed_files=[f"{repo}/{p}" for p in report.changed_files],
        user_id=project.owner_id))
    report.job_id = started.job_id
    job = await follow_job(stubs.state, started.job_id, polling)
    report.status, report.error = status_name(job.status), job.error_message
    report.analysed_head = checked_out(job, repo)


async def advance(stubs: Stubs, projects: ProjectsDir, project_id: str, result: Accepted,
                  polling: Polling = ANALYSIS_POLLING) -> AdvanceReport:
    """Move the copy's tree to an accepted commit, and have Council analyse what it changed."""
    project = await read_project(stubs.state, project_id)
    tree, repo = _tree_of(projects, project)
    known = own_tree.analysed(tree)
    target = await own_tree.take_bundle(tree.path, result.bundle, result.commit)
    # The tree's head descends from the analysed commit by construction, so a target that descends from the
    # head descends from it too: `move_to`'s check is the one that refuses a result rewriting what Council knows.
    await own_tree.move_to(tree, target)
    report = AdvanceReport(project.id, str(tree.path), known, target)
    if report.asked:
        report.changed_files = await own_tree.changed_paths(tree, known, target)
    if report.changed_files:
        await _analyse(stubs, project, repo, report, polling)
    if report.known:
        own_tree.record_analysed(tree, target)
    return report
