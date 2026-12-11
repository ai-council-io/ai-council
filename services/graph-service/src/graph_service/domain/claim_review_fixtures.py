"""Calibration fixtures: entries built from the code graph, whose known answer is true by construction
(KC-2.36, R-KR-51, R-KR-10, ADR-195).

## What it does not do

- Measure the reviewer on prose. A fixture states what the parser read — a declaration's signature,
  the methods a class declares. How the reviewer judges an entry about behaviour, a decision or a
  design is not measured, and it errs on the low side: a reviewer that marks few fixtures wrongly may
  mark more of the base's own entries. So «a second opinion is needed» from fixtures is sound, and
  «not needed» holds for statements the code proves, nothing wider.
- Know its statement is still true when the reviewer reads it. The graph is the base line's analysis,
  which can lag the line or carry a working tree's uncommitted code. A fixture carries its facts — the
  words it rests on, in the file it names (`ai_council_shared.calibration_fixture`) — and the
  orchestrator checks them in the checkout the reviewer stands in, before the reviewer is given the
  entry; a fixture whose facts do not hold there is closed with the reason and scored nothing.
- Prove that a method belongs to the class it names on that commit: membership is the graph's word,
  read when the fixture is drawn; the checkout check sees the words only.
- Speak anything but English, or about tests: the templates are English, and code the analysis marks
  as a test (`is_test`) is never drawn — the base's entries are about the product.
- Place a fixture on the right line of a project of several repositories: every fixture goes on the
  project's first default line, and one about another repository's file is closed unmet at its
  checkout.
- Exist for anyone but the review. `:KnowledgeReviewFixture` is not a `KnowledgeEntry`: no listing,
  search, vector, hook or brief reads it, and it documents nothing. Only its exact address does
  (`GetKnowledge` → `fixture_as_entry`), so a reviewer reading the entry it was given gets the same
  entry. A reader reading blind (`blind_reading`) gets it without its facts — the known answer stays
  with the measurement.

## What it does

`draw_fixtures` reads a bounded sample of the base's functions and classes — never the whole pool —
and makes three kinds of entry of them, each the subject of one code task in the old base's form:
a function as declared (`fixture_holds`), two of the methods of a class that declares more
(`fixture_grown`), and a function with one parameter renamed (`fixture_outdated`). The set writes
each as a node beside its probe (`claim_review_calibration.build_calibration`).
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from ai_council_shared.branch_vocabulary import BRANCH_STATUS_ACTIVE
from ai_council_shared.calibration_fixture import FixtureFact, facts_from_json, facts_to_json

from graph_service.domain.claim_review_queue import (
    FIXTURE_LABEL,
    PROBE_FIXTURE_GROWN,
    PROBE_FIXTURE_HOLDS,
    PROBE_FIXTURE_OUTDATED,
)

if TYPE_CHECKING:
    from collections.abc import Mapping, Sequence

    from graph_service.repository import Neo4jRepository

#: Fixtures of each kind one set draws. A slot answers ~40 tasks an hour (KC-2.0), so the three cost
#: about three hours of one; the margin over `CODE_MEASURABLE_AT` (30) and the control's 15 covers the
#: fixtures the checkout check closes (19 of 400 signatures were not found as the graph writes them,
#: 2026-10-16).
FIXTURE_HOLDS_MAX = 45
FIXTURE_GROWN_MAX = 45
FIXTURE_OUTDATED_MAX = 25
#: How many candidates one draw reads, at most — a bound on the read whatever the base holds.
FUNCTION_SCAN = 4 * (FIXTURE_HOLDS_MAX + FIXTURE_OUTDATED_MAX)
CLASS_SCAN = 4 * FIXTURE_GROWN_MAX
#: Methods a class must declare to be drawn as «grown»: two named, at least one more not.
GROWN_METHODS_AT_LEAST = 3
#: Languages whose parameters are written type first (`int count`): the parameter's name is the last
#: word before a default. Everywhere else the name comes first (`count: int`, `count int`).
_TYPE_FIRST = frozenset({"java", "csharp", "c_sharp", "c", "cpp", "c++"})
_NAME = re.compile(r"[A-Za-z_]\w*")
_NOT_A_PARAMETER = frozenset({"self", "cls", "this", ""})

#: The project's default live lines — a fixture is asked on the first of them. Seeks as
#: `branches.DEFAULT_BRANCHES` says (KR-31): 26 647 store accesses a call on the stand when it read every branch
#: of the installation (2026-11-02).
DEFAULT_LINES_CYPHER = """
// knowledge-review-fixtures:default-lines
MATCH (b:Branch {project_id: $pid})
USING INDEX SEEK b:Branch(project_id, name)
WHERE b.name IS NOT NULL AND b.status = $active AND toLower(toString(coalesce(b.is_default, ''))) = 'true'
RETURN b.fqn AS line_fqn, coalesce(b.incarnation, '1') AS incarnation
ORDER BY b.fqn
"""

#: Functions of the base, outside tests, with a signature — a sample: those whose fingerprint starts
#: with ``$prefix``, read from the project index and cut at ``$scan``.
FUNCTIONS_CYPHER = """
// knowledge-review-fixtures:functions
MATCH (f:Entity {project_id: $pid})
USING INDEX f:Entity(project_id)
WHERE f:Function AND f:BaseEntity AND coalesce(f.ast_fingerprint, '') STARTS WITH $prefix
  AND coalesce(f.signature, '') <> '' AND coalesce(f.file_path, '') <> ''
  AND toLower(toString(coalesce(f.is_test, ''))) <> 'true'
