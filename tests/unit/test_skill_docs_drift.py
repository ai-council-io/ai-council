"""The tool documentation is generated from the live registry, and drift breaks the build.

A skill is the one document the model reads INSTEAD of the code. When it drifts,
the failure mode is not a stale sentence — it is an agent confidently calling a
tool that was deleted, then reporting the absence as a product defect. That is
exactly what happened here: the ai-council skill kept a whole "LLM synthesis
(L11)" section advertising ``get_summaries`` / ``get_process_flows`` months after
L11 was removed, and claimed "16 MCP tools" while 52 were registered.

Nothing weaker than a build-breaking gate holds. Documentation drift produces no
error, no warning and no failing test anywhere else — the tools simply are not
there, and only the model finds out, at the worst possible moment.

Three independent checks, because there are three independent ways to drift:

1. **Generated blocks** — an ``<!-- AUTOGEN:key -->`` block whose body is no
   longer what the generator would render (a tool added, a marker changed).
2. **Ghost tools in prose** — hand-written text naming a tool that is not
   registered. This is the L11 failure, and no amount of block generation
   catches it: the ghost lives *outside* the generated block.
3. **Stale counts** — "N MCP tools" in prose, which ages every time a tool ships.

The rest are meta-tests: they mutate a copy of a governed file and assert the
gate actually reports it. A drift gate that cannot be shown to fail is
indistinguishable from one that always passes.

See ``scripts/gen_skill_sections.py``; the fix for a `block` or `count` failure
is to run it, and for a `ghost` failure to delete the mention by hand.

The last tests guard the skill's required sections rather than drift: that the
repo owns the file at all (without which none of the above can run), that its
anti-hallucination block is still there, and that its defect section teaches the
register the defect rule counts (ADR-234).
"""
from __future__ import annotations

import importlib.util
import re
import sys
from pathlib import Path

import pytest
from ai_council_shared.default_conventions import load_default_conventions

ROOT = Path(__file__).resolve().parents[2]
_GENERATOR = ROOT / "scripts" / "gen_skill_sections.py"
SKILL = ROOT / "scripts" / "hooks" / "ai-council-conventions" / "skills" / "ai-council" / "SKILL.md"

# The installer side — that this skill reaches ~/.claude/skills at all — is
# covered by tests/unit/test_hooks/test_install_hooks.py.


def _load_generator():  # noqa: ANN202 - module object, typed at use sites
    spec = importlib.util.spec_from_file_location("gen_skill_sections", _GENERATOR)
    assert spec is not None and spec.loader is not None, f"cannot load {_GENERATOR}"
    module = importlib.util.module_from_spec(spec)
    # Register before exec: with ``from __future__ import annotations`` every
    # @dataclass field annotation is a string, and dataclasses resolves those
    # through sys.modules[cls.__module__] — absent, it dies on AttributeError.
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def gen():  # noqa: ANN201
    return _load_generator()


@pytest.fixture(scope="module")
def registry(gen):  # noqa: ANN001, ANN201
    """The live tool registry, loaded once (it costs a subprocess)."""
    return gen.load_registry()


# ---------------------------------------------------------------------------
# 1-3. The gate itself
# ---------------------------------------------------------------------------


def test_generated_blocks_match_the_live_registry(gen, registry) -> None:  # noqa: ANN001
    """Every AUTOGEN block in the repo is what the generator renders today."""
    problems = [p for p in gen.check_repo(ROOT, registry) if p.kind == "block"]
    assert not problems, "\n".join(
        [gen.format_problem(p) for p in problems]
        + ["", "Fix: uv run python scripts/gen_skill_sections.py"],
    )


def test_prose_never_names_a_tool_that_does_not_exist(gen, registry) -> None:  # noqa: ANN001
    """The L11 failure: hand-written text teaching a deleted tool."""
    problems = [p for p in gen.check_repo(ROOT, registry) if p.kind == "ghost"]
    assert not problems, "\n".join(
        [gen.format_problem(p) for p in problems]
        + ["", "These tool names are not registered. Delete the mention or fix the name."],
    )


def test_prose_tool_counts_match_the_registry(gen, registry) -> None:  # noqa: ANN001
    problems = [p for p in gen.check_repo(ROOT, registry) if p.kind == "count"]
    assert not problems, "\n".join(
        [gen.format_problem(p) for p in problems]
        + ["", "Fix: uv run python scripts/gen_skill_sections.py"],
    )


