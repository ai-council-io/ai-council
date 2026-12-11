"""Tests for the universal default-convention loader (ADR-048).

Pins the packaged set's invariants: every entry is stack-neutral,
``scope=project``, and carries a valid severity/category, and names are
unique (so their derived seed FQNs never collide).

The ``retired:`` block is pinned just as hard: a default set may retire a rule
only in favour of a rule the same set still seeds, so a project can never be
left with neither.
"""

from __future__ import annotations

import pytest
from ai_council_shared.default_conventions import (
    _VALID_CATEGORY,
    _VALID_SEVERITY,
    DEFAULT_CONVENTION_MARKER,
    DefaultConvention,
    RetiredConvention,
    _parse_retired,
    _validate,
    load_default_conventions,
    load_retired_conventions,
)


class TestLoadDefaultConventions:
    def test_returns_non_empty_tuple(self) -> None:
        convs = load_default_conventions()
        assert isinstance(convs, tuple)
        assert len(convs) >= 1
        assert all(isinstance(c, DefaultConvention) for c in convs)

    def test_every_entry_is_valid_and_project_scoped(self) -> None:
        for c in load_default_conventions():
            assert c.name.strip(), "name must be non-empty"
            assert c.description.strip(), f"{c.name}: description must be non-empty"
            assert c.severity in _VALID_SEVERITY, f"{c.name}: bad severity {c.severity}"
            assert c.category in _VALID_CATEGORY, f"{c.name}: bad category {c.category}"
            # All universal defaults apply project-wide (no entity binding).
            assert c.scope == "project", f"{c.name}: expected scope=project"

    def test_names_are_unique(self) -> None:
        names = [c.name.lower() for c in load_default_conventions()]
        assert len(names) == len(set(names)), "default convention names must be unique"

    def test_cached_instance_is_stable(self) -> None:
        # lru_cache → same object returned, safe to share.
        assert load_default_conventions() is load_default_conventions()

    def test_the_two_meta_conventions_are_must(self) -> None:
        # The AI-Council-usage and knowledge-capture conventions are mandatory
        # (raised to ``must`` per product decision) — guard against a downgrade.
        by_name = {c.name: c for c in load_default_conventions()}
        mcp = by_name["Use AI Council tools first, and report tool failures"]
        kb = by_name["Every code interaction must feed the knowledge base"]
        assert mcp.severity == "must"
        assert kb.severity == "must"

    def test_knowledge_convention_mandates_mermaid(self) -> None:
        by_name = {c.name: c for c in load_default_conventions()}
        kb = by_name["Every code interaction must feed the knowledge base"]
        assert "mermaid" in kb.description.lower()

    def test_kb_first_gate_is_must_and_names_the_gate_tools(self) -> None:
        # The read-side counterpart of the knowledge-capture convention: the KB must be
        # exhausted BEFORE any code is opened. It only works if it stays a hard `must` and
        # keeps naming the concrete tools that constitute the gate.
        by_name = {c.name: c for c in load_default_conventions()}
        gate = by_name["Knowledge base first — never read code before reading the KB"]
        assert gate.severity == "must"
        desc = gate.description.lower()
        for tool in ("list_knowledge", "get_knowledge", "brief_me_on", "list_conventions"):
            assert tool in desc, f"KB-first gate must name {tool}"

    def test_empty_result_rule_is_must_and_keeps_its_wrong_right_pair(self) -> None:
        # The anti-hallucination default. Its whole force is the contrast between the
        # invented answer and the honest one, so a summarising rewrite that drops the
        # WRONG/RIGHT pair guts it while leaving the rule apparently present. It is also
        # the one rule that must reach EVERY project: the ai-council skill states it too,
        # but a skill only arrives when it is loaded, and this must arrive always.
        by_name = {c.name: c for c in load_default_conventions()}
        rule = by_name["An empty result is a fact — never fill the gap from memory"]
        assert rule.severity == "must"
        assert "WRONG:" in rule.description and "RIGHT:" in rule.description
        assert "not found" in rule.description.lower()

    def test_hook_discipline_rule_names_both_modes_and_their_obligations(self) -> None:
        """The rule is only useful if it still says what each mode must DO.

        Its whole content is the pairing — awaited ⇒ bounded by an allowance below its timeout,
        fire-and-forget ⇒ detached and declared — plus the failures that look like success. A
        summarising rewrite that keeps the title and drops the obligations leaves the rule apparently
        present and useless.
        """
        by_name = {c.name: c for c in load_default_conventions()}
        rule = by_name["A hook is either injected or fire-and-forget, never half of each"]
        assert rule.severity == "must"
        desc = rule.description
        for required in ("Mode::Injected", "Mode::FireAndForget", "hook-registrations.json", "async", "waits", "Budget",
                         "detach::spawn", "describe"):
            assert required in desc, f"hook-discipline rule no longer mentions {required}"
        # The gates that hold it (test_hook_discipline.py) — a rule that stops naming them stops
        # telling the author where the obligation is checked.
        assert "test_hook_discipline.py" in desc and "every_hook_that_waits_says_how_long" in desc
        prose = " ".join(desc.split())  # the phrases below may break across the body's lines
        assert "Never add a bash hook" in prose, "the rule no longer says a hook has one implementation"
        # What the real executor does, measured on live Claude Code (HK-0.3): a hook still running is
        # taken down with every descendant, a new session included; one that has exited is left alone.
        assert "every descendant" in prose and "has exited is not touched" in prose, (
            "the rule no longer says what the executor does to a live hook and to an exited one"
        )

    @pytest.mark.parametrize(("name", "severity", "load_bearing"), [
        ("A check runs on an input where the broken version can answer wrongly",
         "must", ("positive control", "break the fix on purpose")),
        ("A fixture standing in for another component's output is checked against that output",
         "must", ("Derive the fixture from the producer", "would it be here if I had not typed it")),
        ("A name claims only what the code establishes — an observation is never named as a verdict",
         "must", ("Name the observation", "rename at every hop")),
        ("A function or class past the size limits never grows, and a new one never starts there",
         "must", ("get_problems_of_kind", "extract first and add second", "ratchet")),
        ("Log the cause before degrading to a generic error status",
         "must", ("traceback", "Grep-signature")),
        ("Carry the cause into the user-visible failure record",
         "must", ("see logs", "who can fix it")),
        ("Correctness must not depend on a hand-maintained registry",
         "must", ("Move the guarantee into the code that creates the instance", "derives the true set")),
        ("A capability must be reachable on the configuration the product ships",
         "must", ("DEFAULT", "what turns this on, and is it on")),
        ("A mechanism declares its blind spot where it is read, not in a report",
         "must", ("what it does not do", "by construction")),
        ("Every deviation from the planned path is reported, not absorbed",
         "must", ("workaround", "skipped or partial")),
        ("A missing system tool or a failing network goes to the user, not around them",
         "must", ("exact command", "Do not retry in a loop")),
        ("A claim in the knowledge base carries the means to refute itself",
         "should", ("probe", "store_knowledge")),
        ("A product defect gets its own knowledge entry tagged defect",
         "must", ("one defect per entry", "Search first", 'list_knowledge(tags="defect"', "update that same entry",
                  "exactly one of each group", "`defect-status-open`", "`defect-status-in-progress`",
                  "`defect-status-fixed`", "`defect-status-wontfix`", "`defect-status-duplicate`",
                  "`defect-severity-blocker`", "`defect-component-<slug>`", "replaces the whole",
                  "it never changes", "what proves it", "commit hash",
                  "`incident` instead of `defect`", "counts as open",
                  "`create_defect(...)`", "`update_defect(fqn, status=...)`", "keeps every other tag",
                  "`list_defects()`", "with no", "`Fixes <short id>`", "its author's claim")),
        ("A comment holds only what the code cannot say, where it is read — "
         "rationale and history go to the knowledge base",
         "must", ("Text a program reads", "deliberate exception", "paraphrase",
                  "fixed or deleted in that change", "affected_patterns")),
        ("A question to the owner stands on its own: plain words, a concrete example, "
         "options with pros and cons, one recommendation",
         "must", ("is it the owner's at all", "WHETHER before WHERE or HOW", "One concrete example",
                  "its pros, its cons and its cost", "What happens until the answer",
                  "the language the owner speaks")),
        ("Nothing is deleted by a script or in bulk — one file per command, named in full",
         "must", ("one at a time", "full path", "chained after", "uncommitted work",
                  "a scratch directory this session created itself", "Stop and tell the user")),
        ("Conventional Commits for commit messages",
         "should", ("only when the person asks", "Do not end a turn asking whether to commit",
                    "leave the commit to them")),
        ("Verify before claiming results",
         "must", ("design guidance", "real browser", "look at it yourself",
                  "A passing build or a check of the page's text is not that look")),
    ])
    def test_a_universal_rule_keeps_what_makes_it_work(
        self, name: str, severity: str, load_bearing: tuple[str, ...],
    ) -> None:
        # v9 and later: rules this project learned the hard way whose SUBJECT holds in any project
        # and any language, written short for the delivery channel. A summarising rewrite that keeps
        # the name and drops the instrument (the positive control, the ratchet, the probe, the tag a
        # list is read by) leaves the rule apparently present and useless — each line below is one
        # such instrument.
        rule = {c.name: c for c in load_default_conventions()}[name]
        assert rule.severity == severity
        for phrase in load_bearing:
            assert phrase in rule.description, f"{name!r} no longer says {phrase!r}"

    def test_marker_is_versioned(self) -> None:
        assert DEFAULT_CONVENTION_MARKER.startswith("council-default@")

    def test_marker_version_matches_the_yaml_version(self) -> None:
        # The YAML declares a set version and the marker stamps it onto every seeded
        # node; the header tells you to bump them in lockstep. Nothing enforced that, so
        # the two could silently disagree about which policy generation a node came from.
        import yaml
        from ai_council_shared._resources import resource_path

        raw = yaml.safe_load(resource_path("default_conventions.yml").read_text(encoding="utf-8"))
        assert f"council-default@{raw['version']}" == DEFAULT_CONVENTION_MARKER, (
            f"marker {DEFAULT_CONVENTION_MARKER} disagrees with YAML version {raw['version']!r} — "
            "bump both when the default set changes"
        )