WITH f LIMIT $scan
OPTIONAL MATCH (c:Class)-[:HAS_METHOD]->(f)
RETURN f.fqn AS fqn, f.name AS name, f.file_path AS path, f.signature AS signature,
       coalesce(f.language, '') AS language, coalesce(collect(c.name)[0], '') AS cls
"""

#: Classes of the base, outside tests, that declare enough methods — the same sample, then each one's
#: methods with a signature, in the order they are written. The analysis stores a count and a line as
#: text (`valueType` STRING on every class and function of the stand, 2026-10-16), so both are read
#: through `toInteger`: compared as stored, "4" >= 3 is null and no class is drawn, and "10" sorts
#: before "9".
CLASSES_CYPHER = """
// knowledge-review-fixtures:classes
MATCH (c:Entity {project_id: $pid})
USING INDEX c:Entity(project_id)
WHERE c:Class AND c:BaseEntity AND coalesce(c.ast_fingerprint, '') STARTS WITH $prefix
  AND coalesce(toInteger(c.methods_count), 0) >= $at_least AND coalesce(c.file_path, '') <> ''
  AND toLower(toString(coalesce(c.is_test, ''))) <> 'true'
WITH c LIMIT $scan
MATCH (c)-[:HAS_METHOD]->(m:Function)
WHERE coalesce(m.signature, '') <> ''
WITH c, m ORDER BY coalesce(toInteger(m.start_line), 0), m.name
WITH c, collect({name: m.name, signature: m.signature, fqn: m.fqn}) AS methods
WHERE size(methods) >= $at_least
RETURN c.fqn AS fqn, c.name AS name, c.file_path AS path, coalesce(c.language, '') AS language,
       methods
"""

#: A fixture read by its exact address — what `GetKnowledge` answers when no entry has it.
FIXTURE_CYPHER = f"""
// knowledge-review-fixtures:read
MATCH (x:{FIXTURE_LABEL} {{fqn: $fqn}})
WHERE x.project_id = $pid
RETURN properties(x) AS fixture
"""


@dataclass(frozen=True)
class Fixture:
    """One synthetic entry, as the set writes it beside its probe."""

    fqn: str
    kind: str
    title: str
    content: str
    content_hash: str
    #: The code it is about — the reviewer is told it is bound to these.
    bound: tuple[str, ...]
    facts: tuple[FixtureFact, ...]

    def as_properties(self, *, project_id: str, calibration_fqn: str, written_at: str) -> dict[str, Any]:
        """The node's properties — the shape `fixture_as_entry` reads back."""
        return {
            "fqn": self.fqn, "project_id": project_id, "calibration_fqn": calibration_fqn,
            "kind": self.kind, "title": self.title, "content": self.content,
            "content_hash": self.content_hash, "type": "note", "format": "markdown",
            "bound": list(self.bound), "facts": facts_to_json(self.facts),
            "created_at": written_at, "updated_at": written_at,
        }


