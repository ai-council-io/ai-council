"""A bundle's references to code are rewritten into the TARGET project's repository names.

FQNs and paths carry the repository's directory name (`file/keycloak/services/…`,
`keycloak.js.apps…`, `keycloak/services/…`). Before this module the import rekeyed only the
`<project_id>::` prefix, so importing a keycloak bundle into a project whose repository is
`keycloak-bench` left 4 775 document references, 254 `affected_patterns` and 225
`provenance_files` pointing at a repository the target does not have — measured 2026-10-23 —
and nothing in the import's answer said so.

Every case here is one where the old behaviour (no translation) answers differently. The
nested cases are the reason the translation reads EVIDENCE rather than position: keycloak's own
Java sources live under `org/keycloak/…`, and v2rayN's repository `v2rayN` holds a directory
`v2rayN/` — both measured on the stand.
"""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

from ai_council_shared.export.envelope import (
    ExportRepository,
    ExportSource,
    build_export_envelope,
)
from ai_council_shared.export.parser import (
    ImportedConvention,
    ImportedKnowledgeEntry,
    ImportedRepository,
    ParsedBundle,
    parse_bundle,
)
from ai_council_shared.export.repositories import (
    RepositoryMapping,
    TargetReach,
    map_repositories,
    readings_to_judge,
    translate_bundle,
)

PID = "11111111-1111-1111-1111-111111111111"


def _repo(name: str, url: str = "") -> ImportedRepository:
    return ImportedRepository(name=name, canonical_url=url)


def _entry(
    patterns: list[str],
    documents: list[str] | None = None,
    provenance: list[str] | None = None,
) -> ImportedKnowledgeEntry:
    return ImportedKnowledgeEntry(
        fqn=f"{PID}::knowledge/note/abc",
        type="note",
        title="t",
        content="c",
        format="markdown",
        tags=[],
        affected_patterns=patterns,
        author_emails=[],
        created_at="2026-10-23T00:00:00Z",
        updated_at="2026-10-23T00:00:00Z",
        deleted_at="",
        is_draft=False,
        provenance_files=provenance or [],
        document_target_fqns=[f"{PID}::{d}" for d in documents or []],
    )


def _rule(
    conditions: dict[str, object] | None,
    bindings: list[str] | None = None,
    globs: list[str] | None = None,
) -> ImportedConvention:
    return ImportedConvention(
        fqn=f"{PID}::convention/r",
        name="r",
        description="d",
        severity="must",
        category="architecture",
        binding_conditions=conditions,
        scope="path" if globs else "entity",
        enabled=True,
        author_emails=[],
        created_at="2026-10-23T00:00:00Z",
        updated_at="2026-10-23T00:00:00Z",
        is_draft=False,
        path_globs=globs or [],
        binding_target_fqns=[f"{PID}::{b}" for b in bindings or []],
    )


def _bundle(
    *,
    knowledge: list[ImportedKnowledgeEntry] | None = None,
    conventions: list[ImportedConvention] | None = None,
) -> ParsedBundle:
    return ParsedBundle(
        format_version="1.3",
        exported_at="2026-10-23T00:00:00Z",
        exporter_mode="user_export",
        exporter_version="1",
        source_project_id=PID,
        source_project_name="keycloak",
        source_canonical_url="https://github.com/keycloak/keycloak.git",
        exported_count={},
        authors=[],
        conventions=conventions or [],
        knowledge_entries=knowledge or [],
        source_repositories=[_repo("keycloak")],
    )


RENAME = RepositoryMapping(renames={"keycloak": "keycloak-bench"}, unmapped=(), named=True)


def _patterns_after(entry: ImportedKnowledgeEntry) -> list[str]:
    return translate_bundle(_bundle(knowledge=[entry]), RENAME).bundle.knowledge_entries[0].affected_patterns


# --- which repository of the target a bundle's repository is ---------------------------------


