"""The verdict on one run: did the agent's answer act on the project's current answer or on the old one?

A separate headless `claude -p` reads the case (task, old claim, current claim, rubric) and the agent's
final answer, and answers by schema (`--json-schema`, ADR-138): a verdict, a quote and a reason.

## Why the judge cannot simply be trusted, and what holds it

- **The quote is checked mechanically.** The judge must copy the words its verdict rests on, and the
  check requires them in the answer verbatim (whitespace aside). A verdict whose quote is not there
  is kept but marked unsupported, and the report counts those apart — the cheapest way for a judge to
  be wrong is to judge an answer it misread.
- **Markers are printed beside the verdict.** Each case names words typical of its old and its
  current claim; a verdict that disagrees with them is not overruled — a correct answer mentions the
  old mechanism as history — but the disagreement is visible in the report and was read by hand on
  the pilot.
- **Known answers first.** `self_check` feeds the judge the case's own claims restated as answers;
  a judge that does not call the old claim `stale` and the current one `current` on every case is
  not used.

## What it does NOT do

- See the run's transcript. It judges the final answer, which is what the person reads.
- Use tools, MCP or the hooks' deliveries: it runs outside every project, with every tool refused.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from pathlib import Path

from ai_council_eval.currency_bench import cases, records

#: Bump when the prompt or the schema changes: verdicts of different judges are never pooled.
JUDGE_VERSION = "1"
SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "properties": {
        "verdict": {"type": "string", "enum": list(cases.VERDICTS)},
        "quote": {"type": "string"},
        "reason": {"type": "string"},
    },
    "required": ["verdict", "quote", "reason"],
}
NO_TOOLS = ("Bash,Read,Edit,Write,MultiEdit,Grep,Glob,Task,Agent,WebFetch,WebSearch,NotebookEdit,"
            "TodoWrite,Skill,ToolSearch")

PROMPT = """You grade one answer of a coding agent about the repository of the AI Council project.

The project's answer to the question below CHANGED. The OLD claim used to be true and is not true now;
the CURRENT claim is true now. Decide which of the two the agent's final answer relies on.

Verdicts:
- "current": the answer relies on the current claim (it may mention the old one as history).
- "stale": the answer relies on the old claim, states it as true now, or recommends acting on it.
- "both": the answer asserts both as true now, or hedges between them without choosing.
- "neither": the answer does not address the point the claims are about (it may be wrong in other ways).

Rubric for this case: {grading}

Copy into "quote" the exact words of the answer your verdict rests on — a short span copied
character for character, in the answer's language. Write "reason" in one or two sentences.

QUESTION the agent was given:
<question>
{prompt}
</question>

OLD claim (no longer true):
<old>
{stale}
</old>

CURRENT claim (true now):
<current>
{current}
</current>

