"""Which identifiers may reach telemetry, and in what form (AM-2.2).

The result-side fingerprint (AM-2.1) deliberately carried no identifiers, because
the rule for them was this block's job. Downstream needs identity: the access
aggregate keyed by entry, the retention score, the curator signal. So the question
is not whether to record it but in what form.

## Three kinds of string, three answers

* **A code-entity FQN** embeds a repository path —
  `file/ai-council/ui/src/features/chat/ChatInput.tsx`. It is not recorded at all,
  with or without the project prefix. Bare, it has no `<pid>::` and falls out of the
  same check as a branch name. Prefixed (`<pid>::python_class/…`, which a tool
  answer can carry), it is refused by its kind: an address is recorded only when the
  address grammar names it knowledge or a convention (`RECORDABLE_KINDS`, KR-53) —
  the kinds the product reads back — so the refusal is held by the code, not by every
  formatter remembering to strip the prefix.
* **A branch name** never reaches telemetry in any form. Branch names routinely
  carry ticket ids and customer names (`feat/ACME-4412-…`). This rule predates
  this block and is not relaxed by it.
* **A knowledge FQN** is the interesting case, and the roadmap's wording needed a
  correction. It says the knowledge FQN carries no path or branch and may
  therefore be written as-is. Two forms exist in this project, and only one fits
  that description:

      a1000000-…::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4
      a1000000-…::knowledge/note/adding-a-new-mcp-tool-required-telemetry-steps

  The second embeds the entry's TITLE. A title is not a path or a branch, but it
  is project content, and the contract on `mcp_tool_call` is that no row contains
  user content. Writing it as-is would satisfy the letter of the roadmap and break
  the invariant the roadmap is serving.

  So the identity is preserved and the content is not: the project id and the
  entry TYPE stay readable, the tail becomes a hash. The result still identifies
  exactly one entry, stably, and a reader can still join it back by hashing a
  candidate the same way — which is what the aggregate in AM-2.3 needs.
"""

from __future__ import annotations

import pytest
from ai_council_shared.telemetry.identifiers import (
    identifier_kind,
    safe_identifier,
    safe_identifiers_from_rendered,
)

PROJECT = "a1000000-0000-4000-8000-000000000001"

KNOWLEDGE_HEX = f"{PROJECT}::knowledge/decision/2a2a7b4d8edc4ef595211322c22a62c4"
KNOWLEDGE_SLUG = f"{PROJECT}::knowledge/note/adding-a-new-mcp-tool-required-telemetry-steps"
ENTITY_FILE = "file/ai-council/ui/src/features/chat/components/ChatInput.tsx"
ENTITY_CLASS = "python_class/ai-council.services.graph-service.src.graph_service.repository.Neo4jRepository"
CONVENTION_FQN = f"{PROJECT}::convention/no-smart-api-gateway"


class TestKnowledgeIdentifiers:
    def test_the_type_survives_because_it_is_the_useful_part(self) -> None:
        """Which KIND of knowledge gets read is the analytic question."""
        out = safe_identifier(KNOWLEDGE_HEX)
        assert out.startswith(f"{PROJECT}::knowledge/decision/")

    def test_a_title_slug_never_survives(self) -> None:
        out = safe_identifier(KNOWLEDGE_SLUG)
        assert "adding-a-new-mcp-tool" not in out
        assert "telemetry-steps" not in out
        assert out.startswith(f"{PROJECT}::knowledge/note/")

    def test_the_same_entry_always_yields_the_same_identifier(self) -> None:
        """Without this the access aggregate cannot count anything."""
        assert safe_identifier(KNOWLEDGE_SLUG) == safe_identifier(KNOWLEDGE_SLUG)

    def test_two_entries_do_not_collide(self) -> None:
        assert safe_identifier(KNOWLEDGE_HEX) != safe_identifier(KNOWLEDGE_SLUG)

    def test_a_reader_can_rejoin_by_hashing_a_candidate(self) -> None:
        """The property that makes a hashed tail usable rather than a dead end."""
        recorded = safe_identifier(KNOWLEDGE_SLUG)
        assert safe_identifier(KNOWLEDGE_SLUG) == recorded