class TestLoadRetiredConventions:
    def test_returns_tuple_of_retired_conventions(self) -> None:
        retired = load_retired_conventions()
        assert isinstance(retired, tuple)
        assert all(isinstance(r, RetiredConvention) for r in retired)

    def test_every_superseded_by_names_an_active_default(self) -> None:
        # The core invariant: retiring a rule always hands its job to a rule the
        # same set still seeds, and seeding runs before retirement. A project can
        # therefore never end up with neither.
        active = {c.name for c in load_default_conventions()}
        for r in load_retired_conventions():
            assert r.superseded_by in active, (
                f"{r.name!r} is superseded by {r.superseded_by!r}, "
                f"which is not an active default"
            )

    def test_retired_names_are_disjoint_from_active_names(self) -> None:
        # A name in both lists would be seeded and then immediately disabled:
        # same derived FQN, same node.
        active = {c.name.lower() for c in load_default_conventions()}
        for r in load_retired_conventions():
            assert r.name.lower() not in active, f"{r.name!r} is both active and retired"

    def test_names_are_unique(self) -> None:
        names = [r.name.lower() for r in load_retired_conventions()]
        assert len(names) == len(set(names))

    def test_cached_instance_is_stable(self) -> None:
        assert load_retired_conventions() is load_retired_conventions()

    def test_v2_retires_the_three_weak_duplicates(self) -> None:
        # These `should` rules restate `must` rules in weaker words; the KB-first
        # one actively licenses what the gate forbids. Guard against a silent drop.
        by_name = {r.name: r.superseded_by for r in load_retired_conventions()}
        assert by_name["Check knowledge base when answering questions"] == (
            "Knowledge base first — never read code before reading the KB"
        )
        assert by_name["Persist knowledge in AI Council knowledge base"] == (
            "Every code interaction must feed the knowledge base"
        )
        assert by_name["Actively use AI Council MCP tools and report failures"] == (
            "Use AI Council tools first, and report tool failures"
        )