def test_no_unknown_autogen_keys(gen, registry) -> None:  # noqa: ANN001
    """A typo in a marker key must not silently mean 'nothing is generated here'."""
    problems = [p for p in gen.check_repo(ROOT, registry) if p.kind == "unknown-key"]
    assert not problems, "\n".join([gen.format_problem(p) for p in problems])


def test_every_registered_tool_appears_in_the_skill(gen, registry) -> None:  # noqa: ANN001
    """The inventory is complete: no tool the model can call is undocumented."""
    text = SKILL.read_text(encoding="utf-8")
    missing = sorted(name for name in registry.tool_names if f"`{name}`" not in text)
    assert not missing, (
        f"DRIFT: {len(missing)} registered tools are absent from the skill: {missing}. "
        "Fix: uv run python scripts/gen_skill_sections.py"
    )


# ---------------------------------------------------------------------------
# 4-6. Meta: prove the gate fires
# ---------------------------------------------------------------------------


def _governed_copy(gen, tmp_path: Path) -> Path:  # noqa: ANN001, ARG001
    """A tmp repo holding one real governed file, so check_repo has a target."""
    target = tmp_path / "SKILL.md"
    target.write_text(SKILL.read_text(encoding="utf-8"), encoding="utf-8")
    return target


def test_gate_reports_a_stale_generated_block(gen, registry, tmp_path: Path) -> None:  # noqa: ANN001
    target = _governed_copy(gen, tmp_path)
    text = target.read_text(encoding="utf-8")
    blocks = gen.parse_blocks(text)
    assert blocks, "the skill carries no AUTOGEN block — the generator governs nothing"
    edited = text.replace(blocks[0].body, "| a tool that drifted away | \n", 1)
    assert edited != text
    target.write_text(edited, encoding="utf-8")

    problems = gen.check_repo(tmp_path, registry)
    assert [p for p in problems if p.kind == "block"], (
        f"the gate did not notice a rewritten AUTOGEN block; got {problems}"
    )
    assert "DRIFT:" in gen.format_problem([p for p in problems if p.kind == "block"][0])


def test_gate_reports_a_ghost_tool(gen, registry, tmp_path: Path) -> None:  # noqa: ANN001
    target = _governed_copy(gen, tmp_path)
    target.write_text(
        target.read_text(encoding="utf-8") + "\nUse `get_summaries` for a high-level view.\n",
        encoding="utf-8",
    )

    ghosts = [p for p in gen.check_repo(tmp_path, registry) if p.kind == "ghost"]
    assert any("get_summaries" in gen.format_problem(g) for g in ghosts), (
        f"the gate did not notice a mention of the deleted get_summaries tool; got {ghosts}"
    )


def test_gate_reports_a_stale_count(gen, registry, tmp_path: Path) -> None:  # noqa: ANN001
    target = _governed_copy(gen, tmp_path)
    target.write_text(
        target.read_text(encoding="utf-8") + "\nAI Council gives you 16 MCP tools.\n",
        encoding="utf-8",
    )

    counts = [p for p in gen.check_repo(tmp_path, registry) if p.kind == "count"]
    assert counts, "the gate did not notice a stale tool count in prose"


def test_gate_reports_an_unknown_key(gen, registry, tmp_path: Path) -> None:  # noqa: ANN001
    (tmp_path / "doc.md").write_text(
        "<!-- AUTOGEN:tool-invntory START -->\n\n<!-- AUTOGEN:tool-invntory END -->\n",
        encoding="utf-8",
    )
    problems = [p for p in gen.check_repo(tmp_path, registry) if p.kind == "unknown-key"]
    assert problems, "a misspelled AUTOGEN key was accepted as if it generated something"


def test_ghost_check_does_not_flag_parameters_or_plain_words(gen, registry) -> None:  # noqa: ANN001
    """No false positives: parameter names and ordinary backticked words are fine."""
    benign = (
        "Call `search_code` with `include_tests` and `snippet_lines`; read "
        "`docker-compose.yml`; set `AI_COUNCIL_MCP_TOOL_PROFILE=all`; the FQN is "
        "`package.module.ClassName`; `switch_mode(modes=[\"review\"])` resets it.\n"
    )
    assert gen.ghost_tool_mentions(benign, registry) == []


