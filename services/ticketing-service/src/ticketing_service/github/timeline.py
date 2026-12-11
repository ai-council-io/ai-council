"""What closed, reopened and referenced a GitHub issue, as journal entries (ADR-173).

What it does NOT read, each by decision:

* **more than the newest** ``CLOSINGS_READ`` closings and reopenings and ``REFERENCES_READ``
  references of one issue — the latest closing is the one that says what fixed it, and an
  issue referenced hundreds of times would otherwise cost a page per reading;
* **references from other repositories** — a fork's commit is the same change before it was
  merged (keycloak #52074: the closing pull request's commit is first seen in its author's
  fork), and a commit elsewhere is code this project does not hold. The CLOSING pull request
  or commit is named wherever it lives: it is the fact, whichever repository holds it;
* **references from issues** — an issue mentioning this one is not code;
* **the files of a referencing commit or pull request** — GitHub's GraphQL API has no file
  list on a commit, and one per referencing pull request would multiply the question by
  twenty for what the closing pull request already names: ``CLOSER_FILES_READ`` of ITS files
  are read, and how many more it changed is said;
* **a reference that does not move the issue's** ``updated_at`` — the sweep reads an issue
  when that moves (ADR-056), so such a reference waits for the issue's next change. On
  keycloak every measured reference arrived beside a label change the same second.

What could not be read is said, never left as silence: a closing pull request in a
repository the token may not see becomes a closing line that says so, and an issue the
GraphQL API will not answer for becomes one line by ``READER`` saying why. What GitHub
cannot answer NOW — a spent rate limit, a query it did not finish — is
:class:`TimelineUnavailable`, and the caller fails the ticket for a later sweep: written
without its timeline, the ticket's fingerprint would move again once the timeline is
readable, and it would be distilled twice.

Measured 2026-09-28 on keycloak/keycloak with a fine-grained token: one question per issue,
``rateLimit.cost`` 1.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from ticketing_service.adapter import TicketJournalEntry
from ticketing_service.github.standing import OPEN, standing

#: Closings and reopenings read per issue, newest first.
CLOSINGS_READ = 10
#: Commit and pull-request references read per issue, newest first.
REFERENCES_READ = 20
#: Files of a closing pull request named in its journal line.
CLOSER_FILES_READ = 30

#: Who a line about the READING stands under — a line no person in the tracker wrote.
READER = "AI Council"

TIMELINE_QUERY = f"""
query IssueTimeline($owner: String!, $name: String!, $number: Int!) {{
  repository(owner: $owner, name: $name) {{
    issue(number: $number) {{
      closings: timelineItems(last: {CLOSINGS_READ}, itemTypes: [CLOSED_EVENT, REOPENED_EVENT]) {{
        nodes {{
          __typename
          ... on ClosedEvent {{
            createdAt
            stateReason
            actor {{ login }}
            closer {{
              __typename
              ... on PullRequest {{
                number title url merged mergedAt
                repository {{ nameWithOwner }}
                mergeCommit {{ oid }}
                files(first: {CLOSER_FILES_READ}) {{ totalCount nodes {{ path }} }}
              }}
              ... on Commit {{ oid messageHeadline url repository {{ nameWithOwner }} }}
              ... on ProjectV2 {{ title url }}
            }}
          }}
          ... on ReopenedEvent {{ createdAt actor {{ login }} }}
        }}
      }}
      references: timelineItems(last: {REFERENCES_READ}, itemTypes: [REFERENCED_EVENT, CROSS_REFERENCED_EVENT]) {{
        nodes {{
          __typename
          ... on ReferencedEvent {{
            createdAt isCrossRepository actor {{ login }}
            commit {{ oid messageHeadline url }}
          }}
          ... on CrossReferencedEvent {{
            createdAt isCrossRepository willCloseTarget actor {{ login }}
            source {{
              __typename
              ... on PullRequest {{ number title url merged mergedAt state }}
            }}
          }}
        }}
      }}
    }}
  }}
}}
""".strip()

#: GraphQL error types that describe the TOKEN's reach, not GitHub's state now: asking again
#: gets the same answer, so the reading says what it could not see and goes on.
_UNREADABLE_FOR_THIS_TOKEN = frozenset({"FORBIDDEN", "NOT_FOUND", "INSUFFICIENT_SCOPES"})

_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_SHORT_SHA = 10


class TimelineUnavailable(Exception):  # noqa: N818 — named for what the caller is told
    """GitHub could not answer the timeline question now; asking again later may work."""


def timeline_variables(repo: str, number: str) -> dict[str, Any]:
    """The query's variables for issue ``number`` of ``owner/name``."""
    owner, _, name = repo.partition("/")
    return {"owner": owner, "name": name, "number": int(number)}


