"""Turning a branch name into knowledge anchors (ADR-061, B2.4.b).

The caller can only reasonably supply a NAME — that is what `git rev-parse
--abbrev-ref HEAD` prints and what a person says out loud. An anchor needs
``(repo_id, branch)``, because a name alone is not an identity: two repositories
of one project routinely both call it ``main`` (ADR-046).

Resolution happens here rather than in api-gateway on purpose. The gateway is a
thin proxy, and this is the same shape of work the MCP layer already does for
``project`` (name or UUID → UUID). Putting it in the gateway would spread a
second resolution rule across two services.

Why a name that Council does not know is reported rather than refused
---------------------------------------------------------------------
An entry whose branch cannot be resolved is still written — it lands on the
project's default branches, which is where every entry is today. Refusing would
lose the content over a graph gap the caller cannot fix (a branch that exists in
their checkout but has not been swept yet). But saying nothing would be worse
than either: the caller believes the entry is scoped to their branch when it is
visible to everyone. So the tool answers with what actually happened.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field, replace
from typing import Any

from mcp_server.caller import CallerIdentity, caller_identity
from mcp_server.client import current_task_id, projects_the_caller_works_in
from mcp_server.writer_line import ReaderLine, WriterLine

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BranchLookup:
    """How this caller's branch was looked for: what the request carried, what each rung found.

    The facts a refusal's advice is chosen by, and printed with it. Before they existed the refusal
    picked its text from two booleans, and on production it told a session whose id had merely been
    renamed by telemetry to "finish or close" a second checkout (2026-09-17).

    The first three fields are this side's — what the request carried. The rest are the gateway's,
    empty when a gateway older than the lookup answers: "not reported" is then the honest reading,
    never a guess at what it would have said.
    """

    #: The request named a session (`X-AI-Council-Session-ID`).
    session_sent: bool = False
    #: Who named it: `hook` / `hook-unverified` (the session bridge read its marker), `none` (a
    #: bridge runs and could not), "" (no bridge: the client talks to Council directly).
    session_source: str = ""
    #: The request named the tree the client started in (`X-AI-Council-Tree`).
    tree_sent: bool = False
    #: Gateway: the session's own reading — `hit`, `miss`, `not_sent`.
    session: str = ""
    #: Gateway: the session's tree's reading — `hit`, `miss`, `not_sent`, `not_asked`.
    tree: str = ""
    #: Gateway: where that tree came from — `hook` (the session's hooks saw it) or `client`.
    tree_source: str = ""
    #: Gateway: the per-project fallback — `one`, `several`, `none`, `not_asked`.
    project: str = ""
    #: The caller's own readings across the project, as ``(branch, age_seconds)``, when the
    #: answer was empty: the candidates of an ambiguity, or what a known tree deliberately did not use.
    readings: tuple[tuple[str, int | None], ...] = ()
    #: Gateway: how long a reading lives in its memo, in seconds. ``None`` when the gateway did not
    #: say — never filled in from what the number used to be, so a refusal cannot print a window
    #: the memo no longer keeps.
    window_seconds: int | None = None

    @classmethod
    def from_answer(cls, caller: CallerIdentity, payload: object) -> BranchLookup:
        """Join what the request carried with what the gateway said it did."""
        raw = payload.get("lookup") if isinstance(payload, dict) else None
        lookup = raw if isinstance(raw, dict) else {}
        readings: list[tuple[str, int | None]] = []
        for reading in lookup.get("readings") or ():
            if isinstance(reading, dict) and reading.get("branch"):
                age = reading.get("age_seconds")
                readings.append((str(reading["branch"]), age if isinstance(age, int) else None))
        window = lookup.get("window_seconds")
        return cls(
            session_sent=bool(caller.session_id),
            session_source=caller.session_source,
            tree_sent=bool(caller.tree_id),
            session=str(lookup.get("session") or ""),
            tree=str(lookup.get("tree") or ""),
            tree_source=str(lookup.get("tree_source") or ""),
            project=str(lookup.get("project") or ""),
            readings=tuple(readings),
            # `bool` is an `int` to isinstance, and `True` is not a window.
            window_seconds=window if isinstance(window, int) and not isinstance(window, bool) and window > 0 else None,
        )

    def leaves_window_in(self, age: int | None) -> int | None:
        """Seconds until a reading of this age is forgotten, or ``None`` when that is unknowable."""
        if self.window_seconds is None or age is None:
            return None
        return max(0, self.window_seconds - age)


@dataclass
class AnchorResolution:
    """Anchors to send, and what to tell the caller about them."""

    anchors: list[dict[str, str]]
    #: Set when a branch was named but no repository of the project has it.
    warning: str = ""
    #: The branch this resolution used when the CALLER named none — read from what
    #: the session's working tree last reported (AF-345). Empty when the caller
    #: named one, or when nothing was measured.
    derived_branch: str = ""
    #: How old that measurement was, in seconds, so a caller can judge it. `None`
    #: when nothing was derived.
    derived_age_seconds: int | None = None
    #: The base measured in the same reading as `derived_branch` (ADR-233); "" when none was.
    derived_base: str = ""
    #: True when no branch was given AND none could be measured. A write must not
    #: proceed on this: with no anchor the entry binds to the project defaults, an
    #: edit never moves that anchor, and the misfiling looks healthy from every surface
    #: until somebody notices and moves it (ADR-116).
    branch_unknown: bool = False
    #: The branches two or more working trees of this project reported inside the
    #: window, when they disagree. Nothing can tell which tree is calling, so the
    #: write is refused and these are named. Empty in the ordinary case of one tree.
    #:
    #: There is deliberately no `overridden_branch` beside this any more: no caller
    #: can state a branch, so nothing can be overridden. The field was removed rather
    #: than left reading empty for ever.
    ambiguous_branches: list[str] = field(default_factory=list)
    #: True when the call named no SESSION, so the tree could not even be asked.
    #: Distinct from `branch_unknown` alone, and the distinction is the whole
    #: usefulness of the refusal: "you have not edited anything yet" is advice a
    #: caller can act on, and it is FALSE for a client whose spawner sets no
    #: session header — that caller has edited plenty and still cannot be asked.
    session_unattributed: bool = False
    #: True when the CALLER has no working tree at all — an in-stack batch job
    #: (ADR-055 ticket distillation, document ingest), told apart from every other
    #: caller by a signed token claim that the gateway reports.
    #:
    #: The one state where an unmeasured branch is not a refusal. That refusal
    #: protects an anchor from a GUESS: nothing revises a misplaced anchor on its
    #: own — it stays until its author or an admin moves it (ADR-116), so a guess
    #: misfiles the entry silently. Here there is nothing to guess at, because
    #: the writer is not on a line of development — a ticket and a Drive
    #: document are facts about the project, not about somebody's branch.
    #: The entry binds to the project's default branches, which is where all 110
    #: anchored distill notes already sit, and the receipt says so rather than
    #: letting it happen quietly.
    #:
    #: It must never be reachable from the caller's own word: an ordinary session
    #: able to set this would be one sentence away from opting out of the refusal
    #: that exists to protect it.
    treeless: bool = False
    #: Which rung found `derived_branch`: `session`, `tree` or `project` (the gateway's
    #: `source`). Empty when nothing was derived.
    derived_source: str = ""
    #: How the branch was looked for. None only where no lookup ran (a treeless caller).
    lookup: BranchLookup | None = None
    #: Why a MEASURED branch produced no anchor, when it did not: ``no_branches`` (the project
    #: has none in the graph, so its knowledge is not branch-scoped at all),
    #: ``ambiguous_repository`` (several repositories, none of which knows the branch yet), or
    #: ``lookup_failed`` (the project's branches could not be read — nothing is known either way).
    #: A write reads ``warning`` and binds to the defaults; a MOVE (ADR-116) cannot bind to
    #: anything and needs the reason itself — the write's warning describes a placement that,
    #: for a move, never happens.
    unplaceable: str = ""
    #: The branches this person's working trees reported on the project inside the window — a reading of any checkout
    #: of theirs (HK-D25: "the person codes"), each once, in the order the gateway gave them. No branch is ever taken
    #: from them for the entry: a held entry keeps them for the knowledge review to check it on (`held_author_lines`).
    coding_lines: tuple[str, ...] = ()
    #: The lines the knowledge this session read pulls a new entry to (HK-D25 origin, `origin_line`), and the entries
    #: that pull it there. Empty when the origin was not asked: a measured or treeless write, or a session that read
    #: nothing of a branch.
    origin_lines: tuple[str, ...] = ()
    origin_entries: tuple[str, ...] = ()
    #: The line an agent chose for an entry held between lines (HK-D25, `held_choice`); a move then carries it, and
    #: graph-service accepts it only among the lines the entry offers. Empty on every measured placement.
    chosen_line: str = ""

    @property
    def coding_traces(self) -> bool:
        """Whether this person codes on the project at all — the same fact as `coding_lines`, never a second one."""
        return bool(self.coding_lines)

    def writer_line(self, repo: str = "") -> WriterLine:
        """The line this measurement puts the writer on (BR-1.1) — the same reading, not a second ask.

        Empty when nothing was measured or the caller has no tree; a write that proceeds then says
        so to graph-service by sending nothing, never a default branch.
        """
        return WriterLine(
            branch=self.derived_branch, repo_id=repo, task_id=current_task_id(), base=self.derived_base,
        )


async def resolve_anchors(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    repo: str = "",
    *,
    new_entry: bool = False,
) -> AnchorResolution:
    """Build knowledge anchors for the branch the WORKING TREE is on.

    There is no ``branch`` parameter, and its absence is the point. Until 2026-08-26 every
    knowledge tool took one, every docstring said *"`git rev-parse --abbrev-ref HEAD`"*,
    and a model answered from recollection. Measured over one tag family, four authors:
    nine entries of ten carried a branch the tree had not been on for two days, and the
    receipt printed identically whether the value was measured or invented. An edit never
    moves an anchor, so each of those is a misfiling that reads as healthy from every
    surface until somebody notices and moves it (ADR-116).

    The measurement existed all along: the context hook runs git IN the tree before every edit
    and reports it. What was missing was a key both sides can name — see
    `branch_memo._project_key` — not a source.

    Two refusals, and they answer different questions:

    * **nobody measured** — no tree reported inside the window. `branch_unknown`, and only
      where the project HAS branches: with none in the graph reads are not filtered at all,
      so binding to the defaults costs the author nothing and refusing would be a gate that
      fails work it cannot improve.
    * **the readings disagree** — two different branches were reported inside the window
      and nothing here can tell which is the caller's. `ambiguous_branches` carries both.
      Taking the freshest would be a guess wearing a measurement's clothes. Each reading
      is keyed by the tree that made it, so a `git checkout` replaces one rather than
      adding a second — which is what stops an ordinary switch from reading as a
      disagreement.

    And one case that is deliberately NOT a refusal:

    * **the caller has no working tree** — an in-stack batch job, `treeless`. Both
      refusals above prescribe a remedy performed IN a checkout, so for this caller they
      are walls rather than advice, and the distillation agents measured on 2026-09-08
      treated the wall as an instruction: they created a git repository in their scratch
      directory, edited files in unrelated repositories on the host to make the hook fire,
      and one forged the observation outright with the token it had been given. The entry
      binds to the project's defaults, which is where a ticket belongs anyway.

    ``new_entry``: the resolution places a NEW entry (HK-D25). The gateway's per-person bucket (`source=project`) is
    then not a measurement — it is another session's reading — so the entry is placed as if nothing were measured,
    and the reading counts only as a trace that this person codes (`coding_lines`). An edit or a move of an
    existing entry keeps the bucket, as it had it (HK-D25 rule 5).

    One more measurement stands between the gateway's answer and "not measured": the caller's own bridge names the
    branch it reads in the tree it names (``X-AI-Council-Branch``, ``_from_the_bridge``). It is used only where the
    gateway answered with nothing — the hooks' reading of the session's tree is finer — and it is what makes a write
    from a session that has not opened a file yet land on its line instead of on the project (defect 09173aad).

    With no ``repo``, the branch binds to **every repository that has one by that name** —
    the right default rather than a guess: in a multi-repo project one task branch is
    created with the same name in each repository it touches (B1.5.a).

    There is no ``session_id`` parameter either, for the same reason one level up: the caller
    is read from the request itself (`mcp_server.caller`). A tool that passed an id used to
    pass telemetry's, which becomes `<id>-resumed-N` after a pause and names no tree at all.
    """
    caller = caller_identity()
    seen = await _observed_branch(client, project_id, caller)
    if new_entry:
        seen = _for_new_entry(seen)

    # Asked FIRST, and it is not a third refusal: a caller with no working tree
    # cannot satisfy either of the two above, so reaching them would produce a
    # wall wearing the shape of advice. `branch_unknown` stays False, the anchors
    # stay empty, and the entry lands on the project's defaults — which is what
    # this whole path did for such callers until the refusal was introduced, and
    # where every distilled note already sits.
    if seen.treeless:
        return AnchorResolution(anchors=[], treeless=True)

    if not seen.branch:
        return AnchorResolution(
            anchors=[],
            branch_unknown=await _project_has_branches(client, project_id),
            ambiguous_branches=seen.candidates,
            session_unattributed=not caller.session_id,
            lookup=seen.lookup,
            coding_lines=seen.coding_lines,
        )

    branch, derived_age = seen.branch, seen.age_seconds
    resolution = await _anchors_for_named_branch(client, project_id, branch, repo)
    # Stamped in ONE place rather than on each return below. The tail has four exits and
    # every one would have to remember; the field forgotten on one path is the whole
    # failure mode this module exists to remove.
    resolution.derived_branch, resolution.derived_base = branch, seen.base
    resolution.derived_age_seconds = derived_age
    resolution.derived_source = seen.source
    resolution.session_unattributed = not caller.session_id
    resolution.lookup = seen.lookup
    return resolution


async def _project_has_branches(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
) -> bool:
    """Whether this project's graph holds any branch at all.

    Decides whether an unestablished branch is worth refusing over. A gateway that
    cannot answer is read as "no branches": the alternative is refusing a write
    because a lookup failed, which punishes the author for an outage they cannot
    fix and loses content that has nowhere else to go.
    """
    try:
        payload = await client.list_branches(project_id)
    except Exception:
        logger.warning(
            "could not read branches of %s; an unnamed branch will not be "
            "refused over a lookup that failed", project_id, exc_info=True,
        )
        return False
    return bool((payload or {}).get("branches"))


@dataclass(frozen=True)
class _Observation:
    """What the gateway answered about this caller's tree.

    A record rather than a tuple because the fourth field is not a fourth
    coordinate of the same thing: ``branch``/``age_seconds``/``candidates``
    describe what some tree REPORTED, while ``treeless`` says the caller has no
    tree to report — a different kind of answer, and one two of the three readers
    below deliberately ignore.
    """

    branch: str = ""
    age_seconds: int | None = None
    candidates: list[str] = field(default_factory=list)
    treeless: bool = False
    #: The base the hook measured beside `branch`, in the same reading (ADR-233); "" with no branch.
    base: str = ""
    #: The rung that answered (`session`, `tree`, `project`), "" when none did.
    source: str = ""
    lookup: BranchLookup | None = None

    @property
    def coding_lines(self) -> tuple[str, ...]:
        """The branches any working tree of this person reported on the project inside the window, each once."""
        readings = self.lookup.readings if self.lookup is not None else ()
        named = [self.branch, *self.candidates, *(branch for branch, _age in readings)]
        return tuple(dict.fromkeys(name for name in named if name))


#: `AnchorResolution.derived_source` of a line the caller's own BRIDGE measured in the tree it names.
#: Not the hooks' reading: those fire on a file operation and describe the session's working tree,
#: while the bridge measures the checkout it was started in, on every tool call.
BRIDGE = "bridge"


def _from_the_bridge(seen: _Observation, branch: str) -> _Observation:
    """The line the caller's bridge measured in its own checkout, where nothing else measured one.

    Applied only where the gateway answered with NOTHING: a reading it did send is about the
    session's tree as its hooks saw it, which is finer than the tree a stdio server was started in
    (it is spawned once). What this fills is the window between a session's start and the first file
    it opens — the `context` hook is the only other producer, and until it fires no reading exists
    anywhere, so a write landed as knowledge of the project with "the branch was not measured"
    although `git rev-parse` in that very checkout answered (defect 09173aad, 2026-12-14).

    No base travels with it: the bridge measures the branch, not the fork point (ADR-233), and an
    empty base is the shape every placement without a measurement already sends.
    """
    return replace(seen, branch=branch, base="", age_seconds=0, source=BRIDGE)


def _with_the_bridge(seen: _Observation, caller: CallerIdentity) -> _Observation:
    """The gateway's answer, or — where it measured nothing — the line the caller's own bridge read.

    ONE place, because every consumer below asks `_observed_branch`: a write, a read, and the line an
    edit or a delete goes out from. A measurement used by some of them and not the others is what
    makes "my branch was measured" true in one receipt and false in the next.
    """
    if seen.treeless or seen.branch or not caller.branch:
        return seen
    return _from_the_bridge(seen, caller.branch)


def _for_new_entry(seen: _Observation) -> _Observation:
    """The observation a NEW entry is placed by: the per-person bucket's reading is another session's (HK-D25 rule 3).

    Kept as a trace, not as a branch: the candidates keep it, so `coding_lines` still names it.
    """
    if seen.source != "project":
        return seen
    return replace(seen, branch="", base="", age_seconds=None, source="", candidates=seen.candidates or [seen.branch])


async def _observed_branch(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    caller: CallerIdentity,
) -> _Observation:
    """What this project's working tree last reported, or that there is no tree.

    Asked ALWAYS, and with an empty session too. A client that names no session — one
    registered over plain HTTP, without the session bridge (AF-347, ADR-090) — cannot be
    narrowed to its own tree, and the gateway then answers by the project, which is right
    while the project has one tree and an ambiguity the moment it has two.

    Never raises. A gateway that cannot answer is indistinguishable from a tree nobody
    measured, and both mean "no branch" — which the caller turns into a refusal, never a
    default.

    An empty branch with a NON-empty candidate list is an ambiguity rather than a miss, and
    the two must stay distinguishable: their remedies are opposite.

    The caller's own bridge is the LAST measurement, applied to every consumer of this reading
    (writes, reads, the line an edit or a delete goes out from): it runs git in the checkout it
    names, on this call, and it is the only evidence that exists until the session's first file
    operation reports one (`_from_the_bridge`, defect 09173aad).
    """
    return _with_the_bridge(await _answered_branch(client, project_id, caller), caller)


async def _answered_branch(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    caller: CallerIdentity,
) -> _Observation:
    """What the GATEWAY answered about this caller's tree — the bridge's own measurement is not here."""
    try:
        payload = await client.get_session_branch(
            project_id, session_id=caller.session_id, tree=caller.tree_id,
        )
    except Exception:
        logger.warning(
            "could not read the branch of project %s; the write will be refused rather "
            "than anchored on a guess", project_id, exc_info=True,
        )
        return _Observation(lookup=BranchLookup.from_answer(caller, None))
    payload = payload or {}
    return _answered(payload, BranchLookup.from_answer(caller, payload))


def _answered(payload: dict[str, Any], lookup: BranchLookup) -> _Observation:
    """The gateway's payload as an observation.

    `treeless` is read only from a payload that actually ARRIVED: a gateway that cannot answer
    and one answering about a caller with no tree must not collapse into each other — the first
    is a miss that refuses, the second is a caller for whom refusing is meaningless.
    """
    if bool(payload.get("treeless")):
        return _Observation(treeless=True)
    branch = str(payload.get("branch") or "")
    raw = payload.get("candidates")
    candidates = [str(c) for c in raw] if isinstance(raw, list) else []
    if not branch:
        return _Observation(candidates=candidates, lookup=lookup)
    age = payload.get("age_seconds")
    return _Observation(
        branch=branch, base=str(payload.get("base") or ""),
        age_seconds=int(age) if isinstance(age, int) else None,
        candidates=candidates,
        source=str(payload.get("source") or ""),
        lookup=lookup,
    )


async def _anchors_for_named_branch(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    branch: str,
    repo: str = "",
) -> AnchorResolution:
    """Turn a KNOWN branch name into anchors. See :func:`resolve_anchors`."""

    try:
        payload = await client.list_branches(project_id)
    except Exception:
        logger.warning(
            "could not read branches of %s — the entry will bind to the "
            "default branches", project_id, exc_info=True,
        )
        return AnchorResolution(
            anchors=[],
            warning=(
                f"Could not check which repositories have branch {branch!r}; "
                "the entry was bound to the project's default branches."
            ),
            unplaceable="lookup_failed",
        )

    matches = [
        row for row in payload.get("branches", [])
        if row.get("name") == branch and row.get("status") != "deleted"
    ]
    if repo:
        matches = [row for row in matches if row.get("repo_id") == repo]

    if not matches:
        # Council has not seen this branch, which is ORDINARY rather than wrong:
        # a task's branch lives in the VM stand until someone pushes, a
        # developer may not be ready to push, and a branch testing a hypothesis
        # may never be pushed at all. Naming the repository is enough for the
        # graph to record it as unobserved and keep the entry on it — the same
        # thing `register_task_branch` does for a workspace task.
        #
        # Binding to the defaults instead, which is what used to happen,
        # published to everyone precisely the note its author meant to keep
        # beside their own work.
        # A branch Council has SEEN and seen deleted is a different matter: it
        # ended, and re-creating it here would revive a name whose knowledge the
        # archival rules have already retired — the incarnation trap D7 exists
        # for. Only a name the graph has never held at all is "not seen yet".
        rows = list(payload.get("branches", []))
        ever_held = any(
            row.get("name") == branch and (not repo or row.get("repo_id") == repo)
            for row in rows
        )
        known_repos = {
            str(row.get("repo_id") or "") for row in rows if row.get("repo_id")
        }
        target = repo or (next(iter(known_repos)) if len(known_repos) == 1 else "")
        if target and not ever_held:
            return AnchorResolution(
                anchors=[{"repo_id": target, "branch": branch, "commit_sha": ""}],
                warning=(
                    f"Council has not seen a branch {branch!r} yet, so it was "
                    "recorded from your word and the entry stays on it. It "
                    "becomes ordinary once the branch is pushed and a sweep "
                    "picks it up."
                ),
            )
        return AnchorResolution(
            anchors=[],
            warning=(
                f"Council does not know a branch {branch!r}, and this project "
                f"has {len(known_repos)} repositories — name one with `repo` to "
                "keep the entry on that branch. Without it the entry was bound "
                "to the default branches and is visible to everyone."
            ),
            unplaceable="no_branches" if not known_repos else "ambiguous_repository",
        )

    return AnchorResolution(
        anchors=[
            {
                "repo_id": row.get("repo_id", ""),
                "branch": branch,
                # Left empty on purpose: the commit is filled in when the work is
                # first committed and Council can see it (ADR-061 §2). The agent
                # writes at the end of its turn, with the work still uncommitted.
                "commit_sha": "",
            }
            for row in matches
        ],
    )


#: A KNOWN branch name turned into anchors, for a placement that found the name by evidence other than the tree.
anchors_for_branch = _anchors_for_named_branch


async def measured_branch(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
) -> str:
    """The branch the working tree is on, or ``""`` — for READ surfaces.

    Reads share the measurement with writes and NOT their refusal. A write that cannot
    place itself must stop, because the anchor it would create stays where it lands until
    its author or an admin moves it by hand (ADR-116) — nothing corrects it. A read that
    cannot place itself falls back to the base layer, which is exactly what a reader
    naming no branch has always been given: narrower than the truth, never wrong, and
    recoverable by asking again.

    An ambiguity collapses to ``""`` here for the same reason — two trees disagreeing is
    not a fact a reader can act on, and the base layer is the honest subset of both.
    """
    return (await _observed_branch(client, project_id, caller_identity())).branch


async def measured_line(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    repo: str = "",
) -> ReaderLine:
    """Where the caller's tree stands, for a read: the measured branch, the base measured beside it, the stand.

    The READ policy of `measured_branch`: nothing measured, two trees disagreeing, or no tree at all is
    a line with no branch — and no base, because `_observed_branch` keeps a base only beside the branch
    it was read with (ADR-233). One reading answers both; there is no second ask for the base.
    """
    seen = await _observed_branch(client, project_id, caller_identity())
    return ReaderLine(branch=seen.branch, repo_id=repo, task_id=current_task_id(), base=seen.base)


async def read_line(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    repo: str = "",
    *,
    all_branches: bool = False,
) -> ReaderLine:
    """The line a knowledge READ is made from: every branch (``"*"``), or the measured line with its base.

    `read_branch` for the reads whose answer the base cuts (ADR-233): `all_branches` is a scope, not a
    position, so it carries no base and takes no reading.
    """
    if all_branches:
        return ReaderLine(branch="*", repo_id=repo, task_id=current_task_id())
    return await measured_line(client, project_id, repo)


async def measured_writer_line(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    repo: str = "",
) -> WriterLine:
    """The line a write by an existing entry is made from (BR-1.1) — measured as a read is.

    A write that finds its entry by address (update, delete, merge, supersede) shares the READ
    reading, `measured_line`, and not the anchor refusal: it creates no anchor, so nothing it
    sends can misfile an entry, and a writer the tree could not place is sent as having no line —
    which graph-service reads as it reads a reader without one.
    """
    line = await measured_line(client, project_id, repo)
    return WriterLine(branch=line.branch, repo_id=line.repo_id, task_id=line.task_id, base=line.base)


@dataclass(frozen=True)
class LineUnderReview:
    """The branch a review run will file its verdicts against, or why it may not.

    Exactly one of the two is set. There is no third state and no default: a
    review that could not name its line has nothing safe to do with the material.
    """

    branch: str = ""
    refusal_reason: str = ""

    @property
    def usable(self) -> bool:
        return bool(self.branch) and not self.refusal_reason


async def review_branch(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
) -> LineUnderReview:
    """The branch a REVIEW may run on — measured, and REFUSED when it is not.

    ## What this does not do, and why it is not `measured_branch`

    It never falls back to the base layer. `measured_branch` collapses both
    failures into ``""`` deliberately, because a read that cannot place itself is
    served something narrower than the truth and recoverable by asking again. A
    review run is the opposite shape: it writes verdicts into a branch overlay and
    those verdicts are later REUSED by fingerprint, so a run filed against the
    wrong line is not narrow — it is a permanent misfiling that reads as "already
    reviewed" from every surface, which is the one answer this subsystem exists to
    make impossible.

    It refuses on an unmeasured tree even when the project has NO branches in the
    graph, which is where it parts company with `resolve_anchors`. That helper
    binds to the defaults in this case and is right to: with no branch graph,
    knowledge reads are not filtered, so the author loses nothing. A review loses
    everything — review-service reads the line's incarnation and watermark off the
    `:Branch` node and refuses what it cannot find, so sending ``""`` buys the
    developer a refusal naming a branch they never typed, issued by a service they
    cannot reach, instead of one naming their own tree.

    ## No two refusals share a sentence

    They send the reader to different remedies — install the hooks that measure the
    tree, close the second checkout, or review under the project this tree reports
    to — and one wording for all sends most of them to the wrong one.

    The third was measured live on 2026-09-22: an agent asked for the forge project
    whose URL its checkout carries, while its hooks filed that checkout under a local
    project analysing the same tree. "Install the hooks" sent it to repair something
    that worked, and the answer it needed was one gateway call away.
    """
    seen = await _observed_branch(client, project_id, caller_identity())
    if seen.branch:
        return LineUnderReview(branch=seen.branch)
    if seen.lookup is not None and seen.lookup.tree == "miss":
        return LineUnderReview(refusal_reason=(
            "the checkout this session works in has not reported a branch yet, and the "
            "readings of your other checkouts were not used for it — READ any file of this "
            "checkout so the hook measures its branch, then run the review again."
        ))
    if seen.candidates:
        return LineUnderReview(refusal_reason=(
            "two working trees of this project reported different branches inside "
            f"the window ({', '.join(sorted(seen.candidates))}), and nothing here can "
            "tell which one is calling. Close the checkout you are not reviewing "
            "from, or run the review from the other one."
        ))
    elsewhere = await _projects_reported_instead(client, project_id)
    if elsewhere:
        # BOTH repairs, because either can be the right one and this layer cannot tell
        # which: the caller may have named the wrong project, or the hooks may be filing
        # the checkout under a folder project that holds it (they name a project after
        # the directory the SESSION runs in). Measured live 2026-09-22 — the second: the
        # folder was not a git repository, so "review it there" would only have moved
        # the refusal.
        return LineUnderReview(refusal_reason=(
            "no working tree reported a branch for this project, while your checkout "
            f"reports its branch under {', '.join(elsewhere)} — the hooks are "
            "measuring, and they file this tree there, after the directory the session "
            "was started in. If the change belongs there, review it there; if it "
            "belongs here, start the session in the checkout's own directory so the "
            "hooks file it under this project."
        ))
    return LineUnderReview(refusal_reason=(
        "no working tree reported a branch for this project, so the line this "
        "change belongs to is unknown. Council measures it from the tree rather "
        "than accepting a name, because a branch stated from memory was wrong nine "
        "times in ten — install the AI Council hooks in this checkout, or make an "
        "edit so the next measurement lands."
    ))


async def _projects_reported_instead(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
) -> list[str]:
    """The names of the OTHER projects this caller's session or tree reported to.

    A diagnosis for a refusal already decided, so it may only ADD a cause: whatever it
    cannot learn — no identity, a gateway that does not answer, a project the caller
    cannot see — leaves the refusal it decorates as it was. A project the caller cannot
    see is never named: the listing is the caller's own, so an id missing from it stays
    unspoken rather than leaking another tenant's name.
    """
    ids, _source = await projects_the_caller_works_in(client)
    others = [project for project in ids if project != project_id]
    if not others:
        return []
    try:
        listing = await client.list_projects(all_companies=True)
    except Exception:
        logger.warning(
            "could not name the projects this checkout reports to", exc_info=True,
        )
        return []
    rows = listing.get("projects", []) if isinstance(listing, dict) else []
    names = {
        str(row.get("id")): str(row.get("name") or row.get("id"))
        for row in rows if isinstance(row, dict)
    }
    return [names[project] for project in others if project in names]


async def read_branch(
    client: Any,  # noqa: ANN401 — the gateway client, typed structurally
    project_id: str,
    *,
    all_branches: bool = False,
) -> str:
    """The branch a READ should be scoped to: ``"*"``, a measurement, or ``""``.

    One helper for every reading tool, so the three of them cannot drift into three
    answers to one question. `all_branches` is a SCOPE, not a name — it is what
    survives of the old `branch="*"`, and it is the only branch-shaped thing a caller
    may still state. A caller cannot name a branch at all, which is the whole point:
    a name typed from memory was wrong nine times in ten, and on a read that buys the
    wrong view of the project silently.
    """
    if all_branches:
        return "*"
    return await measured_branch(client, project_id)