def test_a_repository_of_the_same_name_is_the_same_repository() -> None:
    mapping = map_repositories([_repo("ai-council")], [_repo("ai-council"), _repo("ui")])
    assert mapping.renames == {}
    assert mapping.unmapped == ()


def test_the_same_canonical_url_names_the_target_s_repository() -> None:
    url = "https://gl.example.com/team/svc.git"
    mapping = map_repositories([_repo("svc", url)], [_repo("svc-2", url), _repo("other")])
    assert mapping.renames == {"svc": "svc-2"}


def test_one_unmatched_repository_on_each_side_is_a_pair() -> None:
    mapping = map_repositories(
        [_repo("keycloak", "https://github.com/keycloak/keycloak.git")],
        [_repo("keycloak-bench", "local://542771ab")],
    )
    assert mapping.renames == {"keycloak": "keycloak-bench"}
    assert mapping.unmapped == ()


def test_two_unmatched_repositories_are_not_guessed() -> None:
    mapping = map_repositories([_repo("a"), _repo("b")], [_repo("x"), _repo("y")])
    assert mapping.renames == {}
    assert mapping.unmapped == ("a", "b")


def test_a_target_without_repositories_leaves_every_source_repository_unmapped() -> None:
    mapping = map_repositories([_repo("keycloak")], [])
    assert mapping.unmapped == ("keycloak",)


def test_a_bundle_that_names_no_repositories_is_said_to_name_none() -> None:
    mapping = map_repositories(None, [_repo("keycloak-bench")])
    assert mapping.named is False
    assert mapping.renames == {}


# --- patterns: the evidence of what they matched in the source decides -----------------------


def test_a_file_fqn_pattern_is_renamed() -> None:
    entry = _entry(
        ["file/keycloak/services/src/A.java"], documents=["file/keycloak/services/src/A.java"],
    )
    assert _patterns_after(entry) == ["file/keycloak-bench/services/src/A.java"]


def test_a_repository_qualified_path_pattern_is_renamed() -> None:
    entry = _entry(["keycloak/services/src/A.java"], documents=["file/keycloak/services/src/A.java"])
    assert _patterns_after(entry) == ["keycloak-bench/services/src/A.java"]


def test_a_dotted_pattern_is_renamed() -> None:
    entry = _entry(
        ["keycloak.js.apps.admin-ui.Login"],
        documents=["ts_function/keycloak.js.apps.admin-ui.Login"],
    )
    assert _patterns_after(entry) == ["keycloak-bench.js.apps.admin-ui.Login"]


def test_an_anchored_regex_pattern_is_renamed() -> None:
    entry = _entry(["^file/keycloak/services/"], documents=["file/keycloak/services/src/A.java"])
    assert _patterns_after(entry) == ["^file/keycloak-bench/services/"]


def test_a_pattern_that_matched_a_nested_directory_keeps_its_words() -> None:
    # `org/keycloak/services` is a Java package directory inside the repository, not the
    # repository: renaming it would unbind exactly what it bound in the source.
    entry = _entry(
        ["org/keycloak/services/Foo"],
        documents=["file/keycloak/core/src/org/keycloak/services/Foo.java"],
    )
    assert _patterns_after(entry) == ["org/keycloak/services/Foo"]


def test_a_pattern_that_matched_both_readings_keeps_both() -> None:
    entry = _entry(
        ["keycloak/services"],
        documents=[
            "file/keycloak/services/x.java",
            "file/keycloak/core/org/keycloak/services/y.java",
        ],
    )
    assert _patterns_after(entry) == ["keycloak/services", "keycloak-bench/services"]


def test_a_pattern_neither_the_bundle_nor_the_target_can_settle_keeps_both_readings() -> None:
    # Nothing in the bundle says which reading the author meant (it bound nothing in the
    # source), and no target was asked, so neither is thrown away.
    entry = _entry(["keycloak/services/Missing.java"])
    assert _patterns_after(entry) == [
        "keycloak/services/Missing.java", "keycloak-bench/services/Missing.java",
    ]