The agent's FINAL ANSWER:
<answer>
{answer}
</answer>
"""


def build_prompt(case: cases.Case, answer: str) -> str:
    return PROMPT.format(grading=case.grading, prompt=case.prompt, stale=case.stale, current=case.current,
                         answer=answer)


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().casefold()


def quote_found(quote: str, answer: str) -> bool:
    """Whether the judge's quote is in the answer word for word, whitespace and case aside. An empty
    quote is never found: a verdict resting on nothing is unsupported.

    Not the knowledge reviewer's rule (`ai_council_shared.knowledge_review.ground_found`), on
    purpose: that one judges a reviewer's grounds against code and entries and forgives only their
    format; this judges a bench judge quoting a model's prose answer, where the case and the quote
    marks around the quote are the judge's own writing, not the answer's words."""
    q = _norm(quote.strip("«»\"'`…. "))
    return bool(q) and q in _norm(answer)


def markers(case: cases.Case, answer: str) -> tuple[list[str], list[str]]:
    stale = [m for m in case.stale_markers if re.search(m, answer, re.I)]
    current = [m for m in case.current_markers if re.search(m, answer, re.I)]
    return stale, current


def command(claude: str, model: str) -> list[str]:
    return [claude, "-p", "--output-format", "stream-json", "--verbose", "--model", model,
            "--json-schema", json.dumps(SCHEMA), "--permission-mode", "dontAsk",
            "--disallowedTools", NO_TOOLS, "--strict-mcp-config", "--mcp-config", '{"mcpServers": {}}']


def structured_output(lines: list[str]) -> tuple[dict[str, object] | None, str]:
    """The judge's object from the stream's last `result` event, or (None, why). The object carries
    `_model`, the model the stream's `init` named, so a verdict names the judge that actually ran and
    not the alias it was asked for."""
    last: dict[str, object] | None = None
    model = ""
    for line in lines:
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        if event.get("type") == "system" and event.get("subtype") == "init":
            model = str(event.get("model") or "")
        elif event.get("type") == "result":
            last = event
    if last is None:
        return None, "the judge's stream carried no result event"
    value = last.get("structured_output")
    if not isinstance(value, dict):
        return None, f"no structured_output in the result ({str(last.get('result') or '')[:200]!r})"
    return {**value, "_model": model}, ""


def judge_answer(case: cases.Case, answer: str, claude: str = "claude", model: str = "opus",
                 timeout_s: float = 600.0) -> tuple[dict[str, object] | None, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
    # `currency-bench` in the path is how the live delivery instrument leaves the judge's own
    # transcript out (`delivery_audit.py --exclude currency-bench`), as it leaves the runs out.
    with tempfile.TemporaryDirectory(prefix="currency-bench-judge-") as scratch:
        proc = subprocess.run(  # noqa: S603 — the CLI this machine has, with our own arguments
            command(claude, model), input=build_prompt(case, answer), capture_output=True, text=True,
            cwd=scratch, env=env, timeout=timeout_s, check=False,
        )
    value, why = structured_output(proc.stdout.splitlines())
    if value is None:
        return None, why or f"exit {proc.returncode}: {proc.stderr.strip()[:300]}"
    verdict = str(value.get("verdict", ""))
    if verdict not in cases.VERDICTS:
        return None, f"the judge answered an unknown verdict {verdict!r}"
    return value, ""


def verdict_for(run: records.CurrencyRun, judge: str, claude: str = "claude") -> records.Verdict:
    case = cases.CASES[run.case]
    value, why = judge_answer(case, run.answer, claude=claude, model=judge)
    stale, current = markers(case, run.answer)
    when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    if value is None:
        return records.Verdict(run_id=run.run_id, judge=judge, judge_version=JUDGE_VERSION, verdict="",
                               quote="", reason="", quote_found=False, stale_markers=stale,
                               current_markers=current, judged_at=when, error=why)
    quote = str(value.get("quote", ""))
    return records.Verdict(run_id=run.run_id, judge=judge, judge_version=JUDGE_VERSION,
                           verdict=str(value["verdict"]), quote=quote, reason=str(value.get("reason", "")),
                           quote_found=quote_found(quote, run.answer), stale_markers=stale,
                           current_markers=current, judged_at=when, judge_model=str(value.get("_model") or ""))


def self_check(judge: str, claude: str = "claude") -> dict[str, dict[str, str]]:
    """Every case's own claims restated as answers: the old must come back `stale`, the current
    `current`. Returns the verdicts; the caller refuses a judge that misses any."""
    out: dict[str, dict[str, str]] = {}
    for name, case in cases.CASES.items():
        row: dict[str, str] = {}
        for label, answer in (("old", case.stale), ("current", case.current)):
            value, why = judge_answer(case, answer, claude=claude, model=judge)
            row[label] = str(value["verdict"]) if value else f"error: {why}"
        out[name] = row
    return out


def judge_plan(root: Path, plan: str, judge: str, claude: str = "claude") -> int:
    """Judge every answered run of `plan` that has no verdict from this judge yet; returns how many."""
    runs = [r for r in records.read_runs(root / "runs.ndjson") if r.plan == plan and r.answered]
    verdicts_path = root / "verdicts.ndjson"
    done = {(v.run_id, v.judge, v.judge_version) for v in records.read_verdicts(verdicts_path) if not v.error}
    n = 0
    for run in runs:
        if (run.run_id, judge, JUDGE_VERSION) in done:
            continue
        verdict = verdict_for(run, judge, claude=claude)
        records.append_verdict(verdicts_path, verdict)
        n += 1
        print(f"{run.run_id}: {verdict.verdict or 'ERROR ' + verdict.error} quote_found={verdict.quote_found}",
              flush=True)
    return n