class TestParseRetiredValidation:
    """A malformed ``retired:`` block must fail at load time, not in prod."""

    def test_unknown_superseded_by_rejected(self) -> None:
        with pytest.raises(ValueError, match="superseded_by"):
            _parse_retired(
                [{"name": "Old rule", "superseded_by": "Typo'd rule"}],
                active_names={"Real rule"},
            )

    def test_name_also_present_among_active_rejected(self) -> None:
        with pytest.raises(ValueError, match="both active and retired"):
            _parse_retired(
                [{"name": "Real rule", "superseded_by": "Real rule"}],
                active_names={"Real rule"},
            )

    def test_duplicate_retired_name_rejected(self) -> None:
        entry = {"name": "Old rule", "superseded_by": "Real rule"}
        with pytest.raises(ValueError, match="duplicate"):
            _parse_retired([entry, dict(entry)], active_names={"Real rule"})

    def test_empty_name_rejected(self) -> None:
        with pytest.raises(ValueError, match="name"):
            _parse_retired(
                [{"name": "  ", "superseded_by": "Real rule"}],
                active_names={"Real rule"},
            )

    def test_absent_block_yields_empty_tuple(self) -> None:
        # A default set that retires nothing is valid.
        assert _parse_retired([], active_names={"Real rule"}) == ()


class TestADefaultKeepsTheBindingContract:
    """A default is seeded WITHOUT conditions — the YAML has no field for them — into every project
    at once, so the contract every write is judged by is applied to the whole set at load (ADR-148).

    The scope list it replaced got both directions wrong: it accepted `entity`, which with no
    conditions lands inert in every project, and refused `path`, the one scope `path_globs` exist
    for — the test that "the YAML can express them" built its default around the loader.
    """

    @staticmethod
    def _dc(scope: str, globs: tuple[str, ...] = ()) -> DefaultConvention:
        return DefaultConvention(
            name="n", description="d", severity="must", category="architecture",
            scope=scope, path_globs=globs,
        )

    def test_an_entity_default_would_land_inert_in_every_project(self) -> None:
        with pytest.raises(ValueError, match="binding_conditions"):
            _validate(self._dc("entity"))

    def test_a_path_default_needs_its_globs(self) -> None:
        with pytest.raises(ValueError, match="path_globs"):
            _validate(self._dc("path"))

    def test_globs_on_a_project_default_would_never_be_read(self) -> None:
        with pytest.raises(ValueError, match="path_globs apply to scope='path' only"):
            _validate(self._dc("project", ("docs/**",)))

    def test_a_path_default_with_globs_loads(self) -> None:
        _validate(self._dc("path", ("docs/**",)))

    def test_a_scope_the_product_does_not_know_is_refused(self) -> None:
        with pytest.raises(ValueError, match="invalid scope"):
            _validate(self._dc("repository"))

    def test_the_shipped_set_keeps_it(self) -> None:
        for dc in load_default_conventions():
            _validate(dc)