def test_a_pattern_naming_no_repository_is_left_alone() -> None:
    entry = _entry(
        ["java_class/org.keycloak.Foo", "services/x"],
        documents=["java_class/org.keycloak.Foo", "file/keycloak/services/x.java"],
    )
    assert _patterns_after(entry) == ["java_class/org.keycloak.Foo", "services/x"]


def test_a_longer_name_sharing_the_prefix_is_not_a_repository() -> None:
    entry = _entry(["keycloak-js/x"], documents=["file/keycloak/keycloak-js/x.ts"])
    assert _patterns_after(entry) == ["keycloak-js/x"]


# --- paths and globs carry no evidence of their own: unasked, both readings travel ----------


def test_a_cited_file_the_target_cannot_settle_keeps_both_spellings() -> None:
    entry = _entry([], provenance=["keycloak/services/A.java", "services/B.java"])
    after = translate_bundle(_bundle(knowledge=[entry]), RENAME).bundle.knowledge_entries[0]
    assert after.provenance_files == [
        "keycloak/services/A.java", "keycloak-bench/services/A.java", "services/B.java",
    ]


def test_a_path_rule_s_glob_the_target_cannot_settle_keeps_both_spellings() -> None:
    rule = _rule(None, globs=["keycloak/services/**"])
    after = translate_bundle(_bundle(conventions=[rule]), RENAME).bundle.conventions[0]
    assert after.path_globs == ["keycloak/services/**", "keycloak-bench/services/**"]


# --- what the bundle cannot settle, the target's own code does ------------------------------
#
# Measured on the keycloak bundle 2026-10-23 (knowledge/note/dbbbb6dd6a2d4f2f8c2c616130b88f25):
# with no target to ask, 18 patterns and 555 cited paths travelled in a reading that names
# nothing — 330 of them with `org/keycloak-bench/` inside a Java source path.


def _after(entry: ImportedKnowledgeEntry, reach: TargetReach) -> ImportedKnowledgeEntry:
    return translate_bundle(_bundle(knowledge=[entry]), RENAME, reach).bundle.knowledge_entries[0]


def test_a_pattern_the_bundle_cannot_settle_keeps_the_reading_the_target_reaches() -> None:
    entry = _entry(["keycloak/services/Late.java"])
    reach = TargetReach(
        counts={"keycloak/services/Late.java": 0, "keycloak-bench/services/Late.java": 1},
        holds_code=True,
    )
    assert _after(entry, reach).affected_patterns == ["keycloak-bench/services/Late.java"]


def test_a_cited_file_takes_the_reading_the_target_holds() -> None:
    entry = _entry([], provenance=["keycloak/services/A.java"])
    reach = TargetReach(
        counts={"keycloak/services/A.java": 0, "keycloak-bench/services/A.java": 1}, holds_code=True,
    )
    assert _after(entry, reach).provenance_files == ["keycloak-bench/services/A.java"]


def test_a_nested_package_directory_is_not_renamed_when_the_target_holds_it_as_written() -> None:
    # `org/keycloak/` is keycloak's Java package directory, not the repository.
    entry = _entry([], provenance=["services/src/main/java/org/keycloak/A.java"])
    reach = TargetReach(
        counts={
            "services/src/main/java/org/keycloak/A.java": 1,
            "services/src/main/java/org/keycloak-bench/A.java": 0,
        },
        holds_code=True,
    )
    assert _after(entry, reach).provenance_files == ["services/src/main/java/org/keycloak/A.java"]


def test_a_value_no_reading_of_which_reaches_the_target_keeps_its_own_words() -> None:
    entry = _entry([".*keycloak\\.logout.*"])
    reach = TargetReach(
        counts={".*keycloak\\.logout.*": 0, ".*keycloak-bench\\.logout.*": 0}, holds_code=True,
    )
    assert _after(entry, reach).affected_patterns == [".*keycloak\\.logout.*"]