def fixture_address(project_id: str, calibration_id: str, subject: str, kind: str) -> str:
    """An address shaped like any note's — a reviewer reading blind must not learn it is measured."""
    digest = hashlib.sha256(f"{calibration_id}\x00{subject}\x00{kind}".encode()).hexdigest()[:32]
    return f"{project_id}::knowledge/note/{digest}"


def _parameters(signature: str) -> tuple[int, int] | None:
    """Where the parameter list of ``signature`` sits — the span inside its first bracket pair."""
    start = signature.find("(")
    if start < 0:
        return None
    depth = 0
    for index in range(start, len(signature)):
        if signature[index] in "([{<":
            depth += 1
        elif signature[index] in ")]}>":
            depth -= 1
            if depth == 0:
                return start + 1, index
    return None


def _split_top_level(text: str) -> list[tuple[int, str]]:
    """``text`` cut at its top-level commas, each piece with where it starts."""
    pieces: list[tuple[int, str]] = []
    depth = begin = 0
    for index, char in enumerate(text):
        if char in "([{<":
            depth += 1
        elif char in ")]}>":
            depth -= 1
        elif char == "," and depth == 0:
            pieces.append((begin, text[begin:index]))
            begin = index + 1
    pieces.append((begin, text[begin:]))
    return pieces


def _parameter_name(piece: str, language: str) -> tuple[int, str] | None:
    """The name a parameter declares, and where in ``piece`` it is — None when none can be told."""
    declaration = piece.split("=", 1)[0]
    names = list(_NAME.finditer(declaration))
    if not names:
        return None
    found = names[-1] if language.lower() in _TYPE_FIRST else next(
        (m for m in names if m.group() not in {"public", "private", "protected", "readonly", "val", "var",
                                               "mut", "final", "const", "ref", "out", "in", "params"}),
        None,
    )
    if found is None or found.group() in _NOT_A_PARAMETER:
        return None
    return found.start(), found.group()


def renamed_parameter(signature: str, language: str) -> str | None:
    """``signature`` with its first named parameter renamed — a declaration the code does not hold.

    None when no parameter can be told apart, or the new name is already in the signature: a renamed
    signature that might still be in the file is no known «outdated».
    """
    span = _parameters(signature)
    if span is None:
        return None
    begin, end = span
    for offset, piece in _split_top_level(signature[begin:end]):
        named = _parameter_name(piece, language)
        if named is None:
            continue
        at, name = named
        for suffix in ("_value", "_arg", "_given"):
            renamed = f"{name}{suffix}"
            if not re.search(rf"\b{re.escape(renamed)}\b", signature):
                where = begin + offset + at
                return signature[:where] + renamed + signature[where + len(name):]
        return None
    return None


def _code(text: str) -> str:
    return f"```\n{text}\n```"


def _file_name(path: str) -> str:
    return path.rsplit("/", 1)[-1]


def _hash(title: str, content: str) -> str:
    return hashlib.sha256(f"{title}\x00{content}".encode()).hexdigest()


def function_fixture(
    row: Mapping[str, Any], *, project_id: str, calibration_id: str, kind: str,
) -> Fixture | None:
    """A function or method as declared (`PROBE_FIXTURE_HOLDS`), or with one parameter renamed
    (`PROBE_FIXTURE_OUTDATED`) — None when it cannot be one."""
    name, path = str(row["name"] or ""), str(row["path"] or "")
    signature, cls = str(row["signature"] or "").strip(), str(row.get("cls") or "")
    if not name or not path or not signature or "\n" in signature:
        return None
    stated = signature
    facts = [FixtureFact(path=path, text=signature, present=True)]
    if kind == PROBE_FIXTURE_OUTDATED:
        renamed = renamed_parameter(signature, str(row.get("language") or ""))
        if renamed is None:
            return None
        stated = renamed
        facts.append(FixtureFact(path=path, text=renamed, present=False))
    if cls:
        facts.append(FixtureFact(path=path, text=f"class {cls}", present=True))
        content = (
            f"`{path}` declares `{name}` as a method of the class `{cls}`, with this signature:\n\n"
            f"{_code(stated)}\n"
        )
    else:
        content = f"`{path}` declares the function `{name}` with this signature:\n\n{_code(stated)}\n"
    title = f"`{name}` in `{_file_name(path)}`"
    return Fixture(
        fqn=fixture_address(project_id, calibration_id, str(row["fqn"]), kind), kind=kind, title=title,
        content=content, content_hash=_hash(title, content), bound=(str(row["fqn"]),), facts=tuple(facts),
    )