def test_ghost_check_flags_a_toolish_name_even_with_arguments(gen, registry) -> None:  # noqa: ANN001
    mentions = gen.ghost_tool_mentions("Call `get_process_flows(flow_type=\"x\")` first.\n", registry)
    assert [m.token for m in mentions] == ["get_process_flows"]


# ---------------------------------------------------------------------------
# 7. The precondition: the repo owns the skill, and the installer ships it
# ---------------------------------------------------------------------------


def test_the_repo_owns_the_skill() -> None:
    """A skill that lives only in ~/.claude cannot be gated by any test."""
    assert SKILL.is_file(), (
        f"{SKILL.relative_to(ROOT)} is missing. The skill must live in the repo — "
        "a copy that exists only in ~/.claude/skills drifts with nothing watching it."
    )


def test_the_skill_keeps_its_anti_hallucination_block() -> None:
    """The Anti-patterns / Checklist sections are a requirement, not decoration.

    The ghost check above stops the skill teaching a tool that does not exist. It
    says nothing about the other half of the same failure: the model inventing an
    ANSWER when a tool returns nothing. That is what the WRONG/RIGHT pairs are
    for, and a section can be trimmed away in a tidy-up without anything
    noticing — so assert the shape, not the wording.
    """
    text = SKILL.read_text(encoding="utf-8")

    for heading in ("## Anti-patterns", "## Checklist"):
        assert heading in text, (
            f"the skill lost its '{heading}' section. It is required: a skill without an "
            "explicit anti-hallucination block leaves 'the search was empty so I made "
            "something up' as the model's default."
        )

    wrong, right = text.count("**WRONG**"), text.count("**RIGHT**")
    assert wrong == right, f"unpaired anti-pattern examples: {wrong} WRONG vs {right} RIGHT"
    assert wrong >= _ANTIPATTERN_FLOOR, (
        f"only {wrong} WRONG/RIGHT pairs, against a measured floor of {_ANTIPATTERN_FLOOR}. "
        "That floor is what the block held when it was last counted, not a minimum somebody "
        "guessed — lowering it is a decision about what the skill teaches, and it needs a "
        "reason written beside it."
    )
    assert text.count("- [ ]") >= _CHECKLIST_FLOOR, (
        f"the checklist is down to {text.count('- [ ]')} items against a measured floor of "
        f"{_CHECKLIST_FLOOR}"
    )


#: What the block held when it was last counted (2026-08-26), not a guess at a minimum.
#:
#: The original thresholds were 3 pairs and 6 items against an actual 7 and 12 — so half the
#: anti-hallucination block could be deleted and the gate that exists to notice exactly that
#: stayed green (audit AF-41). A floor set below the real size does not fail SOFTLY; it is
#: blind over the whole range it was set below.
#:
#: Raising the floor when the block grows is optional and costs nothing if forgotten — the gate
#: merely returns to being slack. Lowering it is the deliberate act, and the message says so.
#: The two checks below need no maintenance at all, which is why they carry the weight.
_ANTIPATTERN_FLOOR = 7
_CHECKLIST_FLOOR = 12

#: `**3. A guessed FQN.**` — the skill's own numbering of its anti-patterns.
_ANTIPATTERN_HEADING = re.compile(r"^\*\*(\d+)\. .+\*\*\s*$", re.MULTILINE)

#: `**Before editing code**` — a checklist group heading (bold, no leading number).
_CHECKLIST_GROUP = re.compile(r"^\*\*(?!\d)(?!WRONG)(?!RIGHT).+\*\*\s*$", re.MULTILINE)


def _section(text: str, heading: str) -> str:
    """The body of one `## heading`, up to the next `## `."""
    start = text.index(heading) + len(heading)
    rest = text[start:]
    end = rest.find("\n## ")
    return rest if end < 0 else rest[:end]