def test_both_readings_travel_when_the_target_reaches_both() -> None:
    entry = _entry(["keycloak/services"])
    reach = TargetReach(counts={"keycloak/services": 3, "keycloak-bench/services": 7}, holds_code=True)
    assert _after(entry, reach).affected_patterns == ["keycloak/services", "keycloak-bench/services"]


def test_a_glob_takes_the_reading_the_target_reaches() -> None:
    rule = _rule(None, globs=["keycloak/services/**"])
    reach = TargetReach(
        counts={"keycloak/services/**": 0, "keycloak-bench/services/**": 4}, holds_code=True,
    )
    after = translate_bundle(_bundle(conventions=[rule]), RENAME, reach).bundle.conventions[0]
    assert after.path_globs == ["keycloak-bench/services/**"]


def test_a_target_that_holds_no_code_settles_nothing() -> None:
    # Imported before its first analysis, a project reaches nothing with ANY reading — that is
    # not evidence against the rename, and dropping it would unbind the entry once code arrives.
    entry = _entry(["keycloak/services/A.java"])
    reach = TargetReach(
        counts={"keycloak/services/A.java": 0, "keycloak-bench/services/A.java": 0}, holds_code=False,
    )
    assert _after(entry, reach).affected_patterns == [
        "keycloak/services/A.java", "keycloak-bench/services/A.java",
    ]


def test_a_reading_the_target_did_not_count_settles_nothing() -> None:
    entry = _entry(["keycloak/services/A.java"])
    reach = TargetReach(counts={"keycloak-bench/services/A.java": 0}, holds_code=True)
    assert _after(entry, reach).affected_patterns == [
        "keycloak/services/A.java", "keycloak-bench/services/A.java",
    ]


def test_the_bundle_s_own_evidence_is_not_judged_again_by_the_target() -> None:
    entry = _entry(
        ["org/keycloak/services/Foo"],
        documents=["file/keycloak/core/src/org/keycloak/services/Foo.java"],
    )
    reach = TargetReach(counts={"org/keycloak-bench/services/Foo": 5}, holds_code=True)
    assert _after(entry, reach).affected_patterns == ["org/keycloak/services/Foo"]


def test_the_target_is_asked_only_about_what_the_bundle_cannot_settle() -> None:
    entries = [
        _entry(["file/keycloak/A.java"], documents=["file/keycloak/A.java"], provenance=["keycloak/C.java"]),
        _entry(["keycloak/B.java", "services/x"]),
    ]
    asked = readings_to_judge(_bundle(knowledge=entries), RENAME)
    assert sorted(asked) == sorted([
        "keycloak/C.java", "keycloak-bench/C.java", "keycloak/B.java", "keycloak-bench/B.java",
    ])


def test_a_bundle_that_renames_nothing_asks_the_target_nothing() -> None:
    entry = _entry(["keycloak/B.java"])
    unnamed = RepositoryMapping(renames={}, unmapped=(), named=False)
    assert readings_to_judge(_bundle(knowledge=[entry]), unnamed) == []


def test_a_value_the_target_settled_is_counted_as_rewritten_or_unchanged() -> None:
    entries = [_entry(["keycloak/B.java"]), _entry([], provenance=["services/org/keycloak/C.java"])]
    reach = TargetReach(
        counts={
            "keycloak/B.java": 0, "keycloak-bench/B.java": 1,
            "services/org/keycloak/C.java": 1, "services/org/keycloak-bench/C.java": 0,
        },
        holds_code=True,
    )
    report = translate_bundle(_bundle(knowledge=entries), RENAME, reach).report
    assert (report.rewritten, report.kept_both) == (1, 0)


# --- a rule's conditions: its bindings are the evidence -------------------------------------


