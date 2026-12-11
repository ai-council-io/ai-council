"""The commits on the reader's line that say they fix an open defect, as `list_defects` and `update_defect` print them
(ADR-234 decision 5, DF-7.5).

The link is computed by the orchestrator from git on every read and is never written into the entry. A commit that
says ``Fixes <short id>`` is its author's claim, so the lines below only PROPOSE closing: `update_defect(fixed)` still
needs evidence, and nothing here writes.

The block is printed whenever the search ran — with no commit found too — because a listing that is silent about the
search cannot be told from one that never searched. A repository that was not searched, or whose clone is shallow,
is named: an empty answer from there is not "nothing fixes it".
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

import httpx

from mcp_server.gateway_client import AsyncHTTPClient
from mcp_server.writer_line import ReaderLine
from mcp_server.xml_text import xml_attr, xml_text

logger = logging.getLogger(__name__)

#: How many characters of a commit's sha are printed.
SHA_SHOWN = 12

_HOW_TO_CLOSE = (
    "A commit message is its author's claim, not evidence, and the entry is unchanged: close one with "
    'update_defect(status="fixed", evidence=...) naming what proves the fix — a test seen red on the old code and '
    "green on the new, or a live run."
)
_NOT_RUN = (
    "The search of Council's clones for commits that say they fix these defects did not run; nothing is known "
    "about them."
)


@dataclass(frozen=True)
class FixSearchUnread:
    """The search could not be asked, and why: no commit may then be called present or absent."""

    cause: str


FixSearch = Mapping[str, Any] | FixSearchUnread


async def search_fix_commits(
    client: AsyncHTTPClient, project_id: str, defect_ids: Sequence[str], line: ReaderLine,
) -> FixSearch:
    """The orchestrator's answer for ``defect_ids`` on ``line``, or why it could not be had — never an empty one."""
    try:
        return await client.find_defect_fix_commits(
            project_id, list(defect_ids), branch=line.branch, base=line.base,
        )
    except httpx.HTTPStatusError as exc:
        logger.warning("the fix-commit search failed for %s", project_id, exc_info=True)
        return FixSearchUnread(f"the gateway answered {exc.response.status_code}")
    except httpx.HTTPError as exc:
        logger.warning("the fix-commit search failed for %s", project_id, exc_info=True)
        return FixSearchUnread(f"the gateway could not be reached ({type(exc).__name__})")


def fix_commits_block(search: FixSearch) -> list[str]:
    """The ``<fix_commits>`` block: what was searched, the commits found, and what could not be searched."""
    if isinstance(search, FixSearchUnread):
        return [_unread_line(search.cause)]
    unread = str(search.get("unreadable_reason") or search.get("problem") or "")
    if unread:
        return [_unread_line(unread)]
    commits = list(search.get("commits") or [])
    repos = list(search.get("repositories") or [])
    names = {str(r.get("repo_id")): str(r.get("repo_name")) for r in repos}
    lines = [_head(search, commits, repos)]
    lines += [_commit_line(c, names) for c in commits]
    lines += _repository_lines(repos)
    lines.append("  </fix_commits>")
    return lines


def _unread_line(cause: str) -> str:
    return f'  <fix_commits unread="{xml_attr(cause)}">{xml_text(_NOT_RUN)}</fix_commits>'


def _head(search: Mapping[str, Any], commits: Sequence[Any], repos: Sequence[Mapping[str, Any]]) -> str:
    searched = "; ".join(
        f"{r.get('repo_name')}: {r.get('searched')}" for r in repos if r.get("searched") and not r.get("reason")
    )
    head = f'  <fix_commits found="{len(commits)}" searched="{xml_attr(searched or "nothing")}"'
    if search.get("cut"):
        head += ' cut="true"'
    if commits:
        text = "Commits on your line say they fix these open defects (computed from git, not stored). " + _HOW_TO_CLOSE
    elif searched:
        text = "No commit on your line says it fixes one of these open defects."
    else:
        text = "No repository could be searched, so nothing is known about commits that fix these defects."
    return f"{head}>{xml_text(text)}"


def _commit_line(commit: Mapping[str, Any], names: Mapping[str, str]) -> str:
    attrs = {
        "defects": ",".join(str(i) for i in commit.get("defect_ids") or []),
        "sha": str(commit.get("sha") or "")[:SHA_SHOWN],
        "repo": names.get(str(commit.get("repo_id")), str(commit.get("repo_id") or "")),
    }
    joined = " ".join(f'{k}="{xml_attr(v)}"' for k, v in attrs.items())
    return f"    <commit {joined}>{xml_text(str(commit.get('subject') or ''))}</commit>"


def _repository_lines(repos: Sequence[Mapping[str, Any]]) -> list[str]:
    lines: list[str] = []
    for repo in repos:
        name = xml_attr(str(repo.get("repo_name") or repo.get("repo_id") or ""))
        if repo.get("reason"):
            lines.append(f'    <not_searched repo="{name}">{xml_text(str(repo["reason"]))}</not_searched>')
        elif repo.get("shallow"):
            lines.append(
                f'    <shallow repo="{name}">Council\'s clone of this repository carries truncated history: '
                "a fix commit older than its boundary is not seen.</shallow>"
            )
    return lines
