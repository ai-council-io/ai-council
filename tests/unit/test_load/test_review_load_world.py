"""The review load run's world and its stand-in reviewer answer what the product reads (ADR-169).

`tests.load.review` drives a real review on the stand at ten times big-crm's largest one, with the
host worker's real `claude -p` pointed at a stand-in for the Messages API. A stand-in the product
cannot read would make the run measure its own refusals, so the answers are checked here against
the product's OWN contract, never against a copy of it:

* the prompt is built by the worker's `build_review_prompt` over material rendered by the shared
  `render_material`, as a sighted branch call builds it;
* the answer is validated against `review_output_schema()` / `second_pass_output_schema()`, its
  declarations are read by the contract's `read_declarations`, and its quotes are looked up in the
  very diff the prompt carried — so the placement can place them;
* its weight is the worker's own measure (`review_answer_wire_bytes` of `wrap_review_answer`).

The world is checked on real git at a small scale: the branch changes only its own files, and the
base moved after the cut by the profile's commits over the profile's files.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import jsonschema
import pytest
from agent_job_worker.activities.review import build_review_prompt
from ai_council_shared.agent_job_contract import (
    REVIEW_CALL_CAP_BYTES,
    REVIEW_EXAMINED_KEY,
    REVIEW_FINDING_FIELDS,
    REVIEW_FINDINGS_KEY,
    REVIEW_REPLY_CAP_BYTES,
    ReviewGroupInput,
    ReviewUnitInput,
    read_declarations,
    render_material,
    review_answer_wire_bytes,
    review_output_schema,
    second_pass_output_schema,
    wrap_review_answer,
)
from ai_council_shared.git_branches.diff_text import DiffHunk
from review_service.domain.reply import MAX_FINDINGS

from tests.load.review import reviewer, world
from tests.scale_profile import BIG_CRM, HEADROOM, REVIEW_REPLY_BYTES, ProjectScale, diff_lines

_MODEL = "claude-sonnet-5"


def _hunk(path: str, seed: int, lines: int) -> DiffHunk:
    added = diff_lines(lines * 60, nonascii=0.25, seed=seed)
    return DiffHunk(file_path=path, new_start=4, lines=(f"@@ -4,1 +4,{len(added) + 1} @@", *added,
                                                       "     return None"))


def _review_call(paths: list[str]) -> tuple[dict[str, object], str]:
    hunks = [_hunk(p, i, 40) for i, p in enumerate(paths)]
    material = "\n\n".join(f"--- {h.file_path} ---\n{render_material([h])}" for h in hunks)
    job = ReviewGroupInput(
        anchor="mod1/pkg1", units=[ReviewUnitInput(path=p, operation="M") for p in paths],
        rules=["Правило 1: сервисный слой не вызывает репозиторий напрямую.",
               "Rule 2: a handler never reaches another service's database directly."],
        material_segments=["p", "r", "checkout"], base_sha="a" * 40, head_sha="b" * 40,
        language="ru",
    )
    prompt = build_review_prompt(job, material=material)
    body = {
        "model": _MODEL, "stream": True, "max_tokens": 32000,
        "messages": [{"role": "user", "content": [{"type": "text", "text": prompt}]}],
        "tools": [
            {"name": "Read", "input_schema": {"type": "object", "properties": {}}},
            {"name": "StructuredOutput", "input_schema": review_output_schema()},
        ],
    }
    return body, material


def test_a_review_call_is_answered_with_the_structured_tool_the_worker_reads() -> None:
    paths = ["mod1/pkg1/File1.py", "mod1/pkg1/File98.py"]
    body, material = _review_call(paths)

    answer = reviewer.answer(body)

    assert isinstance(answer, reviewer.ToolCall)
    assert answer.tool == "StructuredOutput"
    assert answer.model == _MODEL
    jsonschema.validate(answer.value, review_output_schema())
    declared = read_declarations(answer.value[REVIEW_EXAMINED_KEY])
    assert declared.undeclared(paths) == ()
    assert declared.reviewed == frozenset(paths)


def test_every_finding_quotes_an_added_line_of_its_own_file() -> None:
    paths = ["mod1/pkg1/File1.py", "mod1/pkg1/File98.py"]
    body, material = _review_call(paths)

    answer = reviewer.answer(body)

    assert isinstance(answer, reviewer.ToolCall)
    findings = answer.value[REVIEW_FINDINGS_KEY]
    assert len(findings) == MAX_FINDINGS
    blocks = dict(
        (block.split(" ---\n", 1)[0], block.split(" ---\n", 1)[1])
        for block in material.removeprefix("--- ").split("\n\n--- ")
    )
    for finding in findings:
        own = blocks[finding[REVIEW_FINDING_FIELDS["file_path"]]]
        added = {line[1:] for line in own.splitlines() if line.startswith("+")}
        assert finding[REVIEW_FINDING_FIELDS["fragment"]] in added
    quotes = [f[REVIEW_FINDING_FIELDS["fragment"]] for f in findings]
    assert len(set(quotes)) == len(quotes), "two findings on one line place as one"


def test_the_answer_weighs_ten_times_the_heaviest_measured_and_stays_under_the_cap() -> None:
    body, _ = _review_call(["mod1/pkg1/File1.py", "mod1/pkg1/File98.py"])

    answer = reviewer.answer(body)

    assert isinstance(answer, reviewer.ToolCall)
    wrapped = wrap_review_answer(
        json.dumps(answer.value, ensure_ascii=False), [_MODEL], rules_read=2,
    )
    weight = review_answer_wire_bytes(wrapped)
    assert REVIEW_REPLY_BYTES * HEADROOM * 0.95 <= weight <= REVIEW_REPLY_CAP_BYTES
    assert REVIEW_CALL_CAP_BYTES == REVIEW_REPLY_CAP_BYTES  # the same wall both ways


def test_after_the_tool_ran_the_turn_ends() -> None:
    body, _ = _review_call(["mod1/pkg1/File1.py"])
    first = reviewer.answer(body)
    assert isinstance(first, reviewer.ToolCall)
    body["messages"] = [
        *body["messages"],  # type: ignore[list-item]
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": first.call_id, "name": first.tool, "input": first.value},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": first.call_id, "content": "ok"},
        ]},
    ]

    assert isinstance(reviewer.answer(body), reviewer.EndTurn)


def test_a_second_pass_call_refutes_nothing() -> None:
    body = {
        "model": _MODEL,
        "messages": [{"role": "user", "content": "Findings:\n  1. ...\n\nDiff:\n..."}],
        "tools": [{"name": "StructuredOutput", "input_schema": second_pass_output_schema()}],
    }

    answer = reviewer.answer(body)

    assert isinstance(answer, reviewer.ToolCall)
    jsonschema.validate(answer.value, second_pass_output_schema())
    assert answer.value == {"refuted": []}


@pytest.mark.parametrize("tools", [
    [],
    [{"name": "StructuredOutput", "input_schema": {
        "type": "object", "properties": {"verdicts": {"type": "array"}},
    }}],
])
def test_any_other_call_is_refused_by_name(tools: list[dict[str, object]]) -> None:
    body = {"model": _MODEL, "messages": [{"role": "user", "content": "judge"}], "tools": tools}

    answer = reviewer.answer(body)

    assert isinstance(answer, reviewer.Refusal)
    assert "review load" in answer.message


_SMALL = ProjectScale(
    name="small", branches=1, review_files=6, typical_mr_files=2, review_calls=3,
    entity_rules=4, project_rules=2, rule_chars=600, rule_cyrillic_chars=300,
    entity_rule_conditions=10, entity_rules_and=1, entity_rules_without_literal=1,
    review_diff_bytes=6_000, review_diff_nonascii_bytes=1_500, review_hunks=12,
    largest_file_diff_bytes=2_000, base_commits_after_cut=5, base_files_after_cut=7,
)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True,
    ).stdout


def test_the_branch_changes_only_its_own_files_and_the_base_moved(tmp_path: Path) -> None:
    facts = world.make_repository(tmp_path / "repo", scale=_SMALL, headroom=2)

    repo = tmp_path / "repo"
    fork = _git(repo, "merge-base", "main", world.BRANCH).strip()
    assert fork == facts.fork_sha
    own = set(_git(repo, "diff", "--name-only", fork, world.BRANCH).split())
    assert own == {f"{p}" for p in facts.reviewed_paths}
    assert len(own) == _SMALL.review_files * 2
    tip_diff = set(_git(repo, "diff", "--name-only", "main", world.BRANCH).split())
    assert tip_diff - own, "the base did not move: reviewing from its tip would look right"
    assert int(_git(repo, "rev-list", "--count", f"{fork}..main")) == (
        _SMALL.base_commits_after_cut * 2
    )
    moved = set(_git(repo, "diff", "--name-only", fork, "main").split())
    assert len(moved) == _SMALL.base_files_after_cut * 2
    assert _git(repo, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main"


def test_the_diff_carries_the_profile_s_volume_and_shape(tmp_path: Path) -> None:
    facts = world.make_repository(tmp_path / "repo", scale=_SMALL, headroom=2)

    diff = subprocess.run(
        ["git", "-C", str(tmp_path / "repo"), "diff", facts.fork_sha, world.BRANCH],
        check=True, capture_output=True,
    ).stdout
    assert len(diff) >= _SMALL.review_diff_bytes * 2
    nonascii = sum(1 for byte in diff if byte > 0x7F)
    share = _SMALL.review_diff_nonascii_bytes / _SMALL.review_diff_bytes
    assert nonascii >= len(diff) * share * 0.8
    largest = max(
        len(subprocess.run(
            ["git", "-C", str(tmp_path / "repo"), "diff", facts.fork_sha, world.BRANCH, "--", p],
            check=True, capture_output=True,
        ).stdout)
        for p in facts.reviewed_paths
    )
    assert largest >= _SMALL.largest_file_diff_bytes * 2


def test_the_generated_diff_carries_the_measured_share_of_non_ascii_bytes() -> None:
    """The profile counts non-ASCII BYTES (`tr -d '\\000-\\177' | wc -c`); a generator that
    counted anything else would make every volume test carry a different diff than measured."""
    share = BIG_CRM.review_diff_nonascii_bytes / BIG_CRM.review_diff_bytes
    raw = "\n".join(diff_lines(200_000, nonascii=share, seed=3)).encode("utf-8")
    measured = sum(1 for byte in raw if byte > 0x7F) / len(raw)
    assert abs(measured - share) < 0.02, f"{measured:.3f} non-ASCII against {share:.3f} measured"


def test_the_change_is_about_two_hunks_a_file(tmp_path: Path) -> None:
    facts = world.make_repository(tmp_path / "repo", scale=_SMALL, headroom=2)

    diff = _git(tmp_path / "repo", "diff", facts.fork_sha, world.BRANCH)
    hunks = sum(1 for line in diff.splitlines() if line.startswith("@@"))
    assert hunks == 2 * len(facts.reviewed_paths)


def test_the_rulebook_is_the_profile_s_less_what_the_product_refuses() -> None:
    bodies = world.rulebook(_SMALL, headroom=2)

    entity = [b for b in bodies if b["scope"] == "entity"]
    project = [b for b in bodies if b["scope"] == "project"]
    # One rule per block has no conditions in the profile's shape; the product refuses such a
    # rule (ADR-140), so the world leaves it out rather than inventing conditions for it.
    assert len(entity) == (_SMALL.entity_rules - 1) * 2
    assert len(project) == _SMALL.project_rules * 2
    assert all(b["binding_conditions"] for b in entity)
    assert all(b["audience"] == "both" for b in bodies)
    assert len({b["name"] for b in bodies}) == len(bodies)