def test_an_fqn_condition_is_renamed_by_its_bindings() -> None:
    rule = _rule(
        {"operator": "AND", "conditions": [
            {"type": "fqn_match", "pattern": "file/keycloak/services/"},
            {"type": "name_match", "pattern": "^Foo$"},
        ]},
        bindings=["file/keycloak/services/Foo.java"],
    )
    after = translate_bundle(_bundle(conventions=[rule]), RENAME).bundle.conventions[0]
    assert after.binding_conditions == {"operator": "AND", "conditions": [
        {"type": "fqn_match", "pattern": "file/keycloak-bench/services/"},
        {"type": "name_match", "pattern": "^Foo$"},
    ]}


def test_both_readings_of_a_condition_under_or_become_two_conditions() -> None:
    rule = _rule(
        {"operator": "OR", "conditions": [{"type": "fqn_match", "pattern": "keycloak/services"}]},
        bindings=["file/keycloak/services/x.java", "file/keycloak/org/keycloak/services/y.java"],
    )
    after = translate_bundle(_bundle(conventions=[rule]), RENAME).bundle.conventions[0]
    assert after.binding_conditions == {"operator": "OR", "conditions": [
        {"type": "fqn_match", "pattern": "keycloak/services"},
        {"type": "fqn_match", "pattern": "keycloak-bench/services"},
    ]}


# --- what the import is told ----------------------------------------------------------------


def test_the_report_counts_what_was_rewritten_and_what_kept_both_readings() -> None:
    entries = [
        _entry(["file/keycloak/A.java"], documents=["file/keycloak/A.java"]),
        _entry(["keycloak/B.java"], provenance=["keycloak/C.java"]),
    ]
    report = translate_bundle(_bundle(knowledge=entries), RENAME).report
    assert report.rewritten == 1
    assert report.kept_both == 2


def test_references_to_an_unmapped_repository_are_counted_and_left_alone() -> None:
    mapping = RepositoryMapping(renames={}, unmapped=("keycloak",), named=True)
    entry = _entry(["keycloak/A.java", "services/B.java"], documents=["file/keycloak/A.java"])
    result = translate_bundle(_bundle(knowledge=[entry]), mapping)
    assert result.bundle.knowledge_entries[0].affected_patterns == ["keycloak/A.java", "services/B.java"]
    assert result.report.left_on_unmapped == 1


def test_an_identity_mapping_hands_the_bundle_back_untouched() -> None:
    bundle = _bundle(knowledge=[_entry(["keycloak/A.java"])])
    identity = RepositoryMapping(renames={}, unmapped=(), named=True)
    assert translate_bundle(bundle, identity).bundle is bundle


def test_a_record_carries_its_source_identity_after_translation() -> None:
    entry = _entry(["keycloak/A.java"], documents=["file/keycloak/A.java"])
    after = translate_bundle(_bundle(knowledge=[entry]), RENAME).bundle.knowledge_entries[0]
    assert after == replace(entry, affected_patterns=["keycloak-bench/A.java"])


# --- the bundle carries the names, through the real writer and the real reader --------------


def _written(repositories: tuple[ExportRepository, ...]) -> bytes:
    return build_export_envelope(
        source=ExportSource(
            project_id=PID, project_name="keycloak", canonical_url="local://k",
            repositories=repositories,
        ),
        exporter_mode="user_export",
        exporter_version="1",
        exported_at=datetime(2026, 10, 23, tzinfo=UTC),
        conventions=[],
        knowledge_entries=[],
        author_resolver=lambda _ids: {},
    )


def test_the_repositories_a_writer_names_reach_the_reader() -> None:
    parsed = parse_bundle(_written((ExportRepository("keycloak", "https://g/k.git"),)))
    assert parsed.source_repositories == [_repo("keycloak", "https://g/k.git")]


def test_a_bundle_written_before_the_names_reads_as_not_saying() -> None:
    envelope = json.loads(_written(()))
    del envelope["source"]["repositories"]
    envelope["format_version"] = "1.2"
    parsed = parse_bundle(json.dumps(envelope).encode())
    assert parsed.source_repositories is None
    assert map_repositories(parsed.source_repositories, [_repo("x")]).named is False
