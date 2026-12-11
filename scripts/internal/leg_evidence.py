"""The one place an agent leg's drive writes its evidence, with the run's identifiers already neutral.

A drive leaves the run in ``<work>``: ``evidence.json`` and the logs beside it, the stand-in model's
requests under ``model/``, the second run's outputs under ``trusted/`` (``leg_trust``). A person copies
part of that into ``tests/unit/test_release_gate/<leg>_evidence/`` as the leg's fixture, and a real
agent names its sessions, turns and messages with ids that must not reach the open tree. ``record``
writes ``evidence.json`` and then replaces every such id in those files, one pass over all of them, so
a value that was equal in two files stays equal and the judge reads the same relations it would have.

What it does not touch: the agent's sandbox beside the evidence (``home/``, ``cwd/``, ``tree/``,
``tmp/``) — a file copied from there into a fixture still carries the run's ids, and only the open
tree's gate on recordings names it then. What it does not see is what ``neutral_recording`` does not.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import leg_trust
from neutral_recording import Neutralizer

#: The directories under ``<work>`` that hold evidence besides its top level.
EVIDENCE_DIRS = ("model", leg_trust.RUN)


def evidence_files(work: Path) -> list[Path]:
    """The files of ``<work>`` a fixture is copied from: its top level, ``model/`` and ``trusted/``."""
    places = (work, *(work / name for name in EVIDENCE_DIRS))
    return sorted(path for place in places if place.is_dir() for path in place.iterdir() if path.is_file())


def record(work: Path, evidence: dict) -> None:
    """Write ``<work>/evidence.json`` and leave every evidence file with no identifier of the run."""
    (work / "evidence.json").write_text(json.dumps(evidence), encoding="utf-8")
    # The leg's shell sends this process's output to <work>/drive.log: flush it so what was printed is
    # in the file and neutralized too. A replacement keeps the length, so the stream's offset stays right.
    sys.stdout.flush()
    sys.stderr.flush()
    # surrogateescape: a request or a log may hold bytes that are not UTF-8; they go back unchanged.
    texts = {path: path.read_text(encoding="utf-8", errors="surrogateescape") for path in evidence_files(work)}
    neutralizer = Neutralizer(texts.values())
    for path, text in texts.items():
        rewritten = neutralizer.rewrite(text)
        if rewritten != text:
            path.write_text(rewritten, encoding="utf-8", errors="surrogateescape")