def unread_entry(reason: str, as_of: datetime) -> TicketJournalEntry:
    """One line saying the timeline could not be read, and GitHub's reason.

    It stands at ``as_of`` — the issue's own last change — so it sorts after everything it
    could not read, and stays put while the issue does.
    """
    return TicketJournalEntry(
        author=READER,
        notes=(
            "What closed this issue and what referenced it could not be read from GitHub: "
            f"{reason}"
        ),
        changes=(),
        created_on=as_of,
    )


def timeline_entries(
    body: dict[str, Any], repo: str, *, as_of: datetime,
) -> tuple[TicketJournalEntry, ...]:
    """Journal entries for one GraphQL answer to :data:`TIMELINE_QUERY`, oldest first
    within each kind (the caller merges them with the comments by time).

    Raises :class:`TimelineUnavailable` when GitHub could not answer now.
    """
    errors = [e for e in body.get("errors") or [] if isinstance(e, dict)]
    for error in errors:
        kind = str(error.get("type") or "")
        message = str(error.get("message") or "no message")
        if kind == "RATE_LIMITED":
            raise TimelineUnavailable(f"GitHub's GraphQL rate limit is spent ({message})")
        if kind not in _UNREADABLE_FOR_THIS_TOKEN:
            # A query GitHub did not finish, or one it refused as malformed — ours to hear
            # about loudly rather than to write into every ticket.
            raise TimelineUnavailable(message)

    data = body.get("data") or {}
    issue = (data.get("repository") or {}).get("issue") if isinstance(data, dict) else None
    if not isinstance(issue, dict):
        reason = "; ".join(str(e.get("message") or "") for e in errors) or (
            "GitHub's GraphQL API answered without the issue"
        )
        return (unread_entry(reason, as_of),)

    refused = _refusals(errors)
    closings = _nodes(issue.get("closings"))
    closer_prs, closer_commits = _closers(closings, repo)
    out = _closing_entries(closings, repo, refused)
    out += _reference_entries(
        _nodes(issue.get("references")), refused, closer_prs, closer_commits,
    )
    return tuple(out)


# --- closings ------------------------------------------------------------------


def _closing_entries(
    nodes: list[dict[str, Any]], repo: str, refused: dict[tuple[str, int], str],
) -> list[TicketJournalEntry]:
    out: list[TicketJournalEntry] = []
    # The window holds the newest closings only, so what stood before its first event is
    # known only in part: a closing follows an open issue, a reopening a closed one.
    current: str | None = None
    for index, node in enumerate(nodes):
        kind = node.get("__typename")
        if kind == "ClosedEvent":
            before = current or OPEN[1]
            current = standing("closed", node.get("stateReason"))[1]
            notes = _closed_notes(node.get("closer"), repo, refused.get(("closings", index)))
        elif kind == "ReopenedEvent":
            before = current or "Closed"
            current = OPEN[1]
            notes = ""
        else:
            continue
        out.append(TicketJournalEntry(
            author=_login(node.get("actor")),
            notes=notes,
            changes=(f"status: {before} -> {current}",),
            created_on=_parse_dt(node.get("createdAt")),
        ))
    return out


def _closed_notes(closer: object, repo: str, refusal: str | None) -> str:
    if not isinstance(closer, dict):
        if refusal:
            return f"Closed. What closed it could not be read with this token: {refusal}"
        return "Closed. GitHub names no pull request or commit that closed it."
    kind = closer.get("__typename")
    if kind == "PullRequest":
        return _closed_by_pull_request(closer, repo)
    if kind == "Commit":
        where = _elsewhere(closer, repo)
        return (
            f"Closed by commit {_short(closer.get('oid'))}{where}: "
            f"{closer.get('messageHeadline') or ''}\n{closer.get('url') or ''}"
        ).rstrip()
    if kind == "ProjectV2":
        return (
            f'Closed by a workflow of the GitHub project "{closer.get("title") or ""}".\n'
            f"{closer.get('url') or ''}"
        ).rstrip()
    return f"Closed by a GitHub {kind or 'object'} Council does not read."


def _closed_by_pull_request(closer: dict[str, Any], repo: str) -> str:
    lines = [
        f"Closed by pull request {_pr_name(closer, repo)} ({_pr_state(closer)}): "
        f"{closer.get('title') or ''}",
        str(closer.get("url") or ""),
    ]
    files = closer.get("files") if isinstance(closer.get("files"), dict) else {}
    paths = [str(f.get("path")) for f in _nodes(files) if f.get("path")]
    total = int(files.get("totalCount") or len(paths)) if files else len(paths)
    if paths:
        lines.append(f"Files changed ({total}):")
        lines += [f"- {path}" for path in paths]
        if total > len(paths):
            lines.append(f"- … and {total - len(paths)} more")
    return "\n".join(line for line in lines if line)


