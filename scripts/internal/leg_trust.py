"""The second run of an agent's smoke leg: the agent once more, with no approval bypass (HK-D18).

Qwen Code, Gemini CLI, Antigravity and Grok Build ask before a call of an MCP tool and refuse it in a
run with no one to ask, so Council's install trusts Council's whole server in each of them (owner
decision HK-D18; measured: ``knowledge/note/531599b5af9049dab752c8886284c599``). Their legs' main run
still skips the agent's approval prompts: the agent's OWN tools — a shell command, a file write —
ask too, and the leg's other promises need them. That bypass would let Council's tools through as
well, so it cannot show the trust. This run can: the same agent, the same HOME, the same stand-in
model — whose request numbers run on, so the requests from ``first_request`` on are this run's —
and no bypass; its outputs go to ``<work>/trusted``. ``<agent>[council-trusted]`` passes only when
Council answered the model's call in this run.

What it does not do: hold the agent's own tools to anything; a refused shell command in this run is
the agent's protection working, not a failure.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

#: Arguments that make an agent skip its approval prompts (``--approval-mode yolo`` is a pair);
#: ``--allow-all-tools`` and ``--allow-all`` are GitHub Copilot CLI's; ``--auto`` and
#: ``--skip-permissions-unsafe`` are also Factory Droid's (``droid exec``); ``-y`` is CodeBuddy Code's short
#: ``--dangerously-skip-permissions``.
BYPASS = frozenset({"--yolo", "--auto", "--dangerously-skip-permissions", "--allow-all-tools", "--allow-all",
                    "--skip-permissions-unsafe", "-y"})
#: Where the run's outputs go under the leg's work directory, and its key in the evidence.
RUN = "trusted"


def without_bypass(argv: list[str]) -> list[str]:
    """``argv`` with every approval bypass taken out."""
    kept: list[str] = []
    for arg in argv:
        if arg in BYPASS or (arg == "yolo" and kept and kept[-1] == "--approval-mode"):
            if arg == "yolo":
                kept.pop()
            continue
        kept.append(arg)
    return kept


def rerun(work: Path, argv: list[str], run: Callable[[list[str], Path], int]) -> dict:
    """Run the agent once more — ``run(<argv with no bypass>, <work>/trusted)`` — and say where its
    requests start. The bypass is taken out here, so no leg can forget to."""
    where = work / RUN
    where.mkdir(parents=True, exist_ok=True)
    first = 1 + len(list((work / "model").glob("request-*.json")))
    return {"first_request": first, "rc": run(without_bypass(argv), where)}


def split(work: Path, evidence: dict) -> tuple[list[dict], list[dict] | None]:
    """The model requests under ``<work>/model``, by their numbers: the main run's, and this run's —
    ``None`` when the drive made no such run."""
    numbered = sorted((int(path.stem.split("-")[1]), path) for path in (work / "model").glob("request-*.json"))
    bodies = [(number, json.loads(path.read_text(encoding="utf-8", errors="replace") or "{}"))
              for number, path in numbered]
    run = evidence.get(RUN)
    if not isinstance(run, dict):
        return [body for _, body in bodies], None
    first = int(run["first_request"])
    return [body for n, body in bodies if n < first], [body for n, body in bodies if n >= first]


def verdict(found: list[dict] | None, answer: Callable[[list[dict]], str]) -> str:
    """``ok`` when Council answered the model's call in the run with no bypass, else why not."""
    if found is None:
        return "the leg made no run without the approval bypass, so Council's trust is not shown"
    if not found:
        return "the run without the approval bypass reached the model with no request"
    text = answer(found)
    if "<projects" in text:
        return "ok"
    return ("Council's list_projects did not answer the model in a run with no approval bypass — the "
            f"agent did not trust Council's server: {text[:200]!r}")
