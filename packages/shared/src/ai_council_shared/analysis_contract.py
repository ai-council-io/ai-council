"""What the orchestrator sends to analysis-worker, as objects rather than argument lists.

The orchestrator schedules analysis-worker's activities BY NAME, on purpose: importing the
worker's modules would drag its dependencies into the orchestrator image, and a cross-service
Python import is green in the monorepo venv and absent in the container (audit AF-60). Since
the orchestrator cannot see the signature, the wire format is whatever both sides happen to
believe — and with a flat positional ``args=[...]`` list, adding a parameter changes that
format silently on one side.

That is not a hypothetical. Observed live on 2026-08-19, orchestrator rebuilt and worker not:

    run_branch_overlay_analysis() takes from 8 to 9 positional arguments but 11 were given

which names neither the worker, nor the version gap, nor what to do about it. The same class
had already been paid for twice on the scan queue, and the conclusion drawn there applies
verbatim here: *a rule that has to be remembered on every future parameter is not a fix.*

So the arguments travel as ONE object. Adding a field with a default is then a
backward-compatible change: an older worker unpacks the dataclass it knows and ignores what
it does not, instead of failing on arity. What that buys is bounded and worth stating —
Temporal's JSON converter **silently ignores unknown fields**, so a stale worker drops a new
field without a word and produces a WRONG answer rather than a failed one. That is why every
input carries ``contract_version`` and the worker refuses anything newer than it can honour,
which is the one thing arity used to do for free.

## The version, and when to bump it

``ANALYSIS_CONTRACT_VERSION`` is one number for the whole queue, not one per activity: a
single worker image (``analysis_worker.main``) registers every activity here, so the version
is a property of the BUILD. Seven independent numbers would only ever move together.

Bump it when a worker built against an older version could no longer do its job CORRECTLY —
a new field it must honour, or a changed meaning for an existing one. Adding a field with a
default that older behaviour already matches does not need a bump.

## Why no preflight probe

The scan queue has one (``describe_scan_worker``), because its worker is a hand-deployed
Windows box that can be ABSENT, and an absent worker leaves the activity sitting in
``Scheduled`` for hours. This queue is different by declaration: ``analysis-worker`` ships in
the same compose stack, and ``workflows/out_of_band.py`` states the policy for in-stack queues
— a workflow that patiently resumes beats one that fails an analysis over a ten-second
rolling restart. A worker that is present but too old fails in milliseconds, because it is
polling. A probe per call would add a round trip to every one of the ~160 overlay recomputes
an hourly sweep can order, and a Temporal command that has to be patch-gated, to buy a verdict
this queue has already said it does not want.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

#: Task queue every activity in this module is dispatched to. Declared here rather than
#: spelled out per workflow: six modules held the same literal, and `sync_branches.py`'s
#: comment already conceded that it was copying it.
ANALYSIS_WORKER_QUEUE = "ai-council-analysis"

#: What both sides speak. See "The version, and when to bump it" above.
#:
#: 1 — first structured payload; carries everything the seven positional argument lists did.
#: 1 -> 2, 2026-09-02: ``TaskSnapshotAnalysisInput.repo_segment`` (D2). A worker built against
#: 1 ignores it silently — Temporal's JSON converter drops unknown fields — and produces an
#: overlay whose paths are one segment short of the base graph. That is the WRONG-answer case
#: this number exists for, not the "older behaviour already matches" case that needs no bump.
#: 2 -> 3, 2026-12-03: ``BranchOverlayInput.paths_file``. A worker built against 2 would drop it
#: and read the empty ``keep`` in the payload — then prune the whole overlay away.
ANALYSIS_CONTRACT_VERSION = 3

#: Said to whoever reads the failure, not to whoever wrote the code. A version mismatch on
#: this queue means one half of the stack was rebuilt and the other was not.
#:
#: **Two worlds, and the refusal cannot tell which one it is in.** A worker container built
#: with `docker-compose.override.yml` mounts `packages/shared/src` from the tree, so its code
#: on disk is already current and only the PROCESS is old — a restart is then the whole fix.
#: A container created without the override runs what was baked, and no restart can help it.
#: Measured 2026-09-02 on one stand carrying both shapes at once: `analysis-worker` had the
#: mounts, `temporal` did not, because they were created by different commands.
#:
#: So the remedy that is correct in BOTH worlds leads, and the cheaper one follows WITH the
#: condition that makes it correct — never the other way round. An operator sent to restart a
#: container with no mount watches the same failure return and learns to distrust the message;
#: one sent to rebuild a mounted container pays a few minutes and is right.
#:
#: Which world you are in is a question for the CONTAINER, not for this process — it cannot
#: see its own labels:
#:     docker inspect <ctr> --format '{{index .Config.Labels "com.docker.compose.project.config_files"}}'
WORKER_UPDATE_HINT = (
    "rebuild and recreate the analysis worker so both halves speak the same contract: "
    "docker compose -f infrastructure/docker-compose.yml up -d --build analysis-worker. "
    "A restart alone is enough ONLY if that container was created with "
    "docker-compose.override.yml and therefore mounts the source tree — check with "
    "docker inspect, do not assume it"
)


@dataclass
class LayeredAnalysisInput:
    """Input for ``run_full_analysis`` / ``run_hot_analysis`` / ``run_batch_analysis``.

    One dataclass for all three modes, not three. The only difference between the argument
    lists was that hot and batch did not take ``layers``, because each hard-codes its own
    layer set (ADR-027) — the field is simply not read there, exactly as ``vectorize``
    already documents itself as "the parameter exists so the orchestrator dispatches a
    uniform argument shape across modes".

    Collapsing them also removes a real divergence: ``run_full_analysis`` had TWO call sites
    with different arities (seven positional from the analysis pipeline, six from the
    outcome evaluator), and nothing could see that they disagreed.
    """

    project_path: str = ""
    project_id: str = ""
    languages: list[str] = field(default_factory=list)
    #: Honoured by ``run_full_analysis`` only; ``None`` there means every layer.
    layers: list[str] | None = None
    job_id: str | None = None
    #: Present = incremental run. Its ABSENCE is what lets a run conclude an edge is gone.
    changed_files: list[str] | None = None
    vectorize: bool = True
    contract_version: int = ANALYSIS_CONTRACT_VERSION


@dataclass
class TaskSnapshotAnalysisInput:
    """Input for ``run_task_snapshot_analysis`` — the task-local quality report."""

    snapshot_path: str = ""
    project_id: str = ""
    languages: list[str] | None = None
    generated_at: str = ""
    task_id: str = ""
    #: Added behind a patch gate after the activity shipped — the growth this contract exists
    #: to make survivable.
    changed_paths: list[str] | None = None
    #: The repository segment the SNAPSHOT is missing, or "" when it already carries one (D2).
    #: On a container stand the agent prefixes both the tar's arcnames and the diff's paths, so
    #: nothing is owed; on a legacy stand (one repository, so the stand IS the repository) the
    #: tar is flat while the base graph carries the segment, and the worker extracts under this
    #: name so the overlay lands on the project's coordinates. Honouring it is not optional —
    #: an older worker that drops it writes an overlay one segment short of everything that
    #: reads it, which is why the version below moved with it.
    repo_segment: str = ""
    contract_version: int = ANALYSIS_CONTRACT_VERSION


@dataclass
class BranchOverlayInput:
    """Input for ``run_branch_overlay_analysis`` — the activity AF-205 was observed on.

    It grew from nine parameters to eleven in one commit (``base_sha`` / ``base_branch``,
    audit AF-66), which is the deploy-skew error quoted in the module docstring.
    """

    tree_path: str = ""
    project_id: str = ""
    overlay_id: str = ""
    repo_id: str = ""
    branch: str = ""
    tip_sha: str = ""
    rescan: list[str] = field(default_factory=list)
    keep: list[str] = field(default_factory=list)
    languages: list[str] | None = None
    #: The base the overlay is a difference FROM. Empty means "not known", not "no base".
    base_sha: str = ""
    base_branch: str = ""
    #: Where ``keep`` and ``rescan`` are, on the shared clones volume (:func:`write_overlay_paths`).
    #: When set, the two lists above are empty and the file is the only source: a branch's
    #: difference from its base grows without bound, and a payload carrying it hit Temporal's
    #: size wall. Empty means the lists are in the payload, as a plan recorded before
    #: contract 3 still sends them.
    paths_file: str = ""
    contract_version: int = ANALYSIS_CONTRACT_VERSION


#: The paths file sits beside the branch's export directory, named after it with this suffix.
OVERLAY_PATHS_SUFFIX = ".paths.json"


@dataclass
class OverlayPaths:
    """A branch overlay's two path lists — see ``BranchOverlayInput.paths_file``."""

    keep: list[str] = field(default_factory=list)
    rescan: list[str] = field(default_factory=list)


