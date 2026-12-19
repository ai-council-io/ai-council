"""Check which neighbours of a newly written entry support a merge suggestion.

## What it does not do

- The search reaches only neighbours returned above the answering model's candidate threshold.
- The check recognizes verbatim text and structured file lists. Paraphrases can appear as similar.

## The order of the questions

1. Different `ticket_id=` tags: two tickets, decided without reading anything.
2. The neighbour's body, read through the gateway. Unread: no verdict, declared in the receipt.
3. If both entries list files by sha256, a merge suggestion requires one list to contain the other.
4. Otherwise, a merge suggestion requires one body to appear verbatim on complete lines in the other.
   Shared five-word sequences describe similarity in the receipt (acc68caf).
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from typing import Any, cast

from ai_council_shared.degradation import degraded_marker
from ai_council_shared.embedding_model import model_that_answered
from ai_council_shared.retrieval_floors import likely_duplicate_floor_for_model
from ai_council_shared.vector_collections import KNOWLEDGE_COLLECTION

from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.knowledge_files import listed_file_digests
from mcp_server.knowledge_overlap import MEASURED_BODY_AGREEMENT_FLOOR, body_containment
from mcp_server.tools.formatters import assembled_badge, clean_fqn
from mcp_server.writer_line import ReaderLine
from mcp_server.xml_text import xml_attr, xml_text

logger = logging.getLogger(__name__)

#: How many neighbours the receipt asks for, and so the most bodies one write reads.
NEIGHBOURS = 5


def similarity_query_text(title: str, content: str) -> str:
    """The text the neighbour search is given — and the text the receipt's blind-spot caution is
    judged on, so the caution describes the check that ran rather than the title alone."""
    return f"{title} | {content[:300]}"


@dataclass(frozen=True)
class WrittenEntry:
    """The entry the receipt is about — what every neighbour is compared with."""

    fqn: str
    title: str
    content: str
    tags: list[str]


@dataclass(frozen=True)
class Verdict:
    """Whether a neighbour above the title bar is a copy: ``duplicate`` is ``None`` when the check
    could not judge, and ``why`` says what was found in words the receipt prints."""

    duplicate: bool | None
    why: str
    body_overlap: float | None = None


@dataclass(frozen=True)
class Neighbour:
    """One row of the neighbour search; ``verdict`` is ``None`` below the title bar (not judged)."""

    row: dict[str, Any]
    verdict: Verdict | None


@dataclass(frozen=True)
class NeighbourCheck:
    """The neighbours of a write, the model whose scale their scores are on, and what was not read."""

    neighbours: list[Neighbour]
    model: str
    unread: list[dict[str, str]]


def _ticket_tag(tags: list[str]) -> str:
    """The `ticket_id=…` tag, if the entry carries one: an entry distilled from a ticket is ABOUT that
    ticket, which makes "same subject" decidable without reading either body."""
    for tag in tags:
        if isinstance(tag, str) and tag.startswith("ticket_id="):
            return tag
    return ""


def _different_tickets(mine: list[str], theirs: list[str]) -> Verdict | None:
    mine_tag, theirs_tag = _ticket_tag(mine), _ticket_tag(theirs)
    if mine_tag and theirs_tag and mine_tag != theirs_tag:
        return Verdict(False, f"not a duplicate: a different ticket ({theirs_tag}, this entry {mine_tag})")
    return None


def judge_bodies(new_body: str, other_body: str) -> Verdict:
    """Steps 3 and 4 of the module docstring, on two bodies in hand."""
    new_files, other_files = listed_file_digests(new_body), listed_file_digests(other_body)
    overlap = body_containment(new_body, other_body)
    if new_files is not None and other_files is not None:
        if not new_files & other_files:
            return Verdict(False, "not a duplicate: no file in common by sha256")
        if new_files <= other_files or other_files <= new_files:
            return Verdict(True, "one entry records all files of the other by sha256", overlap)
        return Verdict(False, "both entries list files unique to that entry", overlap)

    new_text, other_text = f"\n{new_body.strip()}\n", f"\n{other_body.strip()}\n"
    if overlap and (new_text in other_text or other_text in new_text):
        return Verdict(True, "one body appears verbatim in the other", overlap)
    if overlap >= MEASURED_BODY_AGREEMENT_FLOOR:
        return Verdict(False, "shared wording without a complete verbatim body match", overlap)
    return Verdict(False, "bodies differ", overlap)


async def _read_body(client: AsyncHTTPClient, project_id: str, fqn: str) -> str | dict[str, str]:
    """The neighbour's body, or the marker naming why it stayed unread — a value, so one unreadable
    neighbour leaves the others judged."""
    try:
        data = await client.get_knowledge(project_id, fqn)
    except Exception as exc:  # noqa: BLE001 - declared in the receipt as an unjudged neighbour
        logger.warning("Reading neighbour %s for the duplicate check failed", fqn, exc_info=True)
        return degraded_marker("likely_duplicates", fqn, exc)
    return str(data.get("content") or "")


async def _judge_candidates(
    client: AsyncHTTPClient, project_id: str, candidates: list[dict[str, Any]], entry: WrittenEntry,
) -> tuple[dict[str, Verdict], list[dict[str, str]]]:
    verdicts: dict[str, Verdict] = {}
    to_read: list[str] = []
    for row in candidates:
        fqn = str(row.get("fqn") or "")
        decided = _different_tickets(entry.tags, cast("list[str]", row.get("tags") or []))
        if decided is not None:
            verdicts[fqn] = decided
        else:
            to_read.append(fqn)
    bodies = await asyncio.gather(*(_read_body(client, project_id, fqn) for fqn in to_read))
    unread: list[dict[str, str]] = []
    for fqn, body in zip(to_read, bodies, strict=True):
        if isinstance(body, dict):
            unread.append(body)
            verdicts[fqn] = Verdict(None, f"not judged: the body could not be read — {body['detail']}")
        else:
            verdicts[fqn] = judge_bodies(entry.content, body)
    return verdicts, unread


async def check_neighbours(
    client: AsyncHTTPClient, project_id: str, entry: WrittenEntry, *, line: ReaderLine,
) -> NeighbourCheck:
    """Search the neighbours of the entry just written, as its writer's ``line`` sees them, and judge those above the
    title bar."""
    # The model whose scale the scores are on is the answer's to say (ADR-199); the registry's only
    # when no answer came back.
    model = model_that_answered("", KNOWLEDGE_COLLECTION)
    try:
        data = await client.find_similar_knowledge(
            project_id, similarity_query_text(entry.title, entry.content), limit=NEIGHBOURS, bar="duplicate",
            line=line,
        )
    except Exception as exc:  # noqa: BLE001 - declared in the receipt, never fatal to the write
        # A duplicate check that did not run is declared (ADR-204): left quiet, the receipt reads
        # exactly like one whose check found no similar entry.
        logger.warning("Similar knowledge search failed for %s", entry.fqn, exc_info=True)
        return NeighbourCheck([], model, [degraded_marker("similar_entries", "", exc)])
    model = model_that_answered(str(data.get("model") or ""), KNOWLEDGE_COLLECTION)
    rows = [r for r in data.get("results", []) if r.get("fqn") != entry.fqn]
    bar = likely_duplicate_floor_for_model(model)
    candidates = [r for r in rows if float(cast("Any", r.get("score", 0))) >= bar]
    verdicts, unread = await _judge_candidates(client, project_id, candidates, entry)
    neighbours = [Neighbour(r, verdicts.get(str(r.get("fqn") or ""))) for r in rows]
    return NeighbourCheck(neighbours, model, unread)


def _entry_line(neighbour: Neighbour) -> str:
    row, verdict = neighbour.row, neighbour.verdict
    evidence = ""
    if verdict is not None and verdict.body_overlap is not None:
        evidence += f' body_overlap="{verdict.body_overlap:.2f}"'
    if verdict is not None and not verdict.duplicate:
        evidence += f' duplicate_check="{xml_attr(verdict.why)}"'
    return (
        f'    <entry fqn="{xml_attr(str(row.get("fqn", "")))}" type="{xml_attr(str(row.get("type", "")))}" '
        f'score="{xml_attr(str(row.get("score", 0.0)))}"{evidence}>'
        f"{xml_text(str(row.get('title', '')))}{assembled_badge(row)}</entry>"
    )


def _merge_action(
    duplicates: list[Neighbour], *, fqn: str, title: str, project_id: str, treeless: bool,
) -> list[str]:
    # Name BOTH sides of a destructive suggestion: `merge_knowledge` retires its sources, and two fqns
    # differing only in their hash tails were once copied into the wrong slots (2026-08-23).
    lines = [
        "    <action>Consider merging. This RETIRES the sources — check the direction before running it:",
        f'      keep   "{xml_text(title)}" ({xml_text(clean_fqn(fqn))})',
    ]
    lines += [
        f'      retire "{xml_text(str(n.row.get("title", "")))}" ({xml_text(clean_fqn(str(n.row.get("fqn", ""))))})'
        for n in duplicates
    ]
    if treeless:
        # A caller with no working tree is an in-stack job without `merge_knowledge` in its profile;
        # an instruction it cannot follow is answered by inventing a way.
        lines.append("      This caller has no merge tool. Leave both entries and say so in the body, or ask "
                     "an operator to merge them.</action>")
        return lines
    sources = ", ".join(str(n.row.get("fqn", "")) for n in duplicates)
    lines.append(f'      merge_knowledge(target_fqn="{xml_text(fqn)}", source_fqns="{xml_text(sources)}", '
                 f'merged_content="...", project="{xml_text(project_id)}")</action>')
    return lines


def render_neighbours(
    check: NeighbourCheck, *, fqn: str, title: str, project_id: str, treeless: bool,
) -> list[str]:
    """`<likely_duplicates>` — judged copies, with the merge command — then `<similar_entries>`: every
    other neighbour, and for one that cleared the title bar the reason it is not called a copy."""
    duplicates = [n for n in check.neighbours if n.verdict is not None and n.verdict.duplicate]
    others = [n for n in check.neighbours if n not in duplicates]
    lines: list[str] = []
    if duplicates:
        lines.append(f'  <likely_duplicates count="{len(duplicates)}">')
        lines += [_entry_line(n) for n in duplicates]
        lines += _merge_action(duplicates, fqn=fqn, title=title, project_id=project_id, treeless=treeless)
        lines.append("  </likely_duplicates>")
    if others:
        lines.append(f'  <similar_entries count="{len(others)}">')
        lines += [_entry_line(n) for n in others]
        lines.append("  </similar_entries>")
    return lines