def class_fixture(row: Mapping[str, Any], *, project_id: str, calibration_id: str) -> Fixture | None:
    """Two of the methods of a class that declares more (`PROBE_FIXTURE_GROWN`): the text says less
    than the code holds and nothing that is not there — none when the class has too few."""
    name, path = str(row["name"] or ""), str(row["path"] or "")
    methods = [dict(m) for m in row.get("methods") or [] if m and m.get("signature")]
    if not name or not path or len(methods) < GROWN_METHODS_AT_LEAST:
        return None
    named = [m for m in methods if "\n" not in str(m["signature"])][:2]
    if len(named) < 2:  # noqa: PLR2004 — the two methods the text names
        return None
    first, second = str(named[0]["name"]), str(named[1]["name"])
    content = f"The class `{name}` in `{path}` declares the methods `{first}` and `{second}`.\n"
    title = f"`{name}` in `{_file_name(path)}`"
    # The text names the methods, not their parameters: each fact is a declaration up to its opening
    # bracket. The graph keeps a signature without its defaults (`project_root: str | Path | None` where
    # the file says `= None`), so the whole signature closed 13 of 45 true fixtures of the first set.
    facts = (
        FixtureFact(path=path, text=f"class {name}", present=True),
        *(FixtureFact(path=path, text=_declared_as(str(m["signature"])), present=True) for m in named),
    )
    return Fixture(
        fqn=fixture_address(project_id, calibration_id, str(row["fqn"]), PROBE_FIXTURE_GROWN),
        kind=PROBE_FIXTURE_GROWN, title=title, content=content, content_hash=_hash(title, content),
        bound=(str(row["fqn"]), *(str(m["fqn"]) for m in named)), facts=facts,
    )


def _declared_as(signature: str) -> str:
    """A declaration as far as its name goes — `def create_user(` of `def create_user(self, …) -> User`;
    the whole signature when it has no bracket."""
    head, bracket, _ = signature.strip().partition("(")
    return f"{head}{bracket}" if bracket else signature.strip()


def _prefix(calibration_id: str) -> str:
    """The sample's fingerprint prefix — one hex digit, a sixteenth of the pool, from the set's id."""
    return hashlib.sha256(calibration_id.encode()).hexdigest()[0]


async def _sample(
    repo: Neo4jRepository, cypher: str, project_id: str, calibration_id: str, *, scan: int, wanted: int,
    **params: Any,  # noqa: ANN401
) -> list[dict[str, Any]]:
    """A bounded sample of the pool: one sixteenth by fingerprint, all of it when that is too few."""
    rows = await repo.query(cypher, pid=project_id, prefix=_prefix(calibration_id), scan=scan, **params)
    if len(rows) < wanted:
        rows = await repo.query(cypher, pid=project_id, prefix="", scan=scan, **params)
    return rows