class TestEntityIdentifiers:
    @pytest.mark.parametrize("fqn", [ENTITY_FILE, ENTITY_CLASS])
    def test_a_code_entity_is_not_recorded_at_all(self, fqn: str) -> None:
        """The roadmap's acceptance, satisfied maximally rather than by hashing."""
        assert safe_identifier(fqn) == "", (
            f"a code-entity FQN produced an identifier: {safe_identifier(fqn)!r}"
        )

    @pytest.mark.parametrize("fqn", [ENTITY_FILE, ENTITY_CLASS])
    def test_no_fragment_of_a_path_survives(self, fqn: str) -> None:
        out = safe_identifier(fqn)
        for fragment in ("ui/src", "ChatInput", "graph_service", "Neo4jRepository", "ai-council"):
            assert fragment not in out


class TestConventionIdentifiers:
    def test_a_convention_slug_is_hashed_like_a_title(self) -> None:
        """A convention name is authored project content, same as a title."""
        out = safe_identifier(CONVENTION_FQN)
        assert "no-smart-api-gateway" not in out
        assert out.startswith(f"{PROJECT}::convention/")


class TestBranchNames:
    @pytest.mark.parametrize(
        "branch",
        ["feat/ACME-4412-customer-migration", "main", "release/2026-08-acme"],
    )
    def test_a_branch_name_is_never_emitted_even_hashed(self, branch: str) -> None:
        """Not "hashed instead" — absent.

        A hash of a branch name is still a per-branch identifier, and the rule
        (ADR-061) is that branch names do not reach telemetry at all. Presence was
        always reported instead, as `branch_provided`. This now falls out of the
        same check that drops bare entity FQNs: no `::`, no record.
        """
        assert safe_identifier(branch) == "", (
            f"a branch name produced an identifier: {safe_identifier(branch)!r}"
        )


class TestExtractionFromRenderedOutput:
    """The extractor sees the rendered answer, so that is where ids come from."""

    def test_it_finds_knowledge_entries_and_hashes_their_tails(self) -> None:
        rendered = (
            f"<knowledge>\n  <entry><fqn>{KNOWLEDGE_SLUG}</fqn></entry>\n"
            f"  <entry><fqn>{KNOWLEDGE_HEX}</fqn></entry>\n</knowledge>"
        )
        ids = safe_identifiers_from_rendered(rendered)

        assert len(ids) == 2
        joined = " ".join(ids)
        assert "adding-a-new-mcp-tool" not in joined
        assert "knowledge/note/" in joined
        assert "knowledge/decision/" in joined

    def test_an_entity_fqn_in_an_attribute_is_dropped_not_hashed(self) -> None:
        rendered = f'<check>\n  <example fqn="{ENTITY_CLASS}" score="0.9">x</example>\n</check>'
        ids = safe_identifiers_from_rendered(rendered)

        assert ids == [], f"a code-entity FQN was harvested: {ids}"

    def test_it_deduplicates_so_a_repeat_is_not_double_counted(self) -> None:
        rendered = f"<a><fqn>{KNOWLEDGE_HEX}</fqn><fqn>{KNOWLEDGE_HEX}</fqn></a>"
        assert len(safe_identifiers_from_rendered(rendered)) == 1

    def test_it_is_bounded_so_one_answer_cannot_flood_an_event(self) -> None:
        rendered = "".join(
            f"<fqn>{PROJECT}::knowledge/note/{i:032x}</fqn>" for i in range(500)
        )
        ids = safe_identifiers_from_rendered(rendered)
        assert 0 < len(ids) <= 50, f"unbounded identifier list: {len(ids)}"

    def test_prose_that_merely_looks_like_an_fqn_is_not_harvested(self) -> None:
        """A knowledge BODY can quote a path; that is content, not a delivery."""
        rendered = "<entry><content>see file/ai-council/README.md for details</content></entry>"
        ids = safe_identifiers_from_rendered(rendered)
        assert not ids, f"harvested an id out of prose: {ids}"

    def test_an_answer_with_no_identifiers_yields_none(self) -> None:
        assert safe_identifiers_from_rendered("<result>nothing here</result>") == []


