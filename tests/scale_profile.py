"""The largest volumes measured on real installations — and the headroom tests run at.

Project rule (convention "A path whose volume grows with the project is tested at ten times the
largest measured volume"): a path whose input grows with the project is tested at TEN TIMES the
largest volume measured on a real installation. This module is the one place those volumes live.
A test reads its size from here and multiplies by `HEADROOM`; a test that picks its own
convenient size is not held by the rule.

Every number carries the date and the command that measured it. When production grows past a
number, re-measure and raise it here — the tests move with it.

What this module does NOT hold: a number nobody measured. A guess written here would be read as a
measurement by every test that multiplies it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

#: Ten times the largest measured volume. A path that exactly holds today's largest project
#: breaks on the next one, and the largest project we know is smaller than one we will meet.
HEADROOM = 10

#: 2026-12-15: `git ls-files -z` in each local project checkout, excluding paths
#: marked by `is_test_path` and counting by manifest basename. The largest
#: counts for Cargo/npm/Composer were 11 Cargo.toml (tokio), 11 package.json
#: (huge-crm) and 6 composer.json (huge-crm).
L0_MANIFESTS_PER_FORMAT_LARGEST = 11

#: cb8c36dd reproduction, 2026-12-14 on tokio. MCP `find_usages` on
#: `rust_function/tokio.sync.oneshot.channel` with `limit=200, include_tests=true`
#: returned 141 CALLS rows, 131 from test code. This is the measured reproduction target.
TOKIO_ONESHOT_USAGE_ROWS = 141

#: Model keys a host's ``~/.claude/settings.json`` named, at most, on a measured install:
#: five — ``MODEL_KEYS`` in ``ai_council_shared.host_claude`` (``ANTHROPIC_MODEL``, the three
#: ``ANTHROPIC_DEFAULT_*`` and ``CLAUDE_CODE_SUBAGENT_MODEL``). Measured 2026-10-19 on the
#: operator host: ``python -c "from ai_council_shared.host_claude import MODEL_KEYS; print(len(MODEL_KEYS))"``
#: -> 5. NOT a project volume: the review model catalogue is bounded by this FILE, not by the
#: repository, so its ×10 test is about a larger host configuration rather than a larger project.
CLAUDE_MODEL_KEYS = 5

#: Project-scope rules of the largest rulebook on a real installation: 72, the ai_council project
#: on the dev stand. Measured 2026-11-12: ``curl -H "Authorization: Bearer $TOKEN"
#: localhost:8000/api/v1/projects/<id>/conventions/project-scope | jq length`` -> 72 (the
#: production projects measured before, big-crm and huge-crm, held 23). A hook's rules request carries
#: a row per rule the reader's window holds (HK-1.2), so its body grows with this number.
PROJECT_RULES_LARGEST = 72

#: The largest answer of a project summary read graph-service keeps until the project is written
#: (`graph_service.domain.project_read_cache`): 4 592 013 bytes, `GetSmells` of project 12e860e7 on
#: the dev stand. Measured 2026-11-16, read-only, inside the graph-service container over the four
#: projects with the most smells and findings: `len(json.dumps(await quality.get_smells(repo, pid)))`
#: -> 4 236 862 / 4 592 013 / 1 775 829 / 4 558 303; `get_findings` at most 2 786 111; stats, health
#: score, measures and quality scores under 16 KB each.
LARGEST_SUMMARY_PAYLOAD_BYTES = 4_592_013

#: Rows in the largest AI-chat conversation on a real installation: 4 850. Measured 2026-10-21 on
#: production, read-only: ``select max(c) from (select count(*) c from conversation_messages
#: group by conversation_id) s``. A conversation grows with use and nothing prunes it, so the read
#: path is tested at ``PROD_CONVERSATION_ROWS * HEADROOM``. Context: the transcript used to be
#: read whole on every poll, and its head silently fell out of the window past 1 000 rows
#: (``knowledge/note/6c4971f1192541d3b1beaa61bc21805e``).
PROD_CONVERSATION_ROWS = 4_850

#: Accounts in ``users`` of the largest installation measured: 526, the dev stand. Measured
#: 2026-11-24, read-only: ``docker exec ai-council-postgres-1 sh -c 'psql -U "$POSTGRES_USER" -d
#: ai_council -tA -c "select count(*) from users"'`` -> 526. Production was not measured. The
#: upgrade pass that wraps hashes of the older scheme walks this table (ADR-231, OC-6.10).
USERS_ON_THE_INSTALLATION = 526

#: Paths one overlay-rebuild plan named, summed over its plans: 20 204 (keep), keycloak
#: (12e860e7) on the dev stand, five stale overlays, the largest one 10 225. Measured
#: 2026-12-03, read-only, over the 18 retained `branch-sync-12e860e7-…` histories since
#: 2026-11-30: the completed `plan_overlay_recompute_v2` result of the run started
#: 2026-12-01T15:00Z, base64-decoded, `sum(len(p["keep"]) for p in plans)`; ~100 bytes a path on
#: the wire. Runs whose plans held more were refused by Temporal and recorded no result, so the
#: true largest is above this. A branch's difference from its base grows with the repository.
OVERLAY_PLAN_PATHS = 20_204


@dataclass(frozen=True)
class ProjectScale:
    """One installation's largest measured volumes. Each field says where it was measured."""

    name: str
    #: Branches in the repository (refs/remotes/origin).
    branches: int
    #: Files in the largest review run ever dispatched on this project.
    review_files: int
    #: Files in an ordinary merge request.
    typical_mr_files: int
    #: Reviewer calls that run made (two units per sighted call, ADR-139).
    review_calls: int
    #: Enabled conventions by scope.
    entity_rules: int
    project_rules: int
    #: Characters of rule text across the enabled rules, and how many of them are Cyrillic —
    #: which costs 6 bytes a character on Temporal's default JSON wire (``\\uXXXX``), 1 in Latin.
    rule_chars: int
    rule_cyrillic_chars: int
    #: Pairs of branches "S merged into T" the sweep derives from history (ADR-168).
    merge_pairs: int = 0
    #: The SHAPE of the entity-scope rulebook, which decides what a live evaluation on a branch
    #: can skip (ADR-169): conditions across the rules, how many rules are AND (the rest OR), and
    #: how many hold a name condition or a regex with a group or a class — the rules
    #: `mandatory_literal` refused when this was measured, so the prefilter could not narrow them
    #: and they were asked about every file of the branch. Since 2026-09-30 it reads past a group
    #: and a class to the literal outside, so of these only the name conditions stay unnarrowed;
    #: the count is of the shape, which did not change.
    entity_rule_conditions: int = 0
    entity_rules_and: int = 0
    entity_rules_without_literal: int = 0
    #: The diff of the largest review run, as git prints it (UTF-8 bytes), how much of it is
    #: non-ASCII — each such character costs three times its UTF-8 bytes on Temporal's JSON wire
    #: (``\\uXXXX`` for two bytes) — its hunk count, and the largest single file's diff in it.
    review_diff_bytes: int = 0
    review_diff_nonascii_bytes: int = 0
    review_hunks: int = 0
    largest_file_diff_bytes: int = 0
    #: How far the base line had moved between the reviewed branch's cut and the review that
    #: measured it: commits on the base since the fork point, and the files the base changed in
    #: them. A review from the base's TIP put every one of those files into the branch's change
    #: with the sign reversed — big-crm's 270 files where the branch had written 24 (ADR-169).
    base_commits_after_cut: int = 0
    base_files_after_cut: int = 0


#: big-crm (ad000000-5f57-44b1-ad65-f833eccb8d0f), production, measured 2026-09-25/26:
#:
#:   branches        git for-each-ref refs/remotes/origin | wc -l  (clone big-crm)   939
#:   review_files    review-service log 2026-09-25 21:10:24, run 17b294557c0b28c4ecf7ba9d82e57872:
#:                   "review group dispatch failed for 199 group(s)", ReviewState selected=270
#:   typical_mr      PROJ-10387: git diff --name-only $(merge-base 4ef529ea^1 796ec23f9) 796ec23f9
#:                   | wc -l  -> 24
#:   rules           MATCH (c:Convention) WHERE c.project_id STARTS WITH 'ad000000…' AND
#:                   toString(coalesce(c.enabled,true))='true' RETURN c.scope, count(c),
#:                   sum(size(c.description))  -> entity 119 / 119 620 chars, project 23 / 19 891
#:   cyrillic        size([ch IN split(c.description,'') WHERE ch >= 'А' AND ch <= 'я'])
#:                   summed over the same rules -> 72 333 of 139 511
#:   rule shape      2026-09-26, read-only: MATCH (c:Convention) WHERE c.project_id STARTS WITH
#:                   'ad000000' AND coalesce(c.scope,'entity')='entity' AND
#:                   toString(coalesce(c.enabled,true))='true' AND c.deleted_at IS NULL
#:                   RETURN c.binding_conditions -> 119 rows, one of them empty; of the 118:
#:                   110 OR / 8 AND, 374 fqn_match + 13 name_match conditions, and 69 rules with
#:                   a condition whose normalised regex has no `mandatory_literal`
#:                   (groups such as K3(Integration|Unit), classes such as [Vv]ardefs)
#:   review diff     2026-09-26, read-only, in the orchestrator container's clone of big-crm,
#:                   g = git -c safe.directory=*:
#:                   g diff 2c670ecc 796ec23f9 | wc -c                              -> 1 010 628
#:                   g diff 2c670ecc 796ec23f9 | LC_ALL=C tr -d '\000-\177' | wc -c -> 237 840
#:                   g diff 2c670ecc 796ec23f9 | grep -c '^@@'                     -> 507
#:                   per file, sorted: MetadataContract.detailview-rooms-office-retail.md -> 79 606
#:                   (PROJ-10387's own change, from its fork point: 75 309 bytes, 24 files)
#:   base moved      2026-09-27, read-only, the stand's clone of big-crm (a mirror of
#:                   production's), F = g merge-base 4ef529ea^1 796ec23f9 (PROJ-10387's fork point,
#:                   b4d45975): g rev-list --count $F..2c670ecc -> 93 (21 of them first-parent);
#:                   g diff --name-only $F 2c670ecc | wc -l -> 294
BIG_CRM = ProjectScale(
    name="big-crm",
    branches=939,
    review_files=270,
    typical_mr_files=24,
    review_calls=199,
    entity_rules=119,
    project_rules=23,
    rule_chars=139_511,
    rule_cyrillic_chars=72_333,
    entity_rule_conditions=387,
    entity_rules_and=8,
    entity_rules_without_literal=69,
    review_diff_bytes=1_010_628,
    review_diff_nonascii_bytes=237_840,
    review_hunks=507,
    largest_file_diff_bytes=79_606,
    base_commits_after_cut=93,
    base_files_after_cut=294,
)

