"""A running review process names the code it loaded, not its files as they stand now (KR-46).

`worker_identity()` and `orchestrator_identity()` tell the knowledge-review queue which code failed a
request (`claim_review_queue.reopen_instrument_failures`). Each process loads its activities module
once. Read from the file at each call, an edit under a running process moved the identity of code that
had not changed: instrument failures were asked again of the old code, and the edit's real arrival —
the restart — then looked like no change at all.

Each half runs in a process of its own over a COPY of the service's package. The copy's file is edited
after the module is imported and before the identity is asked for the first time, so an identity read
at the call, and a snapshot taken lazily at the first call, both answer with the edited file and are
seen here. The expected identity is computed here, from the bytes the copy held before the process
started — not by the function under test.

The orchestrator's workflow module must still follow its file: the Temporal sandbox imports it again
for every run, so its file IS the code the next run executes.

What this does not see: the shared review module is the tree's own, not a copy, and is not edited —
that a snapshot does not follow its file is pinned on a module of the test's own in
``tests/unit/test_shared/test_code_identity.py``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import agent_job_worker
import ai_council_shared.knowledge_review as shared_review
import orchestrator_service
from ai_council_shared.code_identity import IDENTITY_CHARS

_EDIT = "\n# an edit made while the process runs\n"
_SHARED = "ai_council_shared.knowledge_review"
_WORKER_ACTIVITIES = "agent_job_worker.activities.knowledge_review"
_ORCHESTRATOR_ACTIVITIES = "orchestrator_service.activities.knowledge_review"
_ORCHESTRATOR_WORKFLOW = "orchestrator_service.workflows.knowledge_review"

_WORKER_SCRIPT = f"""
import json
from pathlib import Path
from agent_job_worker.activities import knowledge_review as review

loaded_from = Path(review.__file__)
loaded_from.write_text(loaded_from.read_text() + {_EDIT!r})
print(json.dumps({{"loaded_from": str(loaded_from), "identity": review.worker_identity()}}))
"""

_ORCHESTRATOR_SCRIPT = f"""
import json
from pathlib import Path
from orchestrator_service.activities import knowledge_review as review

loaded_from = Path(review.__file__)
workflow = loaded_from.parents[1] / "workflows" / "knowledge_review.py"
loaded_from.write_text(loaded_from.read_text() + {_EDIT!r})
after_the_activities_edit = review.orchestrator_identity()
workflow.write_text(workflow.read_text() + {_EDIT!r})
print(json.dumps({{
    "loaded_from": str(loaded_from),
    "after_the_activities_edit": after_the_activities_edit,
    "after_the_workflow_edit": review.orchestrator_identity(),
}}))
"""


def _copy_of(package: ModuleType, into: Path) -> Path:
    """A directory holding a copy of ``package``, to stand first on a process's import path."""
    root = into / "copy"
    shutil.copytree(
        next(iter(package.__path__)), root / package.__name__, ignore=shutil.ignore_patterns("__pycache__"),
    )
    return root


def _identity_of(sources: dict[str, bytes]) -> str:
    """The identity these sources must have: sha256 over ``name NUL source`` in the order of the names."""
    digest = hashlib.sha256()
    for name in sorted(sources):
        digest.update(name.encode() + b"\0" + sources[name])
    return digest.hexdigest()[:IDENTITY_CHARS]


def _said_by_a_process_over(root: Path, script: str) -> dict[str, str]:
    """What ``script`` printed last, run by a new interpreter that finds the copy under ``root`` first."""
    path = os.pathsep.join(p for p in (str(root), os.environ.get("PYTHONPATH", "")) if p)
    done = subprocess.run(  # noqa: S603 — this interpreter, a script written above
        [sys.executable, "-c", script], env={**os.environ, "PYTHONPATH": path},
        capture_output=True, text=True, timeout=180, check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_worker_names_the_review_code_it_loaded_whatever_its_file_holds_later(tmp_path: Path) -> None:
    root = _copy_of(agent_job_worker, tmp_path)
    activities = root / "agent_job_worker" / "activities" / "knowledge_review.py"
    loaded = {
        _WORKER_ACTIVITIES: activities.read_bytes(),
        _SHARED: Path(shared_review.__file__).read_bytes(),
    }

    said = _said_by_a_process_over(root, _WORKER_SCRIPT)

    assert Path(said["loaded_from"]) == activities, "the process imported the tree's module, not the copy"
    as_edited = _identity_of({**loaded, _WORKER_ACTIVITIES: activities.read_bytes()})
    assert as_edited != _identity_of(loaded), "the file was not edited under the process: nothing was asked"
    assert said["identity"] != as_edited, "the worker named its file as edited after it had loaded it"
    assert said["identity"] == _identity_of(loaded)


def test_the_orchestrator_names_the_activities_it_loaded_and_the_workflow_file_as_it_stands(
    tmp_path: Path,
) -> None:
    root = _copy_of(orchestrator_service, tmp_path)
    activities = root / "orchestrator_service" / "activities" / "knowledge_review.py"
    workflow = root / "orchestrator_service" / "workflows" / "knowledge_review.py"
    loaded = {
        _ORCHESTRATOR_ACTIVITIES: activities.read_bytes(),
        _ORCHESTRATOR_WORKFLOW: workflow.read_bytes(),
        _SHARED: Path(shared_review.__file__).read_bytes(),
    }

    said = _said_by_a_process_over(root, _ORCHESTRATOR_SCRIPT)

    assert Path(said["loaded_from"]) == activities, "the process imported the tree's module, not the copy"
    activities_as_edited = _identity_of({**loaded, _ORCHESTRATOR_ACTIVITIES: activities.read_bytes()})
    assert activities_as_edited != _identity_of(loaded), "the activities file was not edited under the process"
    assert said["after_the_activities_edit"] != activities_as_edited, (
        "the orchestrator named its activities file as edited after it had loaded it"
    )
    assert said["after_the_activities_edit"] == _identity_of(loaded)

    # The sandbox imports the workflow module again for every run: its edited file is the code that runs next.
    assert said["after_the_workflow_edit"] == _identity_of({**loaded, _ORCHESTRATOR_WORKFLOW: workflow.read_bytes()}), (
        "an edit of the workflow module, which every run imports again, did not reach the identity as it stands"
    )
    assert said["after_the_workflow_edit"] != said["after_the_activities_edit"]