def test_every_anti_pattern_carries_both_halves_of_its_pair() -> None:
    """Derived from the skill's own numbering, so it needs no threshold at all.

    The floors above catch the block being emptied. They cannot catch the failure that
    actually happens in a tidy-up: an anti-pattern whose heading and prose survive while the
    WRONG/RIGHT example under it is dropped as redundant. The count still clears any floor —
    it is the PAIRING inside one anti-pattern that broke.

    Contiguous numbering is the other half. Deleting anti-pattern 4 of 7 leaves 1,2,3,5,6,7,
    and the gap is visible without anyone knowing there were seven. Renumbering afterwards is
    a deliberate act, which is exactly the line this gate is drawn on: silent trimming fails,
    considered removal does not.
    """
    text = SKILL.read_text(encoding="utf-8")
    body = _section(text, "## Anti-patterns")

    marks = list(_ANTIPATTERN_HEADING.finditer(body))
    assert marks, (
        "no numbered anti-patterns found under '## Anti-patterns'. Either the section was "
        "emptied, or its shape changed and this gate is now reading nothing — check which, "
        "because the second one passes every other assertion in this file."
    )

    numbers = [int(m.group(1)) for m in marks]
    assert numbers == list(range(1, len(numbers) + 1)), (
        f"anti-pattern numbering is {numbers}, not 1..{len(numbers)}. A gap is what deleting "
        "one in the middle looks like; a repeat is what pasting one looks like."
    )

    for i, mark in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(body)
        block = body[mark.start():end]
        title = mark.group(0).strip()
        assert block.count("**WRONG**") == 1 and block.count("**RIGHT**") == 1, (
            f"{title} has {block.count('**WRONG**')} WRONG and {block.count('**RIGHT**')} "
            "RIGHT. An anti-pattern without its pair is a paragraph of advice — the concrete "
            "example is the part that transfers."
        )


def test_no_checklist_group_is_left_empty() -> None:
    """A group heading with nothing under it reads as a covered step and covers nothing.

    Same shape as the pairing check: the total can clear its floor while one whole group has
    been emptied, and the heading that survives is what makes it invisible.
    """
    body = _section(SKILL.read_text(encoding="utf-8"), "## Checklist")

    groups = list(_CHECKLIST_GROUP.finditer(body))
    assert groups, "no checklist groups found under '## Checklist' — the gate is reading nothing"

    for i, group in enumerate(groups):
        end = groups[i + 1].start() if i + 1 < len(groups) else len(body)
        items = body[group.start():end].count("- [ ]")
        assert items > 0, f"checklist group {group.group(0).strip()} has no items under it"


#: The default rule the skill's `## Defects` section teaches (ADR-234). The section is read off
#: this rule rather than off a list kept here, so a change to the rule turns this gate red until
#: the skill follows it.
_DEFECT_RULE = "A product defect gets its own knowledge entry tagged defect"
_TICKED = re.compile(r"`([^`\n]+)`")


def _defect_rule_recipes() -> set[str]:
    """What an agent must write exactly to keep the register: its tags, title form and calls."""
    rule = next(c for c in load_default_conventions() if c.name == _DEFECT_RULE)
    return {
        span
        for span in _TICKED.findall(rule.description)
        if span in {"defect", "incident"}
        or span.startswith(("defect-", "Defect:"))
        or "(" in span
    }


def test_the_skill_teaches_the_defect_register_in_the_rules_own_words() -> None:
    """The skill's defect section names every tag and call the defect rule names, verbatim.

    An agent reaches the skill before it reaches the rule's body, and a skill that teaches an
    older register — a status in the title, `open-defect`, a tag list passed in part — makes
    entries the rule refuses to count. Reading the rule here is what keeps the two in step.
    """
    text = SKILL.read_text(encoding="utf-8")
    assert "## Defects" in text, (
        "the skill has no '## Defects' section: an agent that files a defect from the skill "
        "alone gets none of the register's tags (ADR-234)"
    )
    body = _section(text, "## Defects")

    recipes = _defect_rule_recipes()
    assert any(r.startswith("defect-status-") for r in recipes) and all(
        any(r.startswith(f"{tool}(") for r in recipes)
        for tool in ("list_knowledge", "create_defect", "update_defect", "list_defects")
    ), f"read nothing usable off the rule {_DEFECT_RULE!r}: {sorted(recipes)}"

    missing = sorted(r for r in recipes if r not in body)
    assert not missing, (
        f"the skill's '## Defects' section does not name, as the rule spells them: {missing}. "
        "Copy them from the rule's text — the skill must teach the register the rule counts."
    )