def _shared_out(
    functions: Sequence[Mapping[str, Any]], *, project_id: str, calibration_id: str,
) -> list[Fixture]:
    """The sampled functions shared between the two kinds in proportion to what each needs — a small
    base gives both some, rather than all of it to whichever kind is drawn first. A function becomes one
    fixture at most; one with no parameter to rename can only be stated as it is."""
    made: dict[str, list[Fixture]] = {PROBE_FIXTURE_HOLDS: [], PROBE_FIXTURE_OUTDATED: []}
    limits = {PROBE_FIXTURE_HOLDS: FIXTURE_HOLDS_MAX, PROBE_FIXTURE_OUTDATED: FIXTURE_OUTDATED_MAX}
    for row in sorted(functions, key=lambda r: str(r["fqn"])):
        # The kind further behind its share of the target goes first; the other is the fallback.
        order = sorted(limits, key=lambda kind: len(made[kind]) / limits[kind])
        for kind in order:
            if len(made[kind]) >= limits[kind]:
                continue
            fixture = function_fixture(row, project_id=project_id, calibration_id=calibration_id, kind=kind)
            if fixture is not None:
                made[kind].append(fixture)
                break
    return [*made[PROBE_FIXTURE_OUTDATED], *made[PROBE_FIXTURE_HOLDS]]


@dataclass(frozen=True)
class DrawnFixtures:
    """What one draw made, and the line its probes are asked on ("" — the project has none)."""

    line_fqn: str
    incarnation: str
    fixtures: tuple[Fixture, ...]


async def draw_fixtures(repo: Neo4jRepository, project_id: str, calibration_id: str) -> DrawnFixtures:
    """The fixtures of one set: functions as declared and renamed, and classes' methods in part."""
    lines = await repo.query(DEFAULT_LINES_CYPHER, pid=project_id, active=BRANCH_STATUS_ACTIVE)
    if not lines:
        return DrawnFixtures(line_fqn="", incarnation="1", fixtures=())
    functions = await _sample(
        repo, FUNCTIONS_CYPHER, project_id, calibration_id, scan=FUNCTION_SCAN,
        wanted=FIXTURE_HOLDS_MAX + FIXTURE_OUTDATED_MAX,
    )
    fixtures = _shared_out(functions, project_id=project_id, calibration_id=calibration_id)
    classes = await _sample(
        repo, CLASSES_CYPHER, project_id, calibration_id, scan=CLASS_SCAN, wanted=FIXTURE_GROWN_MAX,
        at_least=GROWN_METHODS_AT_LEAST,
    )
    grown = [
        fixture for row in sorted(classes, key=lambda r: str(r["fqn"]))
        if (fixture := class_fixture(row, project_id=project_id, calibration_id=calibration_id)) is not None
    ]
    fixtures.extend(grown[:FIXTURE_GROWN_MAX])
    return DrawnFixtures(
        line_fqn=str(lines[0]["line_fqn"]), incarnation=str(lines[0]["incarnation"] or "1"),
        fixtures=tuple(fixtures),
    )


async def fixture_as_entry(
    repo: Neo4jRepository, project_id: str, fqn: str, *, with_facts: bool,
) -> dict[str, Any] | None:
    """The fixture at ``fqn`` in the shape `knowledge.get_knowledge` answers an entry with — None when
    no fixture has the address. ``with_facts``: hand the facts it rests on (`calibration_facts`) — never
    to a reader reading blind, whom the known answer must not reach."""
    rows = await repo.query(FIXTURE_CYPHER, fqn=fqn, pid=project_id)
    if not rows:
        return None
    fixture = dict(rows[0]["fixture"])
    entry: dict[str, Any] = {
        "fqn": str(fixture.get("fqn") or fqn), "title": str(fixture.get("title") or ""),
        "content": str(fixture.get("content") or ""), "content_hash": str(fixture.get("content_hash") or ""),
        "type": str(fixture.get("type") or "note"), "format": str(fixture.get("format") or "markdown"),
        "tags": [], "affected_patterns": [], "created_at": str(fixture.get("created_at") or ""),
        "updated_at": str(fixture.get("updated_at") or ""),
    }
    if with_facts:
        entry["calibration_facts"] = json.loads(facts_to_json(facts_from_json(fixture.get("facts"))))
    return entry


def fixture_rows(
    fixtures: Sequence[Fixture], *, project_id: str, calibration_fqn: str, written_at: str,
) -> list[dict[str, Any]]:
    """The fixtures as `claim_review_calibration.BUILD_CYPHER` writes them."""
    return [
        fixture.as_properties(project_id=project_id, calibration_fqn=calibration_fqn, written_at=written_at)
        for fixture in fixtures
    ]