def write_overlay_paths(path: Path, *, keep: list[str], rescan: list[str]) -> None:
    """Write the lists for the worker to read; whole or not at all (temporary file, then rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.write_text(json.dumps({"keep": keep, "rescan": rescan}), encoding="utf-8")
    partial.replace(path)


def read_overlay_paths(path: Path) -> OverlayPaths:
    """The lists :func:`write_overlay_paths` wrote. A missing file raises: it is never "nothing"."""
    data = json.loads(path.read_text(encoding="utf-8"))
    return OverlayPaths(keep=list(data["keep"]), rescan=list(data["rescan"]))


@dataclass
class ExternalSourceSelectionInput:
    """Input for ``get_enabled_external_sources`` — which scanners to run, if any."""

    project_id: str = ""
    project_path: str = ""
    repo_dirs: list[str] = field(default_factory=list)
    contract_version: int = ANALYSIS_CONTRACT_VERSION


@dataclass
class ExternalAnalysisInput:
    """Input for ``run_external_analysis`` — pull one source's findings into the graph.

    ``project_key`` is the scanner's name for the project. The orchestrator used to call the
    same value ``unit_key`` on the way in and read it out of a dict under ``project_key``; a
    named field forces one of the two names to win, and the scanner's own name wins.
    """

    project_id: str = ""
    source_id: str = ""
    project_key: str = ""
    path_prefix: str = ""
    known_units: list[str] | None = None
    contract_version: int = ANALYSIS_CONTRACT_VERSION


@dataclass
class VectorizeProjectInput:
    """Input for ``vectorize_project`` — embed one project's merged graph.

    One field, and it sent that field as a bare ``str`` until AF-254. One argument, so the
    arity gate passed it justly; a string has nowhere to carry a version, so the check every
    other activity on this queue makes could not be made here.
    """

    project_id: str = ""
    contract_version: int = ANALYSIS_CONTRACT_VERSION