#: huge-crm (ac000000…), measured 2026-09-25 on the stand's clone and on production (ADR-168):
#:   branches        2 599 (stand clone), 2 591 remote refs (production)
#:   merge_pairs     _merges_from_git on the stand's clone -> 1 020 795
#: Its review and rule volumes were never measured, so they are big-crm's here, not guesses.
HUGE_CRM = ProjectScale(
    name="huge-crm",
    branches=2_599,
    review_files=BIG_CRM.review_files,
    typical_mr_files=BIG_CRM.typical_mr_files,
    review_calls=BIG_CRM.review_calls,
    entity_rules=BIG_CRM.entity_rules,
    project_rules=BIG_CRM.project_rules,
    rule_chars=BIG_CRM.rule_chars,
    rule_cyrillic_chars=BIG_CRM.rule_cyrillic_chars,
    merge_pairs=1_020_795,
    entity_rule_conditions=BIG_CRM.entity_rule_conditions,
    entity_rules_and=BIG_CRM.entity_rules_and,
    entity_rules_without_literal=BIG_CRM.entity_rules_without_literal,
    review_diff_bytes=BIG_CRM.review_diff_bytes,
    review_diff_nonascii_bytes=BIG_CRM.review_diff_nonascii_bytes,
    review_hunks=BIG_CRM.review_hunks,
    largest_file_diff_bytes=BIG_CRM.largest_file_diff_bytes,
    base_commits_after_cut=BIG_CRM.base_commits_after_cut,
    base_files_after_cut=BIG_CRM.base_files_after_cut,
)

@dataclass(frozen=True)
class TicketSourceScale:
    """One ticket source's measured volume (ADR-174)."""

    name: str
    #: Tickets the source holds over its whole history — what an import of "all history"
    #: brings.
    tickets: int
    #: Entries its LISTING returns: the tickets plus whatever it carries that is not one (a
    #: GitHub repository's issue listing returns its pull requests too, in the same order).
    listing_entries: int


#: keycloak/keycloak, the largest ticket source known — measured 2026-09-28 08:54 UTC with the
#: unauthenticated GitHub search API:
#:   curl 'https://api.github.com/search/issues?q=repo:keycloak/keycloak+is:issue&per_page=1'
#:        -> total_count 20 545
#:   curl 'https://api.github.com/search/issues?q=repo:keycloak/keycloak+is:pr&per_page=1'
#:        -> total_count 26 114   (the listing carries both: 46 659 entries)
KEYCLOAK_ISSUES = TicketSourceScale(
    name="keycloak/keycloak", tickets=20_545, listing_entries=20_545 + 26_114,
)

#: keycloak/keycloak, the most OPEN merge requests measured in one repository (ADR-181) — what the
#: merge-request mirror lists on every pass and fetches the heads of when they move. 2026-09-28
#: 19:07 UTC:
#:   curl 'https://api.github.com/search/issues?q=repo:keycloak/keycloak+is:pr+is:open&per_page=1'
#:        -> total_count 512
#:   git ls-remote https://github.com/keycloak/keycloak 'refs/pull/*/head' | wc -l -> 26 155
#:        (every pull request ever opened keeps its head ref: the mirror names heads one by one
#:        and never asks for refs/pull/*)
#: Of the 100 most recently updated that day, 98 were opened from forks.
OPEN_MERGE_REQUESTS = 512

#: The largest Redmine source bound anywhere we measured: git_test's binding on the stand,
#: 2026-09-18 (ADR-112): MATCH (t:Ticket {project_id:'a9000000-…'}) RETURN count(t) -> 116.
REDMINE_LARGEST = TicketSourceScale(name="redmine (git_test)", tickets=116, listing_entries=116)


#: The largest reviewer answer measured, as it sits in the workflow result (encoded bytes of one
#: `run_review_group` result). 2026-09-26, the stand's 40 retained `ReviewGroupsWorkflow`
#: executions: `temporal workflow show -o json`, sum of base64-decoded result payloads of each
#: ActivityTaskCompleted -> max 7 976 B.
REVIEW_REPLY_BYTES = 7_976

#: Temporal's walls on this deployment (Temporal 1.29.7, no dynamic config set), each with the
#: refusal it answers with — two walls, two different sentences:
#:
#:   TEMPORAL_BLOB_LIMIT   `limit.blobSize.error`; INVALID_ARGUMENT "Blob data size exceeds limit."
#:                         (measured 2026-09-09 with a 3 MiB start, KB 2757d7a8)
#:   TEMPORAL_GRPC_LIMIT   the frontend's gRPC receive limit; RESOURCE_EXHAUSTED "grpc: received
#:                         message after decompression larger than max 4194304" (production,
#:                         2026-09-25 21:10:24, a 12 939 026-byte start)
#:   TEMPORAL_HISTORY_LIMIT `limit.historySize.error`, 50 MB by default
TEMPORAL_BLOB_LIMIT = 2 * 1024 * 1024
TEMPORAL_GRPC_LIMIT = 4 * 1024 * 1024
TEMPORAL_HISTORY_LIMIT = 50 * 1024 * 1024
TEMPORAL_BLOB_REFUSAL = "Blob data size exceeds limit."
TEMPORAL_GRPC_REFUSAL = (
    "grpc: received message after decompression larger than max 4194304"
)


def cyrillic_share(scale: ProjectScale) -> float:
    """The share of rule text written in Cyrillic — the SHAPE a volume test must carry."""
    return scale.rule_cyrillic_chars / scale.rule_chars