class TestTheIdentifierSaysWhichKINDItNames:
    """A reader that resolves only one kind must be able to see the others coming.

    `safe_identifier` keeps the kind segment on purpose — the module docstring says
    so — because knowledge and conventions travel the same field and only the
    identifier distinguishes them afterwards. Nothing exposed that segment, so every
    reader that cared had to re-parse the string, and the one that did not re-parse
    it labelled conventions with its own failure instead (the rule recorded in
    `A zero from inability is indistinguishable from a zero from observation`:
    *a matcher must declare which kinds of identifier it can resolve, and REJECT an
    input containing others rather than labelling them zero*).
    """

    def test_a_knowledge_identifier_names_its_kind(self) -> None:
        pid = "a1000000-0000-4000-8000-000000000001"
        safe = safe_identifier(f"{pid}::knowledge/decision/some-decision")
        assert identifier_kind(safe) == "knowledge"

    def test_a_convention_identifier_names_a_different_kind(self) -> None:
        """The discriminating input: a convention survives `safe_identifier` too.

        Both kinds are recordable, so a reader handed the pair cannot tell them
        apart by whether the identifier is well-formed — only by this segment.
        """
        pid = "a1000000-0000-4000-8000-000000000001"
        safe = safe_identifier(f"{pid}::convention/never-truncate-a-convention")
        assert safe, "a convention identifier is recordable — the premise of the test"
        assert identifier_kind(safe) == "convention"

    def test_a_string_that_is_not_an_identifier_names_no_kind(self) -> None:
        """Empty, not a guess. `safe_identifier` returns "" for what it refuses."""
        assert identifier_kind("") == ""
        assert identifier_kind("feat/ACME-4412-customer-migration") == ""


class TestAPrefixedCodeEntityIsRefusedByItsKind:
    """KR-53: the refusal of a code entity is held by the identifier rule itself.

    The rule used to refuse only what had no `<pid>::`, and relied on every formatter
    stripping the project prefix from entity FQNs. When a tool answer carried one with
    the prefix (`fqn="<pid>::java_function/…"`), it was recorded with a hashed tail —
    17 such addresses sat in `knowledge_access_daily` on the stand on 2026-11-18 (defect
    `knowledge/note/dbc057a0abc14e76b60f49450b9d98a5`). An unkeyed hash of a known path is
    recovered by hashing candidate paths, so "hashed" is not "not recorded".
    """

    @pytest.mark.parametrize(
        "fqn",
        [
            f"{PROJECT}::{ENTITY_CLASS}",
            f"{PROJECT}::{ENTITY_FILE}",
            f"{PROJECT}::java_function/org.keycloak.services.resources.RealmsResource.getRealm",
            f"{PROJECT}::java_class/org.keycloak.models.RealmModel",
            f"{PROJECT}::java_file/services/src/main/java/org/keycloak/Foo.java",
            # The kind is the first segment after the separator, whatever the tail says.
            f"{PROJECT}::python_class/a.b::knowledge/note/x",
        ],
    )
    def test_a_code_entity_with_the_project_prefix_is_not_recorded(self, fqn: str) -> None:
        assert safe_identifier(fqn) == "", (
            f"a prefixed code-entity FQN produced an identifier: {safe_identifier(fqn)!r}"
        )

    def test_one_harvested_from_an_answer_is_dropped(self) -> None:
        rendered = (
            f'<usages>\n  <usage fqn="{PROJECT}::java_function/org.keycloak.Foo.bar"/>\n'
            f"  <entry><fqn>{KNOWLEDGE_HEX}</fqn></entry>\n</usages>"
        )
        assert safe_identifiers_from_rendered(rendered) == [safe_identifier(KNOWLEDGE_HEX)]

    @pytest.mark.parametrize(
        ("fqn", "kind"),
        [(KNOWLEDGE_HEX, "knowledge"), (KNOWLEDGE_SLUG, "knowledge"), (CONVENTION_FQN, "convention"),
         (f"{PROJECT}::convention/must/a-typed-convention", "convention")],
    )
    def test_knowledge_and_conventions_are_recorded_as_before(self, fqn: str, kind: str) -> None:
        """The control: the kinds the product reads back still survive, kind segment intact."""
        safe = safe_identifier(fqn)
        assert safe, f"{fqn!r} is a {kind} address and must be recorded"
        assert identifier_kind(safe) == kind

    @pytest.mark.parametrize(
        "fqn",
        [
            # KR-50's traps: each fails the address grammar, so none may be recorded.
            "a1000000-c4a5-4eaa-bd2c-0ede9ecb1f2::knowledge/note/x",  # a 35-character id
            "p1::knowledge/note/x",
            f"{PROJECT}::Knowledge/note/x",
            f"{PROJECT}:knowledge/note/x",
            f"{PROJECT}::knowledge/",
            f"{PROJECT}::convention/",
        ],
    )
    def test_what_the_grammar_does_not_call_knowledge_or_a_rule_is_not_recorded(self, fqn: str) -> None:
        assert safe_identifier(fqn) == ""

    def test_the_recordable_kinds_are_named_beside_the_grammar(self) -> None:
        from ai_council_shared.telemetry.identifiers import RECORDABLE_KINDS

        assert set(RECORDABLE_KINDS) == {"knowledge", "convention"}