def _closers(nodes: list[dict[str, Any]], repo: str) -> tuple[set[int], set[str]]:
    """What the closings already name: pull requests of THIS repository by number, and
    commits by id (a closing commit, or a closing pull request's merge commit)."""
    prs: set[int] = set()
    commits: set[str] = set()
    for node in nodes:
        closer = node.get("closer")
        if not isinstance(closer, dict):
            continue
        if closer.get("__typename") == "PullRequest":
            if _repository(closer) in ("", repo):
                prs.add(int(closer.get("number") or 0))
            merge = closer.get("mergeCommit")
            if isinstance(merge, dict) and merge.get("oid"):
                commits.add(str(merge["oid"]))
        elif closer.get("__typename") == "Commit" and closer.get("oid"):
            commits.add(str(closer["oid"]))
    return prs, commits


# --- references ----------------------------------------------------------------


def _reference_entries(
    nodes: list[dict[str, Any]],
    refused: dict[tuple[str, int], str],
    closer_prs: set[int],
    closer_commits: set[str],
) -> list[TicketJournalEntry]:
    out: list[TicketJournalEntry] = []
    for index, node in enumerate(nodes):
        if node.get("isCrossRepository"):
            continue
        refusal = refused.get(("references", index))
        notes = (
            f"A reference to this issue could not be read with this token: {refusal}"
            if refusal else _reference_notes(node, closer_prs, closer_commits)
        )
        if notes:
            out.append(TicketJournalEntry(
                author=_login(node.get("actor")), notes=notes, changes=(),
                created_on=_parse_dt(node.get("createdAt")),
            ))
    return out


def _reference_notes(
    node: dict[str, Any], closer_prs: set[int], closer_commits: set[str],
) -> str:
    kind = node.get("__typename")
    if kind == "ReferencedEvent":
        commit = node.get("commit")
        if not isinstance(commit, dict) or str(commit.get("oid") or "") in closer_commits:
            return ""
        return (
            f"Referenced by commit {_short(commit.get('oid'))}: "
            f"{commit.get('messageHeadline') or ''}\n{commit.get('url') or ''}"
        ).rstrip()
    if kind == "CrossReferencedEvent":
        source = node.get("source")
        if not isinstance(source, dict) or source.get("__typename") != "PullRequest":
            return ""
        if int(source.get("number") or 0) in closer_prs:
            return ""
        closes = (
            " — merging it closes this issue"
            if node.get("willCloseTarget") and not source.get("merged") else ""
        )
        return (
            f"Referenced by pull request #{source.get('number')} ({_pr_state(source)}): "
            f"{source.get('title') or ''}{closes}\n{source.get('url') or ''}"
        ).rstrip()
    return ""


# --- helpers ---------------------------------------------------------------------


def _refusals(errors: list[dict[str, Any]]) -> dict[tuple[str, int], str]:
    """``(connection, node index) -> GitHub's message`` for each part the token may not read.

    GitHub names the part by its path: ``["repository", "issue", "closings", "nodes", 0,
    "closer"]``.
    """
    out: dict[tuple[str, int], str] = {}
    for error in errors:
        path = error.get("path") or []
        if (
            isinstance(path, list) and len(path) >= 5
            and path[2] in ("closings", "references") and isinstance(path[4], int)
        ):
            out[(str(path[2]), path[4])] = str(error.get("message") or "no message")
    return out


def _pr_name(pr: dict[str, Any], repo: str) -> str:
    other = _repository(pr)
    return f"{other}#{pr.get('number')}" if other and other != repo else f"#{pr.get('number')}"


def _pr_state(pr: dict[str, Any]) -> str:
    if pr.get("merged"):
        merged_at = _parse_dt(pr.get("mergedAt"))
        return f"merged {merged_at:%Y-%m-%d}" if merged_at != _EPOCH else "merged"
    if str(pr.get("state") or "").upper() == "CLOSED":
        return "closed without merging"
    return "open" if str(pr.get("state") or "").upper() == "OPEN" else "not merged"


def _elsewhere(item: dict[str, Any], repo: str) -> str:
    other = _repository(item)
    return f" in {other}" if other and other != repo else ""


def _repository(item: dict[str, Any]) -> str:
    owner = item.get("repository")
    return str(owner.get("nameWithOwner") or "") if isinstance(owner, dict) else ""


def _nodes(connection: object) -> list[dict[str, Any]]:
    if not isinstance(connection, dict):
        return []
    return [n for n in connection.get("nodes") or [] if isinstance(n, dict)]


def _short(oid: object) -> str:
    return str(oid or "")[:_SHORT_SHA]


def _login(actor: object) -> str:
    return str(actor.get("login", "") or "") if isinstance(actor, dict) else ""


def _parse_dt(value: object) -> datetime:
    if not isinstance(value, str) or not value:
        return _EPOCH
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(UTC)
    except ValueError:
        return _EPOCH