def rule_text(index: int, *, chars: int, cyrillic: float) -> str:
    """One rule body of *chars* characters with the given Cyrillic share.

    Built from a Russian and an English sentence so the encoded size behaves like a real
    rulebook's: a volume test on ASCII-only rules underestimates the wire by up to six times.
    """
    ru = f"Правило {index}: сервисный слой не вызывает репозиторий напрямую, только через порт. "
    en = f"Rule {index}: a handler never reaches another service's database directly. "
    want_ru = int(chars * cyrillic)
    body = (ru * (want_ru // len(ru) + 1))[:want_ru]
    body += (en * ((chars - want_ru) // len(en) + 1))[: chars - want_ru]
    return body


def diff_lines(target: int, *, nonascii: float, seed: int) -> tuple[str, ...]:
    """Added diff lines of about *target* UTF-8 bytes, *nonascii* of them non-ASCII (Cyrillic).

    The shape a volume test must carry for a diff: a Cyrillic letter is two bytes of UTF-8 and six
    on Temporal's JSON wire, so a generator of ASCII lines would under-read the wire threefold.
    """
    ru = "+    результат = пересчитать(позиция)  # "
    en = "+    value = recompute(position, cache)  # "
    lines: list[str] = []
    size = 0
    wide = 0  # non-ASCII BYTES so far — what the profile counts (`tr -d '\\000-\\177' | wc -c`)
    while size < target:
        take_ru = wide < nonascii * max(size, 1)
        line = f"{ru if take_ru else en}{seed}-{len(lines)}"
        raw = line.encode("utf-8")
        size += len(raw) + 1
        wide += sum(1 for byte in raw if byte > 0x7F)
        lines.append(line)
    return tuple(lines)


def world_path(i: int, extension: str) -> str:
    """File ``i`` of a generated project: ``mod<a>/pkg<b>/File<i>.<extension>``.

    One naming scheme for every world a volume test builds, because the rulebook below binds by
    it — a world named any other way would carry rules that bind nothing and look like a rulebook.
    """
    return f"mod{i % 97}/pkg{i % 13}/File{i}.{extension}"


def entity_rule_conditions(i: int, scale: ProjectScale) -> dict[str, Any] | None:
    """Rule ``i``'s binding conditions, shaped like ``scale``'s rulebook, one block per rule of it.

    Within each block of ``scale.entity_rules`` positions: the first
    ``entity_rules_without_literal`` rules are ORs holding a condition with no provable literal
    (a group, or a name), the last ``entity_rules_and`` of the conditioned ones are ANDs, and the
    rest are ORs of literals; the block's final position holds the rule big-crm has with NO
    conditions (``None``), which only stored edges can deliver — and which the product no longer
    lets anyone write (ADR-140), so a world built through the API leaves it out. Every rule binds
    the files of ``mod<a>/pkg<b>/`` (`world_path`).
    """
    block = scale.entity_rules
    q = i % block
    a, b = i % 97, i % 13
    if q == block - 1:
        return None
    if q >= block - 1 - scale.entity_rules_and:
        return {"operator": "AND", "conditions": [
            {"type": "fqn_match", "pattern": f"mod{a}/"},
            {"type": "fqn_match", "pattern": f"/pkg{b}/"},
        ]}
    conditions: list[dict[str, Any]] = [
        {"type": "fqn_match", "pattern": f"mod{a}/pkg{b}/"},
        {"type": "fqn_match", "pattern": f".*Mod{a}\\.Pkg{b}\\..*"},
    ]
    if q < scale.entity_rules_without_literal:
        conditions.append(
            {"type": "name_match", "pattern": f"^NoSuchFile{i}$"} if q % 5 == 0
            else {"type": "fqn_match", "pattern": f".*/mod{a}/(pkg{b}|lib{b})/.*"},
        )
    else:
        conditions.append({"type": "fqn_match", "pattern": f"/mod{a}/pkg{b}/File"})
    # An OR rule carries three conditions; the profile's remainder goes to the first ones as a
    # fourth, so the total is the measured one rather than a round number near it.
    or_rules = block - 1 - scale.entity_rules_and
    fourth = scale.entity_rule_conditions - 2 * scale.entity_rules_and - 3 * or_rules
    if q < fourth:
        conditions.append({"type": "fqn_match", "pattern": f"mod{a}/pkg{b}/File"})
    return {"operator": "OR", "conditions": conditions}


__all__ = [
    "HUGE_CRM",
    "HEADROOM",
    "LARGEST_TRANSCRIPT",
    "REVIEW_REPLY_BYTES",
    "BIG_CRM",
    "TEMPORAL_BLOB_LIMIT",
    "TEMPORAL_BLOB_REFUSAL",
    "TEMPORAL_GRPC_LIMIT",
    "TEMPORAL_GRPC_REFUSAL",
    "TEMPORAL_HISTORY_LIMIT",
    "TOKIO_ONESHOT_USAGE_ROWS",
    "ProjectScale",
    "TranscriptScale",
    "cyrillic_share",
    "diff_lines",
    "entity_rule_conditions",
    "rule_text",
    "world_path",
]


@dataclass(frozen=True)
class TranscriptScale:
    """The largest Claude Code transcript measured on a machine running the hooks.

    What grows here is the CONVERSATION, not the project: a hook that reads its agent's transcript
    (the rulebook's witness, the window epoch) and the delivery audit read files this long.
    """

    #: Bytes of the largest single transcript file.
    bytes: int
    #: Records (lines) in it.
    records: int
    #: Its longest single record, in bytes — one tool result can be most of a megabyte.
    longest_record_bytes: int


#: This development machine, 2026-09-28 (the largest of 2 193 transcripts written since 09-21):
#:   find ~/.claude/projects -name '*.jsonl' -newermt 2026-09-21 -printf '%s %p\n' | sort -rn | head -1
#:       -> 206 697 833  …/-home-user-projects-ai-council/1a98d39f-….jsonl
#:   wc -l <that file>                                                -> 55 194
#:   awk '{ if (length($0) > m) m = length($0) } END { print m }' <that file> -> 1 215 578
LARGEST_TRANSCRIPT = TranscriptScale(bytes=206_697_833, records=55_194, longest_record_bytes=1_215_578)

#: The most knowledge entries one reader (a session's main agent or one subagent) was shown WHOLE
#: within a day — what the hook's `knowledge-whole` ledger holds and `held` has to say (KC-0.1).
#: The telemetry of this development machine, the seven days to 2026-09-30, 2 003 renders with a
#: render report (read-only, telemetry database)::
#:
#:     -- for each render: distinct `whole` of the same (session, agent) over the 24 h before it
#:     WITH r AS (SELECT session_id, coalesce(payload->>'agent_id','') agent, occurred_at t,
#:                       string_to_array(nullif(payload->>'whole',''),',') whole
#:                FROM client_hook_event WHERE event_type='knowledge_rendered'
#:                  AND occurred_at > now()-interval '7 days') …   -> max 252, p99 246, median 61
#:
#: Over 20 minutes the same query gives max 92. The request carries at most `HELD_MAX_ITEMS`; a
#: reader holding more has its oldest sent again, the repeat direction.
WHOLE_SHOWN_TO_ONE_READER_IN_A_DAY = 252

#: The most distinct knowledge entries a session's MAIN agent was shown whole by the Read hook over
#: the whole session, every compaction included — what the claims check asks the marks of (KC-4.1).
#: The telemetry of this development machine, every render report from 2026-09-08 to 2026-10-09
#: (6 736 renders; read-only, telemetry database)::
#:
#:     WITH r AS (SELECT session_id, coalesce(payload->>'agent_id','') agent,
#:                       unnest(string_to_array(nullif(payload->>'whole',''),',')) fqn
#:                FROM client_hook_event WHERE event_type='knowledge_rendered')
#:     SELECT session_id, count(DISTINCT fqn) FROM r WHERE agent='' GROUP BY 1 ORDER BY 2 DESC
#:       -> 431 (an eleven-day session), 295, 292, 277, 252
#:
#: An entry an MCP read showed whole (the knowledge-read hook) is not in the telemetry, so the true count
#: can be higher; the headroom covers it, and the check names the newest first.
WHOLE_SHOWN_TO_ONE_SESSION = 431

#: The most distinct knowledge entries one reader (session, agent) was shown in ANY form by the Read
#: hook — whole, quoted or named — over its whole session: an upper bound on its `knowledge-shown`
#: ledger, which a compaction empties, and which the hook sends with every file it asks about
#: (HK-1.2). Measured 2026-11-13 on this development machine's telemetry, 13 832 render reports
#: from 2026-09-08 to 2026-11-13, read-only, inside ``ai-council-postgres-1``, database ``telemetry``::
#:
#:     WITH r AS (SELECT session_id, coalesce(payload->>'agent_id','') agent,
#:                       unnest(string_to_array(coalesce(payload->>'whole','') || ',' ||
#:                         coalesce(payload->>'quoted','') || ',' || coalesce(payload->>'named',''), ',')) fqn
#:                FROM client_hook_event WHERE event_type = 'knowledge_rendered')
#:     SELECT count(DISTINCT fqn), max(length(fqn)) FROM r WHERE fqn <> ''
#:     GROUP BY session_id, agent ORDER BY 1 DESC LIMIT 5
#:       -> 1 676, 1 285, 1 063, 1 001, 934; the longest fqn 75 characters
SHOWN_TO_ONE_READER = 1_676
SHOWN_FQN_LONGEST_CHARS = 75

#: The largest knowledge base, its largest entry and its most-documented entity (KC-2.4: the
#: knowledge-review queue holds up to one request per entry, a run carries entry bodies, and the
#: reviewer is told the entries bound to the same code). Measured 2026-10-01 on the local stand,
#: live entries only, read-only, inside ``ai-council-neo4j-1``::
#:
#:     MATCH (k:KnowledgeEntry) WHERE k.deleted_at IS NULL AND k.archived_at IS NULL
#:     RETURN k.project_id, count(*), max(size(coalesce(k.content, ''))),
#:            toInteger(avg(size(coalesce(k.content, '')))) ORDER BY count(*) DESC
#:       -> keycloak 2 230 entries (largest 74 832 chars, mean 2 098);
#:          ai_council 2 115 (largest 410 194, mean 5 577)
#:     MATCH (k:KnowledgeEntry)-[:DOCUMENTS]->(e) WHERE k.deleted_at IS NULL AND k.archived_at IS NULL
#:     WITH e, count(DISTINCT k) AS n RETURN e.fqn, n ORDER BY n DESC LIMIT 1
#:       -> 151, the file graph_service/domain/knowledge.py of ai_council
#:     MATCH (k:KnowledgeEntry)-[:DOCUMENTS]->(e) WHERE k.deleted_at IS NULL AND k.archived_at IS NULL
#:     WITH k, count(DISTINCT e) AS n RETURN k.project_id, max(n), percentileDisc(n, 0.99), avg(n)
#:       -> at most 387 entities documented by one entry (p99 81, mean 10)
#:
#: Re-measured 2026-10-08 with the same queries: keycloak grew to 3 022 entries (largest 74 832,
#: mean 2 043), ai_council 2 217 (largest 410 194, mean 5 570); the most-documented entity 152
#: (the same file); 387 / p99 81 / mean 12.7 per entry. The mean length kept is the larger one
#: measured.
#:
#: Re-measured 2026-10-12 with the first query, read-only: keycloak 3 350 entries (largest 74 832,
#: mean 2 035), ai_council 2 259 (largest 410 194, mean 5 605). The Knowledge page lists them
#: (ADR-203), so the page's listing is held at ten times this number too.
#:
#: Re-measured 2026-11-17 15:33Z with the first query, read-only (KR-51): a copy of keycloak
#: (227acd26…) 3 498 live entries (largest 74 832, mean 2 014); ai_council 3 431 live.
#: The most distinct hashed addresses ONE session's feed carries — what the MCP Live timeline
#: asks rag-service to resolve back to titles (ADR-205). Both halves count: the rows of the
#: session's own MCP calls (`delivered_knowledge`) and the rows its hooks filed (`recalled` and
#: the four render tiers). Measured 2026-10-15 on the local stand, read-only, inside
#: ``ai-council-postgres-1``, database ``telemetry``::
#:
#:     with t as (select jsonb_array_elements_text(delivered_knowledge) a from mcp_tool_call
#:                where session_id like '<session>%' and delivered_knowledge is not null),
#:          h as (select unnest(string_to_array(coalesce(payload->>'recalled','')||','||
#:                coalesce(payload->>'whole','')||','||coalesce(payload->>'quoted','')||','||
#:                coalesce(payload->>'named','')||','||coalesce(payload->>'not_shown',''), ',')) a
#:                from client_hook_event where session_id like '<session>%')
#:     select count(distinct a) from (select a from t union all select a from h) u where a <> ''
#:       -> 1 937 for the largest session (782 from its calls, 1 701 from its hooks, overlapping)
#:
#: Per-session maxima of each half, same measurement: 782 call addresses, 1 701 hook addresses.
#: The NULL-session bucket holds 4 759 and is NOT one session — it is every unattributed call
#: together, so it is not this number.
ADDRESSES_IN_ONE_SESSION_FEED = 1_937

#: The most ROWS one session's feed carries — what the MCP Live timeline asks for and what the
#: page bound exists for (ADR-205, amendment 2026-10-15). Both halves of a Claude Code session
#: count, because the feed merges them: tool calls under the MCP transport's id, hook events
#: under the client's, joined through `session_link`. Measured 2026-10-15 on the local stand,
#: read-only, inside ``ai-council-postgres-1``, database ``telemetry``::
#:
#:     with raw as (
#:       select session_id sid, 'tool' src from mcp_tool_call
#:         where session_id is not null and session_id <> ''
#:       union all
#:       select session_id sid, 'hook' src from client_hook_event
#:         where session_id is not null and session_id <> '')
#:     select coalesce(sl.client_session_id, r.sid) grp, count(*) n,
#:            sum((src='tool')::int) tool, sum((src='hook')::int) hook
#:       from raw r left join session_link sl
#:         on sl.mcp_session_id = r.sid or sl.client_session_id = r.sid
#:      group by 1 order by n desc limit 4
#:       -> 8 658 for the largest session (1 177 calls, 7 481 hook rows); then 3 620, 3 597, 2 811
#:
#: The empty-session bucket holds 8 844 rows and is NOT one session — it is every call nobody
#: attributed, together, so it is not this number.
ROWS_IN_ONE_SESSION_FEED = 8_658

KNOWLEDGE_ENTRIES_LARGEST_BASE = 3_498
#: Every entry one project STORES — deleted, archived, provisional and drafts too: what a read that seeks a
#: project's entries by its index finds before it filters them (the requirement coverage report, KR-51), and
#: their bodies together. Measured on the local stand, read-only, inside ``ai-council-neo4j-1``::
#:
#:     MATCH (k:KnowledgeEntry) WITH k.project_id AS project, count(*) AS stored,
#:       sum(coalesce(k.content_chars, 0)) AS chars RETURN project, stored, chars ORDER BY stored DESC LIMIT 3
#:       -> 2026-11-18 05:53Z: ai_council 6 155 entries (2 194 of them deleted), 61 753 645 characters; the next
#:          two 3 498 / 7 022 155 and 3 498 / 7 047 577 (KR-53 raised the entry count only)
#:       -> 2026-11-17 15:34Z: ai_council 4 162 entries, 50 631 523 characters; the largest entry 7 618 483
#:          characters, deleted; the largest live 1 191 008. That run wrote the order as ``ORDER BY 3 DESC``, which
#:          Cypher reads as a constant, not a column: its top three were luck.
#: The jump of 1 993 in a day is one import: 1 921 entries created 2026-11-17 17:00-19:59Z, 1 477 of them deleted in
#: the same hours.
#:
#: The bodies figure is the largest by ITS column — the same statement ending ``ORDER BY chars DESC LIMIT 3``:
#:       -> 2026-11-18 08:56Z: ai_council 6 168 entries, 61 899 090 characters; the next two 1 950 / 10 178 253 and
#:          1 939 / 10 145 239 — other projects than the next two by entries (KR-55 raised the bodies figure only).
KNOWLEDGE_ENTRIES_STORED_LARGEST = 6_155
KNOWLEDGE_BODIES_CHARS_LARGEST = 61_899_090
KNOWLEDGE_ENTRY_LARGEST_CHARS = 410_194
KNOWLEDGE_ENTRY_MEAN_CHARS = 5_605
ENTRIES_DOCUMENTING_ONE_ENTITY = 152
ENTITIES_DOCUMENTED_BY_ONE_ENTRY = 387

#: Entries about files no parser reads (R-KR-56, KC-2.24): such a file is measured whole
#: (`content_fingerprint`), and the review sweep takes each one into the position of every entry
#: documenting it. Measured 2026-10-08 on the local stand, read-only, inside ``ai-council-neo4j-1``,
#: with $parsed = every extension `file_discovery.is_parsed_extension` answers True for::
#:
#:     MATCH (k:KnowledgeEntry)-[:DOCUMENTS]->(f:File)
#:     WHERE k.deleted_at IS NULL AND k.archived_at IS NULL AND NOT toLower(f.extension) IN $parsed
#:     WITH k.project_id AS pid, k, count(DISTINCT f) AS per
#:     RETURN pid, count(k), sum(per), max(per), percentileDisc(per, 0.5), percentileDisc(per, 0.99)
#:       -> ai_council 736 of its 2 217 entries, 2 180 edges, at most 56 per entry (median 2, p99 31);
#:          the next two bases 670 and 638, the same 56
#:     ... WITH f.project_id AS pid, f, count(DISTINCT k) AS by RETURN pid, count(f), max(by)
#:       -> keycloak 554 distinct files (one documented by 43 entries); currency-bench 307 (85)
UNPARSED_FILE_ENTRIES_LARGEST = 736
UNPARSED_FILES_PER_ENTRY_MAX = 56
UNPARSED_FILES_DOCUMENTED_LARGEST = 554

#: Entries bound to a whole part of the code — a source file, a module, a directory, a package — that
#: name none of it (R-KR-57, KC-2.28): the review sweep measures each by the files under its bindings
#: (`claims.stand_in_code`). Measured 2026-10-09 on the local stand, read-only, inside
#: ``ai-council-neo4j-1``, over the positions of every active base line::
#:
#:     MATCH (b:Branch) WHERE b.is_base = 'true' AND b.status = 'active'
#:     MATCH (b)<-[:ANCHORED_IN]-(k:KnowledgeEntry)-[:HAS_CLAIM]->(c:KnowledgeClaim)-[:CLAIMED_ON]->(b)
#:     WHERE <live, reviewable> AND c.verified_fingerprints = '{}' AND <no baseline_files>
#:     OPTIONAL MATCH (k)-[:DOCUMENTS]->(d) WHERE d:Directory OR d:CodeModule OR d:CodePackage OR d:File
#:     ... (d)-[:MAPPED_TO]->(:Directory), (root)-[:CONTAINS*0..12]->(f:File), (d)-[:MAPPED_TO]->(:File)
#:     RETURN b.project_id, count(k), max(files), percentileDisc(files, 0.99), sum(files)
#:       -> at most 150 such entries in a project (ai_council 125, of them 26 bound to nothing);
#:          at most 522 files under one entry (p99 149); at most 1 100 files under a project's
#:          such entries together
WHOLE_PART_ENTRIES_LARGEST = 150
WHOLE_PART_FILES_PER_ENTRY_MAX = 522
WHOLE_PART_FILES_LARGEST = 1_100

#: Requirement tracing (KC-2.13, R-KR-45, `graph_service.domain.requirement_coverage`): the
#: requirements of the largest spec, the tracker items closing them, and the marks naming them in
#: tests. Measured 2026-10-06 — the graph read-only inside ``ai-council-neo4j-1``, the marks by the
#: product's own reader over this repository's files; the requirements re-measured 2026-11-17
#: 11:42Z by the same query (and 58 rows in `GET /api/v1/projects/<ai_council>/requirements/coverage`); the
#: items re-measured 2026-11-17 15:34Z by the rule itself, read-only: every body of ai_council read from the
#: stand and `requirements_named` over it — 32 entries not tagged `requirement` name numbers, all 32 live, 0 of them
#: without one of the four words the old count looked for (KR-51)::
#:
#:     MATCH (k:KnowledgeEntry) WHERE k.tags CONTAINS '"requirement"' AND k.deleted_at IS NULL
#:     RETURN k.project_id, count(*) ORDER BY count(*) DESC LIMIT 1          -> ai_council 58
#:                                                                              (45 on 2026-10-06)
#:     MATCH (k:KnowledgeEntry {project_id: <ai_council>})
#:     WHERE NOT k.tags CONTAINS '"requirement"'
#:       AND (k.content CONTAINS 'Требования:' OR k.content CONTAINS 'Requirements:')
#:     RETURN count(k)                                                       -> 17 (2026-10-06)
#:     requirements_named(k.content) over every entry of ai_council not tagged requirement  -> 32 (2026-11-17)
#:     ai_council_shared.requirements.markers_in over `git ls-files -co --exclude-standard`
#:                                                                           -> 47 files, 152 marks
REQUIREMENTS_LARGEST = 58
REQUIREMENT_ITEMS_LARGEST = 32
MARKED_TEST_FILES_LARGEST = 47
REQUIREMENT_MARKS_LARGEST = 152
#: The files the coverage read scans to tell "read, no marks" from "never read": every base `:File`
#: of a kind a mark can live in (`ai_council_shared.requirements.MARKED_EXTENSIONS`), whatever it
#: holds. Measured 2026-10-06, the graph read-only inside ``ai-council-neo4j-1``::
#:
#:     MATCH (f:File) WHERE NOT f.project_id CONTAINS '::'
#:       AND f.extension IN ['.py','.ts','.tsx','.js','.jsx','.mjs','.cjs','.sh','.bash']
#:     RETURN f.project_id, count(*) ORDER BY count(*) DESC LIMIT 1          -> 8 720
#:
#: Re-measured 2026-11-17 15:34Z with the same query, read-only (KR-51): 9 694 (a4000000…), the next 5 640.
MARKABLE_FILES_LARGEST = 9_694

#: What the knowledge reviewer's measurement draws from (R-KR-20, `claim_review_calibration`): the
#: supersessions a base declares and the pairs the contradiction judge acquitted. Measured 2026-10-06
#: on the local stand, read-only, inside ``ai-council-neo4j-1``::
#:
#:     MATCH (a:KnowledgeEntry)-[c:CONTRADICTS]->(:KnowledgeEntry) WHERE c.source = "declared"
#:     RETURN a.project_id, count(c) ORDER BY count(c) DESC LIMIT 1          -> ai_council 38
#:     MATCH (v:ContradictionVerdict) RETURN v.project_id, count(*)
#:     ORDER BY count(*) DESC LIMIT 1                                        -> northwind-dwh 348
#:
#: The judge is removed since KC-2.21 and its confident acquittals live on as
#: ``:KnowledgeReviewAcquittal`` (a subset of the verdicts counted above, so 348 bounds the pool);
#: re-measure the pool with ``MATCH (v:KnowledgeReviewAcquittal) RETURN v.project_id, count(*)``.
#: Nothing adds to it any more.
DECLARED_SUPERSESSIONS_LARGEST = 38
CONTRADICTION_VERDICTS_LARGEST = 348

#: The review requests one project holds, in every status — what the measurement reads to give each
#: probe its line (the latest request of its entry, `claim_review_calibration.LINES_CYPHER`). They grow
#: with the base's history, not with its size: every change to an entry's code raises one and closes the
#: one standing, so an entry gathers requests for as long as it lives, and nothing deletes one. Measured
#: 2026-11-11 11:56Z on the local stand, read-only (KR-40; 11 513 and 65 an entry on 2026-10-16, KC-2.37;
#: 740 of keycloak on 2026-10-06 was the queue before the old base and the pair tasks)::
#:
#:     MATCH (r:ClaimReviewRequest) WITH r.project_id AS pid, count(*) AS n
#:     RETURN max(n), count(pid), sum(n)                      -> 20 827 (ai_council), 22 projects, 28 666
#:     MATCH (r:ClaimReviewRequest {project_id: <ai_council>}) WITH r.entry_fqn AS e, count(*) AS n
#:     RETURN count(e), max(n), percentileCont(n, 0.5), percentileCont(n, 0.99)    -> 2 819, 238, 4, 34
#:     MATCH (r:ClaimReviewRequest {project_id: <ai_council>})
#:     RETURN r.status, coalesce(r.task, 'code'), count(*)                          -> see below
#:     MATCH (r:ClaimReviewRequest {project_id: <ai_council>}) UNWIND r.reasons AS reason
#:     RETURN reason, count(*)                                                      -> see below
#:
#: Their shape on that project: 2 819 entries; 12 589 obsolete (9 933 code tasks, 2 656 pair tasks), 8 081
#: answered (3 824 and 4 257), 149 that could not be reviewed, 8 failed, none waiting at that minute (1 575
#: on 2026-10-16). By reason (a request may carry two): similar_entry 6 967, borrowed_code_differs 6 371,
#: code_changed 4 439, old_base 2 536, unchecked 248, change_checked_only 244, code_caught_up 117 — since
#: October the pair tasks have overtaken the branches reading an entry on other code.
REVIEW_REQUESTS_LARGEST = 20_827
REVIEW_REQUESTS_PER_ENTRY_MAX = 238

#: The review requests of a whole installation, and how many of them a week holds — what a read of the
#: review's health answers from, against what it reads when it reads every request (KR-40). Measured with
#: the numbers above, the oldest request raised 2026-10-01; by status: 18 130 obsolete, 9 987 answered,
#: 347 pending, 170 that could not be reviewed, 28 failed, 4 leased::
#:
#:     MATCH (r:ClaimReviewRequest) RETURN count(*)                                 -> 28 666
#:     ... WHERE r.raised_at >= <seven days before>                                 -> 1 515
#:     ... WHERE r.obsoleted_at >= <seven days before>                              -> 484
#:     ... WHERE r.answered_at >= <seven days before>                               -> 2 790
#:     ... WHERE r.status IN ['pending', 'leased']                                  -> 351
#:     ... any of the four                                                          -> 3 674
#:
#: (The largest project, the same week: 1 515 raised, 484 closed, 2 790 answered, none waiting — 3 323 of
#: its 20 827.)
REVIEW_REQUESTS_ON_THE_INSTALLATION = 28_666
REVIEW_REQUESTS_INSIDE_A_WEEK = 3_674
#: The same week by what each request did inside it — the four lines of the count above.
REVIEW_REQUESTS_RAISED_IN_A_WEEK = 1_515
REVIEW_REQUESTS_CLOSED_IN_A_WEEK = 484
REVIEW_REQUESTS_ANSWERED_IN_A_WEEK = 2_790
REVIEW_REQUESTS_WAITING = 351

#: The journal of what verdicts did to positions (`ClaimDelta`), on the whole installation and inside a week — what
#: the health read's count of completed checks reads from (KR-40). The journal is never pruned: an undo writes a
#: stamp, not a deletion. Measured 2026-11-12 06:37Z on the local stand, read-only (``$since`` seven days before)::
#:
#:     MATCH (d:ClaimDelta) RETURN count(*), count(CASE WHEN d.applied_at >= $since THEN 1 END)   -> 4 701, 778
CLAIM_DELTAS_ON_THE_INSTALLATION = 4_701
CLAIM_DELTAS_INSIDE_A_WEEK = 778

#: Second opinions recorded on the whole installation (`ClaimReviewComparison`), read by the health per week.
#: Measured with the journal above: 173, none inside the week::
#:
#:     MATCH (c:ClaimReviewComparison) RETURN count(*), count(CASE WHEN c.at >= $since THEN 1 END)   -> 173, 0
REVIEW_COMPARISONS_ON_THE_INSTALLATION = 173

#: The calibration probes one project holds, in every status — what the day's spending reads beside its
#: requests (`claim_review_queue.SPENT_CYPHER`, KR-38). They grow by a set of a few hundred per
#: measurement and are never deleted. Measured 2026-11-10 on the local stand, read-only, and the same on
#: 2026-11-11 (KR-40: no set was drawn in between; 2 162 answered, 344 obsolete, 85 that could not be
#: reviewed, 16 failed)::
#:
#:     MATCH (p:ClaimReviewProbe) WITH p.project_id AS pid, count(*) AS n
#:     RETURN max(n), count(pid), sum(n)                     -> 2 272 (ai_council), 2 projects, 2 607
REVIEW_PROBES_LARGEST = 2_272

#: One project's accumulated review history and open stock on 2026-12-16 06:50 UTC.
#: KQ-0.1 (knowledge/note/2c98d7e2cde648b68b8036548bf322fd) read persisted request/probe rows
#: by project and rebuilt the balance up to the snapshot. The new diagnostics seek a bounded
#: window and open stock even when these retained histories grow.
REVIEW_QUEUE_HISTORY_REQUESTS = 43_934
REVIEW_QUEUE_HISTORY_PROBES = 2_838
REVIEW_QUEUE_OPEN_REQUESTS = 3_742

#: Obsolete work still carrying waiting_for on the stand, 2026-12-14:
#: MATCH (r) WHERE (r:ClaimReviewRequest OR r:ClaimReviewProbe)
#: AND r.status = 'obsolete' AND r.waiting_for IS NOT NULL RETURN labels(r), count(*)
OBSOLETE_REVIEW_REQUESTS_WITH_WAITING_MARK = 709
OBSOLETE_REVIEW_PROBES_WITH_WAITING_MARK = 48

#: What a calibration draws its fixtures from (KC-2.36, `claim_review_fixtures`): the base's functions
#: with a signature, and its classes declaring three methods or more — a sample of each is read, never
#: the whole pool. Measured 2026-10-16 on the local stand, read-only::
#:
#:     MATCH (f:Function) WHERE f:BaseEntity AND coalesce(f.signature, '') <> ''
#:     RETURN f.project_id, count(*) ORDER BY count(*) DESC LIMIT 1          -> keycloak 79 798
#:     MATCH (c:Class)-[:HAS_METHOD]->(m) WHERE c:BaseEntity WITH c.project_id AS p, c, count(m) AS k
#:     WHERE k >= 3 RETURN p, count(c) ORDER BY count(c) DESC LIMIT 1        -> keycloak 6 946
#:
#: (ai_council 43 019 and 3 121; outside tests, 11 188 of its functions.)
#:
#: The draw reads the project index, which holds every other node of the project too; and test code
#: is never drawn, so the share of it decides how far a sample reads. Same day, read-only::
#:
#:     MATCH (e:Entity) USING INDEX e:Entity(project_id) WHERE e.project_id = <keycloak>
#:     RETURN count(e)                                                       -> 139 794
#:     … WHERE f:Function AND f:BaseEntity AND coalesce(f.signature, '') <> ''
#:     RETURN f.project_id, toLower(toString(coalesce(f.is_test, ''))) = 'true', count(*)
#:                                    -> keycloak 31 002 of 79 798 tests, ai_council 31 831 of 43 019
FIXTURE_FUNCTIONS_LARGEST = 79_798
FIXTURE_CLASSES_LARGEST = 6_946
FIXTURE_PROJECT_NODES_LARGEST = 139_794
#: One function in this many is product code where the share is lowest (ai_council: 11 188 of 43 019).
FIXTURE_PRODUCT_CODE_EVERY = 4

#: Knowledge-review requests that ended ``failed`` — the population the hourly sweep asks again when
#: Council's own instrument failed them (`claim_review_queue.reopen_instrument_failures`). Measured on
#: the local stand 2026-10-14 across every project, read-only:
#:
#:     MATCH (r:ClaimReviewRequest {status: 'failed'}) RETURN count(r)                 -> 32
#:
#: (ai_council 17, three other projects 15; 22 of them predate the task field and are never reopened).
FAILED_REVIEW_REQUESTS_LARGEST = 32

#: Pair tasks waiting in one project's knowledge-review queue — what the hourly sweep reads to turn a
#: task asked about the older of its two entries towards the newer (`claim_reviews._reoriented_pairs`).
#: Measured on the local stand 2026-10-15, read-only:
#:
#:     MATCH (r:ClaimReviewRequest {status: 'pending', task: 'pair'})
#:     RETURN r.project_id, count(*) ORDER BY count(*) DESC LIMIT 1                  -> ai_council 478
#:
#: (105 of all 947 pair tasks on the stand had been asked about the older entry.)
PENDING_PAIR_REQUESTS_LARGEST = 478

#: Entries older than a project's first comparing pass (`pairs_since`) that reached a line in one pass
#: of the sweep — their anchors waited for a commit (R-KR-54) and one commit landed them (KR-23).
#: Measured on the local stand 2026-10-29, read-only, for the pass after commit 5c072b5f on stable:
#:
#:     MATCH (k:KnowledgeEntry)-[s:PAIR_SCANNED]->(b:Branch) WHERE b.fqn ENDS WITH '/stable'
#:       AND s.silent = false AND toString(s.scanned_at) STARTS WITH '2026-10-28'
#:       AND toString(k.updated_at) < '2026-10-07T17:04'
#:     RETURN count(*)                                                           -> ai_council 233
#:
#: and 239 anchors of such entries rewritten on stable in the hour before it (the measurement note of
#: KR-23, `knowledge/note/095d4807c29a4362b0de3f4961e88422`) — the larger is the profile.
OLD_ENTRIES_REACHING_A_LINE_IN_ONE_PASS_LARGEST = 239

#: Projects on one installation — what graph-service lists from state-service and checks for a missing
#: default convention on every reconcile pass (`conventions.projects_missing_defaults`, ADR-048
#: amendment 2026-10-15). Measured on the local stand 2026-10-15, read-only:
#:
#:     docker exec ai-council-postgres-1 psql -U council -d ai_council -Atc \
#:       "select count(*) from projects"                                             -> 30
PROJECTS_LARGEST = 30

#: Lines on one installation, every project's and in every status — what a statement starting from the
#: whole `:Branch` label reads on every call, whichever project asked (`claim-reviews:to-pair` before
#: KR-40). Measured 2026-11-11 on the local stand, read-only::
#:
#:     MATCH (b:Branch) RETURN count(b), count(DISTINCT b.project_id)        -> 13 521, 45 projects
#:     MATCH (b:Branch) WITH b.project_id AS pid, count(*) AS n
#:     RETURN max(n), percentileCont(n, 0.5)                                 -> 3 580, 7
BRANCHES_ON_THE_INSTALLATION = 13_521

#: Review's replacements (R-KR-25): how many entries replace one entry on a line, and how long a chain
#: of replacements runs (A replaced by B replaced by C …) — what `claim_delivery.deliver` follows to
#: hand a replacement to the replaced entry's reader. Measured on the local stand 2026-10-14, read-only:
#:
#:     MATCH (n:KnowledgeClaim)-[:SUPERSEDES]->(o:KnowledgeClaim) WITH o, count(n) AS r
#:     RETURN max(r)                                                       -> 1   (11 replaced positions)
#:     MATCH p=(:KnowledgeClaim)-[:SUPERSEDES*1..6]->(:KnowledgeClaim) RETURN max(length(p))  -> 1
REPLACERS_OF_ONE_ENTRY_LARGEST = 1
REPLACEMENT_CHAIN_LONGEST = 1

#: Review's replacements on the whole installation — the edges written before KR-41 without the
#: reviewer's words, which `supersession_wording.complete_supersession_wording` completes at a start.
#: Measured on the local stand 2026-11-11, read-only (two projects; every edge a pair verdict's)::
#:
#:     MATCH (:KnowledgeClaim)-[s:SUPERSEDES]->(:KnowledgeClaim)
#:     RETURN count(s), count(s.delta), count(s.wording)                         -> 91, 91, 0
SUPERSESSION_EDGES_LARGEST = 91

#: The largest knowledge bundle exported from a real project — keycloak on the local stand,
#: 2026-10-23, the bundle whose import a transport deadline cut short at 569 s (ADR-215). Measured on
#: the file `GET /api/v1/projects/<keycloak>/export-knowledge` wrote::
#:
#:     python3 -c "import json,sys; d=json.load(open(sys.argv[1])); k=d['knowledge_entries'];
#:       print(len(d['conventions']), len(k), sum(len(e['documents']) for e in k),
#:             sum(len(e['affected_patterns']) for e in k))" keycloak.json
#:       -> 27 3368 58061 8382                         (22 116 198 bytes)
#:
#: What grows with it on the import road: the entries the run imports one by one, the documents the
#: repository translation reads as evidence, and the patterns it rewrites. The bytes are bounded at
#: the gateway (`_MAX_BUNDLE_BYTES`, 256 MB) and parsed at the call: 0.2 s for these 22 MB.
IMPORT_BUNDLE_CONVENTIONS = 27
IMPORT_BUNDLE_ENTRIES = 3_368
IMPORT_BUNDLE_DOCUMENTS = 58_061
IMPORT_BUNDLE_PATTERNS = 8_382
IMPORT_BUNDLE_BYTES = 22_116_198

#: Of that bundle, the values naming code its own evidence cannot settle — a cited path, a path glob,
#: a pattern that matched nothing in the source — and the distinct readings of them the import asks
#: the TARGET about (`CountPatternReach`, ADR-215 amendment 2026-10-23). Measured offline on the same
#: file, keycloak -> keycloak-bench::
#:
#:     readings_to_judge(parse_bundle(raw), RepositoryMapping(renames={"keycloak": "keycloak-bench"}))
#:       -> 1 308 readings (0.24 s);  translate_bundle(...) with no answer -> kept_both=619
IMPORT_BUNDLE_UNSETTLED_VALUES = 619
IMPORT_BUNDLE_READINGS_TO_JUDGE = 1_308

#: The largest project graph: every node under one project id — its base scope and every
#: ``<id>::overlay/…`` scope — ai_council on the local stand, 2026-09-28 (ADR-180). Measured with
#: the listing the orphan sweep itself reads (read-only, inside ``ai-council-neo4j-1``)::
#:
#:     MATCH (n:Entity) USING INDEX n:Entity(project_id)
#:     WHERE n.project_id IS NOT NULL AND n.project_id <> ''
#:     RETURN split(n.project_id, '::overlay/')[0] AS project_id, count(*) AS nodes
#:     ORDER BY nodes DESC LIMIT 1                                   -> 530 203
#:
#: A project purge deletes this in bounded batches, so what grows with it is the NUMBER of
#: calls the purge activity makes, and the time it runs.
LARGEST_PROJECT_GRAPH_NODES = 530_203

#: What one file speaks for (ADR-186): the entities its ``:File`` node reaches through
#: ``file_scope.CONTENT_EDGES`` — its classes, functions and methods — which every path road now
#: reads its rules and knowledge for. Measured 2026-09-30 on the local stand, every base graph,
#: read-only, inside ``ai-council-neo4j-1``::
#:
#:     MATCH (f:File) WHERE f:BaseEntity
#:     OPTIONAL MATCH (f)-[:CONTAINS|DEFINES|HAS_METHOD*1..5]->(t:Entity)
#:     WITH f, count(DISTINCT t) AS n
#:     RETURN f.project_id, avg(n), max(n), percentileDisc(n, 0.99)
#:
#:   largest file   790   huge-crm/src/include/HTMLPurifier/HTMLPurifier.standalone.php (a3000000…);
#:                        Keycloak 411, ai_council 295
#:   mean per file  10.41 at most (ai_council, 4 496 files); Keycloak 6.35 over 13 449
#:   p99            93 at most (005945cd…); Keycloak 58, ai_council 81
#:
#: One file's road (the Read hook, check_conventions_before_editing, brief_me_on) grows with the
#: largest; a review batch grows with its files times the mean.
FILE_CONTENTS_LARGEST = 790
FILE_CONTENTS_MEAN = 10.41

#: What one node weighs on a bulk write's wire (ADR-190). The analysis sends nodes in batches of
#: ``analysis_worker.storage.BATCH_SIZE`` rows, up to ``storage.NODE_BATCH_CONCURRENCY`` at once,
#: and graph-service decodes each request in one slice of its only event loop — so what a
#: project's size multiplies is the NUMBER of requests, while the slice grows with the bytes a
#: node carries. Measured 2026-09-30 on the local stand, read-only, inside ``ai-council-neo4j-1``,
#: over the stored properties of every code node of the three largest projects (a stored node
#: merges every layer's properties, so it weighs at least what one layer's batch sends)::
#:
#:     MATCH (n:Entity) USING INDEX n:Entity(project_id) WHERE n.project_id IN [<3 ids>]
#:       AND (n:Function OR n:Class OR n:File OR n:CodeModule)
#:     WITH n, reduce(s = 0, k IN keys(n) | s + size(k) + size(toString(n[k])) + 6)
#:             + size(n.fqn) + 60 AS bytes
#:     RETURN n.project_id, count(*), avg(bytes), percentileDisc(bytes, 0.99), max(bytes)
#:
#:   ai_council  55 127 nodes  mean 1 064  p99 1 414  max 3 124
#:   Keycloak   108 645 nodes  mean 1 054  p99 1 375  max 3 676
#:   huge-crm        59 682 nodes  mean   805  p99 1 218  max 1 863
#:
#: The same day, inside ``ai-council-graph-service-1`` (Python 3.11.16), 2 000 method nodes of
#: that shape: betterproto parsed ``BatchUpsertRequest`` in 1 753 ms, ``json.loads`` of the same
#: rows took 7.6 ms (1 290 KiB).
BULK_NODE_WIRE_BYTES = 1_064

#: The largest vector collection (ADR-191, ADR-199): the vector index reconcile reads every point of
#: every searchable collection each pass, page by page, and a move to another embedding model walks
#: one collection three times, so what they grow with is the NUMBER of pages — and the time a pass
#: or a move runs. Measured 2026-10-08 ~20:05Z on the local stand, read-only, against
#: ``ai-council-qdrant-1`` (the collection grows with every analysed project: 341 085 on the morning
#: of 2026-09-30, 475 567 that evening)::
#:
#:     curl -s -X POST localhost:6333/collections/<name>/points/count -d '{"exact": true}'
#:
#:   code_elements          497 903
#:   quality                 44 082
#:   architecture            13 923
#:   architecture_insights   10 003
#:
#: The same four counts came back through vector-service's own exact count
#: (``GET /api/v1/admin/vector-index``, ADR-199) — two roads, one answer.
LARGEST_VECTOR_COLLECTION_POINTS = 497_903

#: JPA entity sources in one project (ADR-204): the data layer reads every file declaring an
#: entity, so what it grows with is the number of such files and the classes in them. Measured
#: 2026-10-13 on keycloak (HEAD 5cbbdebe0), read-only, inside ``ai-council-orchestrator-1``::
#:
#:     cd /clones/<keycloak>/keycloak && grep -rlE "@Entity|@Table|@MappedSuperclass|@Embeddable" . \
#:       | grep -E "\.(java|kt)$" | grep -v /target/ | wc -l                        -> 79 files
#:     … | xargs grep -hoE '@Table\(name\s*=\s*"[A-Za-z_0-9]+"' | sort -u | wc -l  -> 77 tables
#:
#: 75 of the 77 live in ``model/jpa``; two more tables are entities without ``@Table`` in test
#: providers (JPA names them after the entity), so a correct parser reads 79 tables.
JPA_ENTITY_FILES_LARGEST = 79

#: What the JPA parser reads besides the entities (ADR-204): it walks EVERY source file of the
#: language, so it also grows with the classes in the project and with the size of one file.
#: Measured 2026-10-13 on the same keycloak copy (8 598 ``.java`` files outside ``target/``)::
#:
#:     find . -name "*.java" -not -path "*/target/*" -printf "%s\n" | sort -n | tail -1
#:         -> 187 374 bytes (testsuite/.../client/CIBATest.java)
#:     uv run python -c "…jvm_orm._iter_class_units over every file, Counter of names…"
#:         -> 8 922 class declarations, 8 248 distinct names, the most repeated
#:            ``Configuration`` x 48
#:
#: Shape: the repeated simple name is what the superclass lookup (``_parent``) has to choose
#: among, so a test carries it too.
JAVA_FILE_BYTES_LARGEST = 187_374
JAVA_CLASSES_LARGEST = 8_922
JAVA_SIMPLE_NAME_REPEATS_LARGEST = 48

#: What the PHP ORM reader (Doctrine, Eloquent) grows with: the entity files it builds tables from,
#: and the size of one file it masks and walks. Measured 2026-10-30 on the local stand, read-only,
#: inside ``ai-council-orchestrator-1``, over the PHP clones there with ``vendor/`` left out — huge-crm
#: (HEAD 09b2e2455) and big-crm (HEAD 0a456e18d2)::
#:
#:     python3 -  # os.walk over *.php: count, the largest by os.path.getsize, and the files
#:                # matching  #\[\s*(?:\\?Doctrine\\ORM\\Mapping\\|ORM\\)?Entity\b
#:   huge-crm     9 471 files, largest 1 523 508 bytes (src/migrations/AcmeMigrations/Version20260716064711.php),
#:            0 Doctrine entities, 0 Eloquent models
#:   big-crm  17 101 files, largest 1 221 049 bytes, 4 Doctrine entities (users with 44 columns,
#:            phones, files, tus_uploads), 0 Eloquent models
#:
#: Shape: big-crm's ``User`` puts an ``#[ApiProperty(…)]`` carrying arrays before every column, writes
#: each ``#[ORM\Column(…)]`` across lines with ``options: [...]``, and its key attribute ``#[ORM\Id()]``
#: after the column — a test carries that shape.
DOCTRINE_ENTITY_FILES_LARGEST = 4
PHP_FILE_BYTES_LARGEST = 1_523_508

#: What the end-of-turn checklist reads (ADR-206): the Stop hook names the files a turn changed and
#: the server answers with the problems standing in them. Two things grow — the project's problems,
#: which decide what a project-scoped read has to walk, and the paths one checkpoint carries, which
#: the hook caps at twenty (`MOST_FILES` in
#: `council-hooks/src/hooks/completion_check.rs`, newest first; `head -20` in the bash hook).
#:
#: Measured 2026-10-16 on the local stand, read-only, against ``ai-council-neo4j-1`` through the
#: HTTP Query API, keycloak (12e860e7-5b33-4bdf-969b-978719d3c8af)::
#:
#:     MATCH (s:Entity {project_id: $pid}) WHERE s:ArchSmell RETURN count(*)   -> 7 125
#:     MATCH (s:ArchSmell) RETURN count(*)                                     -> 288 788
#:
#: The second number is the shape, not a volume to multiply: it is every problem of the
#: INSTALLATION, and the first read of this road walked all of it to find the 7 125 — there is no
#: index on `ArchSmell.project_id`, only `idx_project_id_entity` on `:Entity(project_id)`, and the
#: node carries both labels. That is what the ten-times test has to keep seeking rather than
#: scanning: `tests/integration/test_a_checkpoint_reads_only_the_problems_of_its_files_neo4j.py`.
PROBLEMS_IN_ONE_PROJECT = 7_125
PROBLEMS_IN_ONE_INSTALLATION = 288_788

#: Paths one checkpoint carries — the hook's own cap, read off `completion-check.sh` 2026-10-16
#: (the program's `MOST_FILES` since HK-3.3).
FILES_IN_ONE_CHECKPOINT = 20

#: What crosses the boundary between analysis-worker and its layer process (ADR-216): every layer
#: of a run, once, from the process that computes it to the one that stores it. keycloak
#: (12e860e7-5b33-4bdf-969b-978719d3c8af, the stand's mirror of keycloak/keycloak), the largest run
#: measured, read 2026-10-23 off the worker logs of 2026-10-22/23::
#:
#:     docker logs ai-council-analysis-worker-{1,2} 2>&1 | grep 'Analysis pipeline finished: project=12e860e7'
#:       -> total_nodes=227203, total_edges=536530            (the whole run)
#:     docker logs ... | grep '\[12e860e7-5b33-4bdf-969b-978719d3c8af\] Layer L3 completed'
#:       -> nodes=100568, edges=359510                        (its largest layer)
#:
#: Shape: a frame carries rows, so what one decode costs is set by the rows' size, not their
#: number — keycloak's L3 rows decode at ~1 ms per 2 000 (measured the same day, three properties
#: on a node). The ten-times test runs ten whole runs' rows, in layers no larger than this one.
@dataclass(frozen=True)
class PipelineScale:
    """One analysis run's rows — the whole run, and its largest layer."""

    name: str
    run_nodes: int
    run_edges: int
    layer_nodes: int
    layer_edges: int


KEYCLOAK_PIPELINE = PipelineScale(
    name="keycloak",
    run_nodes=227_203,
    run_edges=536_530,
    layer_nodes=100_568,
    layer_edges=359_510,
)

#: What ONE layer holds when it is read back from the graph (ADR-220): `load_layer_result` reads a
#: stored layer for a run that resumes or runs a layer alone, and the whole of L8 after an incremental
#: store. keycloak's L3, the largest, read 2026-10-24 through the worker's own
#: `storage.load_layer_result(<keycloak>, "L3_metrics")` in the analysis-worker container (read-only)::
#:
#:     -> 104443 nodes, 359959 edges
#:        one reply a half before ADR-220: 118.4 MB and 171.6 MB, worst loop pause 8 620 ms, 171 s
#:
#: More than the run wrote (`KEYCLOAK_PIPELINE.layer_nodes`): the read takes every node of the layer's
#: labels, `File` nodes from L0 among them. Shape: a stored Function carries ~33 properties as text
#: (metrics, flags, fingerprint), an edge ~6; the widest source has 1 103 outgoing edges::
#:
#:     MATCH (s:Entity)-[r]->() WHERE s.project_id = <keycloak> WITH s, count(r) AS d RETURN max(d)
#:       -> 1103
@dataclass(frozen=True)
class LayerReadScale:
    """One layer read back from the graph: its rows, and the widest source among its edges."""

    nodes: int
    edges: int
    widest_source: int


LARGEST_LAYER_READ_BACK = LayerReadScale(nodes=104_443, edges=359_959, widest_source=1_103)

#: The nodes ONE label holds in ONE project — what a layer store reconciles when it stores that label
#: again. keycloak's `Function`, the largest measured, read 2026-10-24 off the stand's Neo4j::
#:
#:     MATCH (n:Entity {project_id: '12e860e7-5b33-4bdf-969b-978719d3c8af'})
#:     WITH [l IN labels(n) WHERE NOT l IN ['Entity', 'BaseEntity', 'CodeEntity']][0] AS label
#:     RETURN label, count(*) ORDER BY count(*) DESC LIMIT 1
#:       -> "Function", 80040
#:
#: Read back as one reply that is 11.4 MB, which the worker's betterproto decoded in 7.5 s (its image,
#: Python 3.11, measured the same day) — the store that read it is
#: `tests/integration/test_a_layer_store_reads_nothing_back_that_grows_with_the_graph_neo4j.py`'s red.
LARGEST_LABEL_IN_ONE_PROJECT = 80_040

#: The nodes ONE project's vector pass embeds from the graph — every node of a label in
#: `analysis_worker.storage.GRAPH_VECTORIZED_LABELS`. keycloak's, the largest measured, read 2026-10-24
#: off the stand's Neo4j (the list is that registry, printed by the worker's own code)::
#:
#:     MATCH (n:Entity {project_id: '12e860e7-5b33-4bdf-969b-978719d3c8af'})
#:     WHERE any(l IN labels(n) WHERE l IN <sorted(GRAPH_VECTORIZED_LABELS)>)
#:     RETURN count(n)
#:       -> 112379
#:
#: Two more projects on the stand stood near it: 112 064 and 96 543. The pass reads them in pages of 500
#: and lists the stored hashes in pages of 10 000 — `tests/unit/test_analysis_worker/
#: test_a_vector_pass_at_ten_times_the_largest_project_never_holds_the_loop.py`.
LARGEST_VECTORIZED_NODES_IN_ONE_PROJECT = 112_379

#: The findings ONE source holds in ONE project — what a source's findings pass stores as vectors in one
#: list (`external_findings` → `_store_vectors(full_sync=False)`) and reads back before it replaces them.
#: The largest measured, read 2026-10-24 off the stand's Neo4j::
#:
#:     MATCH (f:Finding) WHERE f.project_id IS NOT NULL AND NOT f.project_id CONTAINS '::overlay/'
#:     RETURN f.project_id, f.source, count(*) ORDER BY count(*) DESC LIMIT 5
#:       -> keycloak "ai-council" 7142, ba39dd43 "ai-council" 7137, ai_council "sonarqube" 5953, …
LARGEST_FINDINGS_OF_ONE_SOURCE = 7_142

#: The measures ONE source holds in ONE project — what a source's store builds into nodes beside its
#: findings and replaces on every pull (`external_findings.store_external_findings`). The largest
#: measured, read 2026-10-24 off the stand's Neo4j::
#:
#:     MATCH (m:Measure) WHERE m.project_id IS NOT NULL AND NOT m.project_id CONTAINS '::overlay/'
#:     RETURN m.project_id, m.source, count(*) ORDER BY count(*) DESC LIMIT 4
#:       -> ai_council "sonarqube" 32426, 73943a1b "sonarqube" 12333, keycloak "sonarqube" 10465, …
LARGEST_MEASURES_OF_ONE_SOURCE = 32_426

#: The model findings ONE reviewed line holds — what every review read of a line walks
#: (`review_service.line_findings`). The largest measured, read 2026-10-24 off the stand's Neo4j::
#:
#:     MATCH (s:ReviewState) WITH s.project_id AS scope CALL (scope) {
#:       MATCH (n:Entity) USING INDEX n:Entity(project_id) WHERE n.project_id = scope
#:       RETURN sum(CASE WHEN n:Finding AND n.source_kind = 'model' THEN 1 ELSE 0 END) AS model }
#:     RETURN max(model), sum(model), count(*)
#:       -> 4314, 4412, 47   (47 lines carry review state; 4 412 model findings in all)
#:
#: What a line's read must NOT walk is measured beside it, the same day: 368 441 `:Finding` nodes in
#: the store, and 61 999 nodes in the widest overlay a review state sits in — the code nodes of every
#: file its branch changed.
LARGEST_REVIEW_FINDINGS_OF_ONE_LINE = 4_314

#: The largest single file `store_knowledge_files` is asked to carry: the raw data of the keycloak bench
#: waiting to be moved into the base (knowledge/note/75d0195a2980492e8a8da414fde8c949). Measured
#: 2026-11-12 on the bench disk::
#:
#:     find ~/projects/kc-bench-vm ~/projects/keycloak-bench-vm -type f \( -name '*.diff' -o -name '*.patch' \) \
#:       -not -path '*/.git/*' -printf '%s %p\n' | sort -n | tail -1
#:       -> 553895 .../series/B3-20261030-r2/gnap/diff.patch
#:
#: Shape: a unified diff of a Java change — 11 456 lines, 3 non-ASCII characters, no run of backticks.
LARGEST_KNOWLEDGE_FILE_BYTES = 553_895

#: Live entries of one project longer than one review reads (`knowledge_review.ENTRY_MAX_CHARS`, 160 000
#: characters) — the entries the sweep raises nothing for and counts instead (KR-49). Measured on the stand
#: 2026-11-16 05:56Z, the largest project:
#:
#:     MATCH (k:KnowledgeEntry) WHERE size(coalesce(k.content, '')) > 160000
#:       AND k.deleted_at IS NULL AND k.archived_at IS NULL
#:     RETURN k.project_id, count(k)                                             -> ai_council 27
OVERSIZED_ENTRIES_LARGEST = 27

#: The most knowledge entries one screen names by title and asks review's marks for in one request
#: (KR-47: "Most-read knowledge", "Requirements", a ticket's "Distilled knowledge" — the road
#: `claim_delivery.entry_claims`). The largest is the Requirements panel of ai_council. Measured on the
#: stand 2026-11-16 10:11Z through the gateway, `GET /api/v1/projects/<ai_council>/requirements/coverage`:
#: 58 requirement rows, 0 `items_without_status`, 0 entries under `duplicates` -> 58 titles (89 distinct
#: addresses with the items named only in a count's tooltip; 152 occurrences of "title" in the body).
#: Most-read asks at most 8 (its `limit`), a ticket 1.
REVIEW_CLAIMS_ASKED_LARGEST = 58

#: The most distinct addresses ONE project has in the knowledge-access aggregate — what the read behind
#: "Most-read knowledge" groups, splits into knowledge and the rest, and ranks (KR-50). Measured on the stand
#: 2026-11-17 18:27Z, read-only, inside ``ai-council-postgres-1``, database ``telemetry``::
#:
#:     select split_part(fqn,'::',1), split_part(split_part(fqn,'::',2),'/',1), count(distinct fqn),
#:            count(*), sum(tool_count + hook_count)
#:       from knowledge_access_daily group by 1, 2 order by 3 desc
#:       -> ai_council: knowledge 4 624 addresses (79 885 rows, 615 808 reads), convention 120 (2 927 rows,
#:          85 537 reads), python_class 5 (5 rows, 5 reads); next keycloak, knowledge 3 278
#:
#: Shape: one address in forty is not knowledge, and those are read the most — a convention is delivered on
#: every turn (713 reads on average against 133 for a knowledge entry), which is why a limit applied before the
#: split gave the panel no knowledge rows at all. 17 rows per address on average (82 817 rows).
ACCESS_ADDRESSES_OF_ONE_PROJECT = 4_749
ACCESS_ROWS_OF_ONE_PROJECT = 82_817

#: What the Rust analysis grows with (L1–L3, `l3_metrics/_rust_names.py`): the files it reads, the
#: call sites it resolves, and the glob imports one name lookup may walk. No Rust project is analysed
#: on the stand yet (2026-11-17), so the largest Rust code measured is a clone of tokio
#: (`git clone --depth 1 https://github.com/tokio-rs/tokio`, 1f5eac54, 2026-11-17), read offline::
#:
#:     find . -name '*.rs' -not -path './target/*' | wc -l                                  -> 816
#:     run_analysis(tokio, "p", ["rust"], layers=["L1", "L3"])["L3_metrics"].metadata["calls"]["sites"]
#:                                                                                           -> 33 346
#:     grep -rhoE 'use [a-z_:{}]+::\*' --include=*.rs . | wc -l     -> 132 glob imports in 84 files
#:     grep -rcE '^\s*(pub(\(crate\))? )?use [a-zA-Z_:]+::\*' --include=*.rs . | sort -t: -k2 -n | tail -1
#:                                                                   -> 19 in tokio/tests/async_send_sync.rs
#:
#: Shape: a crate whose modules each import a prelude that re-exports others by glob is the walk a
#: lookup of a name nobody declares takes in full, once per call that names it — a test carries it.
RUST_FILES_LARGEST = 816
RUST_CALL_SITES_LARGEST = 33_346
RUST_GLOBS_IN_ONE_FILE_LARGEST = 19

#: The most tables one project's data layer writes — what an ORM reader of any language holds a test
#: to. Measured on the stand 2026-11-17, read-only, inside ``ai-council-neo4j-1``::
#:
#:     MATCH (t:Table) WITH t.project_id AS p, count(*) AS n RETURN p, n ORDER BY n DESC LIMIT 3
#:       -> a3000000… 229 (huge-crm, DDL), then 79 and 79 (keycloak's JPA)
TABLES_IN_ONE_PROJECT_LARGEST = 229

#: The package dependency graph ONE project hands to `ai_council_plugins.graph_analytics` — the
#: `DEPENDS_ON` edges between packages that L7 (communities) and L8 (betweenness) read. Measured
#: 2026-12-02 on the stand, read-only, inside ``ai-council-neo4j-1``::
#:
#:     MATCH (a:CodePackage)-[r:DEPENDS_ON]->(b:CodePackage)
#:     WITH a.project_id AS p, count(r) AS edges, collect(DISTINCT a.fqn) + collect(DISTINCT b.fqn) AS ends
#:     UNWIND ends AS e WITH p, edges, count(DISTINCT e) AS packages
#:     RETURN p, packages, edges ORDER BY packages DESC LIMIT 3
#:       -> a PHP monolith: 1754 packages, 7235 edges; keycloak: 1000 packages, 11843 edges
#:
#: keycloak is also the most edges of any project on the stand.
#:
#: Shape: the most packages and the most edges come from two different projects; the test takes the
#: larger of each, so its graph is denser than either.
@dataclass(frozen=True)
class PackageGraphScale:
    """One project's package dependency graph: its packages and its DEPENDS_ON edges."""

    nodes: int
    edges: int


LARGEST_PACKAGE_GRAPH = PackageGraphScale(nodes=1_754, edges=11_843)
