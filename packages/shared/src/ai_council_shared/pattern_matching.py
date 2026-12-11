r"""Shared pattern-matching helpers for convention/knowledge binding.

Both the knowledge auto-linking path (:mod:`graph_service.domain.knowledge`)
and the convention binding engine (:mod:`graph_service.domain.conventions`)
take user-supplied ``pattern`` strings and run them through Neo4j's ``=~``
regex operator against ``n.fqn``.

Neo4j's ``=~`` is fully anchored (matches the whole string), but callers
naturally write substrings: a class name, a dotted Python path, a file
path, or a glob.  This module normalises those inputs into anchored
regex that matches the full FQN form Neo4j stores (``<project_id>::<body>``).

Rules (first match wins):

1. Empty or whitespace → ``None`` (caller should skip).
2. Explicit anchors (``^…`` or ``…$``) → treated as hand-written regex (never
   escaped or glob-converted), but each anchor is honoured INDEPENDENTLY, and
   a leading ``^`` on an FQN pattern re-anchors onto the FQN *body*:
   ``^file/ui/`` becomes ``^.*::file/ui/…``.  Authors write conventions
   against what they see — ``file/ui/App.tsx``, ``services/api/main.py`` —
   and must not have to know that a project UUID is glued in front of every
   stored FQN.  For ``target="name"`` there is no prefix, so anchors are left
   exactly as written.
3. Glob form (``**``, ``*``, ``?``) → converted to regex, then wrapped
   with ``.*…*.*`` for substring semantics.
4. Regex-like form (``.*``, character classes, groups, or ANY
   backslash escape such as ``\.``) → left as-is, wrapped with
   ``.*…*.*`` for substring semantics if not already bracketed with
   wildcards.  Invalid escapes (e.g. ``\q``) fail validation and are
   skipped rather than silently corrupted.
5. Plain text → ``re.escape`` (so ``.``/``/``/``-`` are literal) and
   wrap with ``.*…*.*``.

The `PROJECT_FQN_SEPARATOR` constant documents the FQN shape that
Neo4j stores — consumers building anchor-aware patterns programmatically
can use it instead of hard-coding ``::``.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Callable, Sequence

logger = logging.getLogger(__name__)

# All FQNs stored in Neo4j have the shape ``<project_id>::<body>``.
# Consumers that want "display-form anchor" semantics should prepend
# ``.*{PROJECT_FQN_SEPARATOR}`` to their regex before handing it to
# Neo4j's ``=~``.
PROJECT_FQN_SEPARATOR = "::"


# Substrings that strongly suggest the input is already a hand-written regex.
# We use them to decide whether to ``re.escape()`` a bare pattern or leave
# it alone.  The list is intentionally short — false positives (escaping a
# real regex) corrupt the pattern; false negatives (leaving a literal as-is)
# fall through to :func:`validate_regex` and either work or get skipped.
#
# ANY backslash counts as an indicator: an author writing ``foo\.bar`` is
# hand-escaping regex metacharacters, and running ``re.escape`` over it
# would double-escape into ``foo\\\.bar`` — a pattern that requires a
# literal backslash in the FQN.  FQNs never contain backslashes, so such
# a pattern silently matches nothing.  This also covers ``\d``/``\w``/
# ``\s``/``\b`` and every other escape sequence.
REGEX_INDICATORS = (".*", ".+", "\\")


def glob_to_regex(pattern: str) -> str:
    """Convert glob-style wildcards to regex equivalents.

    Handles ``**`` (any path), standalone ``*`` (single segment), and ``?``.
    Patterns without wildcards pass through unchanged.
    """
    if "**" not in pattern and "*" not in pattern and "?" not in pattern:
        return pattern

    # Replace ** first (must come before single *), then single *
    result = pattern.replace("**", "<<GLOBSTAR>>")
    result = result.replace("*", "[^/]*")
    result = result.replace("<<GLOBSTAR>>", ".*")
    result = result.replace("?", ".")
    return result


def validate_regex(pattern: str) -> str | None:
    """Return ``pattern`` if it compiles as Python regex, else ``None``."""
    try:
        re.compile(pattern)
    except re.error:
        return None
    return pattern


def ensure_valid_regex(pattern: str) -> str | None:
    """Ensure ``pattern`` is valid regex, auto-converting globs if needed.

    Returns ``None`` (with a warning) when the pattern cannot be salvaged.
    """
    if validate_regex(pattern) is not None:
        # Check for glob-style ``**`` that happens to be part of a
        # technically valid but semantically wrong Python regex (Neo4j
        # uses Java regex which rejects ``**`` outright).
        if "**" in pattern:
            return glob_to_regex(pattern)
        return pattern

    converted = glob_to_regex(pattern)
    if validate_regex(converted) is not None:
        return converted

    logger.warning("Skipping invalid pattern (not regex, not glob): %s", pattern)
    return None


def normalize_pattern_for_match(
    pattern: str, *, target: str = "fqn",
) -> str | None:
    """Normalise ``pattern`` into a full-match regex for the given target.

    ``target`` names the property the regex will be applied to, because the two
    have different shapes and an anchor must mean the same thing to the author
    in both:

    * ``"fqn"`` — the stored value is ``<project_id>::<body>``. A leading ``^``
      anchors the BODY: the author writes ``^file/scripts/`` and never has to
      know a project UUID is glued in front of it.
    * ``"name"`` — the stored value is the bare name, so ``^`` and ``$`` mean
      exactly what they say.

    Each anchor is honoured independently: a trailing ``$`` pins the end while
    the start still gets substring semantics, and vice versa.

    Returns the normalised regex, or ``None`` if validation fails.
    """
    raw = pattern.strip()
    if not raw:
        return None

    anchored_start = raw.startswith("^")
    anchored_end = raw.endswith("$")

    if anchored_start or anchored_end:
        # An anchored pattern is hand-written regex: never escape or glob it.
        converted = raw
    # Regex indicators must be checked BEFORE glob: ``.*Foo.*`` contains
    # ``*`` but is a regex, not a glob — escaping or glob-converting
    # would corrupt it.
    elif "[" in raw or "(" in raw or any(ind in raw for ind in REGEX_INDICATORS):
        converted = raw
    elif "**" in raw or "*" in raw or "?" in raw:
        converted = glob_to_regex(raw)
    else:
        # Plain text — escape so dots, slashes, etc. are literal.
        converted = re.escape(raw)

    if anchored_start:
        # Re-anchor onto the FQN body. Without this the author's ``^file/…``
        # is matched against ``<uuid>::file/…`` and can never succeed — the
        # convention is created, shown in the UI, and binds to nothing. Two
        # live MUST conventions in this project sat at zero bindings for
        # exactly this reason. An author who spells the separator themselves
        # is left alone.
        if target == "fqn" and PROJECT_FQN_SEPARATOR not in converted:
            converted = f"^.*{PROJECT_FQN_SEPARATOR}{converted[1:]}"
    elif target == "fqn" and PROJECT_FQN_SEPARATOR not in converted:
        # Substring semantics — but "anywhere in the value" must mean anywhere in the BODY, for
        # the same reason the anchored branch above re-anchors: the author never asked about the
        # UUID and cannot see it. Leaving the substring free to match the prefix makes the id a
        # silent part of every pattern.
        #
        # Measured on this project, whose id happens to contain "c4":
        #
        #     .*c4.*   against the full FQN   55 607 of 55 610 entities  (99.99 %)
        #     .*c4.*   against the body            193                   ( 0.35 %)
        #
        # That pattern held 27 349 :DOCUMENTS edges — the largest single fan in the base — and
        # its author had written something reasonable about C4 diagrams. Which patterns explode
        # depends on a random UUID, so the failure differs per installation and there is nothing
        # in the pattern itself to look at.
        #
        # An author who spells the separator themselves is left alone, exactly as above.
        body = converted if converted.startswith(".*") else f".*{converted}"
        converted = f".*{PROJECT_FQN_SEPARATOR}{body}"
    elif not converted.startswith(".*"):
        # Substring semantics: the pattern may match anywhere in the value.
        converted = f".*{converted}"

    if not anchored_end and not converted.endswith(".*"):
        converted = f"{converted}.*"

    if validate_regex(converted) is None:
        logger.warning("Skipping invalid pattern (cannot normalise): %s", pattern)
        return None
    return converted


#: Shortest literal worth prefiltering on. Below this the index scan returns most of the store
#: and the extra predicate costs more than it saves; measured medians run around 23 characters,
#: so this only excludes the genuinely tiny.
MIN_PREFILTER_LITERAL = 3


def mandatory_literal(regex: str) -> str | None:
    """The longest substring every string matching ``regex`` MUST contain, or ``None``.

    A prefilter, never a replacement. Neo4j's ``=~`` can use **no** index — not one of the 44
    RANGE indexes on ``fqn`` — so a substring match costs a full scan of every entity, measured
    at ~215 ms per pattern on this project's 55 610 nodes. ``CONTAINS`` against a TEXT index is
    served by ``NodeIndexContainsScan``; measured on the production count query against its own
    predecessor: **4.0x** over fifteen patterns, **27x** over the full corpus of 3 439 (the
    spread is real — a broad pattern's literal still matches a lot).

    So the caller narrows with ``CONTAINS <literal>`` and still confirms with ``=~ <regex>``.
    The regex remains the authority on what matches; this only decides what is worth testing.

    **A false negative here is silent data loss** — an entry stops reaching code it documents,
    with nothing to indicate why — so anything not provably mandatory returns ``None`` and the
    caller falls back to the plain scan.

    The first version of this function guessed instead of refusing, and three of its answers
    were wrong. Each was found by a test, not by reading:

    * ``(?i).*routes\\.py.*`` returned ``routes.py``. Neo4j's ``CONTAINS`` is case-SENSITIVE
      while the regex is not, so ``Routes.PY`` matches the pattern and fails the prefilter.
      There are no ``(?i)`` patterns in this corpus today — the property held by coincidence.
    * ``(abcdefg)?xy`` returned ``abcdefg``, which the group makes optional.
    * ``[abcdefgh]xy`` returned ``abcdefgh``, which is a set of alternatives, not a literal.

    All three came from walking INTO a construct as if its contents were text. So a group, a
    class and a brace are skipped WHOLE — nothing inside one is ever claimed, whatever makes it
    optional or a set — and each ends the run before it: a literal is claimed only from the text
    BETWEEN constructs, which every match passes through. ``(abcdefg)?xyz`` yields ``xyz``,
    ``[abcdefgh]xyz`` yields ``xyz``, and a brace also drops the character it quantifies, which
    ``{0,n}`` makes optional. Escaped brackets are ordinary characters.

    What still REFUSES, each for its own reason: an inline flag anywhere (``(?i)``, ``(?i:…)``
    — it changes what CONTAINS would compare); a ``|`` outside every group (each branch's
    literal is another branch's absent one); and a construct whose end cannot be found by
    counting — unclosed, a class nested in a class (Java reads ``[a-z&&[^b]]`` as one class),
    or a class opening with ``]``, which Java and Python do not read alike.

    Refusing everything bracketed cost too much to stay the rule: measured 2026-09-30 over every
    enabled entity rule on the stand, 555 of the 557 ``fqn_match`` conditions with no literal
    held a group (``api_gateway\\.(main|uuid_guard)``, ``scripts/(pg|qdrant)_migrate\\.py``), and
    each such rule was asked about every entity of every branch file a read touched
    (`graph_service.domain.conventions._literal_prefilter`). The safety is held by
    ``tests/unit/test_shared/test_mandatory_literal.py``, which builds strings FROM each regex's
    parse tree and requires the literal in every one that matches.

    ``a+`` keeps its character (at least one occurrence); ``a*`` and ``a?`` drop it.
    """
    if not regex:
        return None

    runs: list[str] = []
    current: list[str] = []
    i = 0
    n = len(regex)
    while i < n:
        ch = regex[i]

        if ch == "\\" and i + 1 < n:
            nxt = regex[i + 1]
            # \d \w \s \b … are classes, not literals; only punctuation escapes a character.
            if nxt.isalnum():
                runs.append("".join(current))
                current = []
            else:
                current.append(nxt)
            i += 2
            continue

        if ch == "|":
            # Outside every group: no substring is common to all branches by construction.
            return None

        if ch in "([{":
            end = _construct_end(regex, i)
            if end is None:
                return None
            if ch == "{" and current:
                # A brace quantifies the character before it, and `{0,n}` makes it optional.
                current.pop()
            runs.append("".join(current))
            current = []
            i = end + 1
            continue

        if ch in "*?":
            # Applies to the character just read, which is therefore optional.
            if current:
                current.pop()
            runs.append("".join(current))
            current = []
            i += 1
            continue

        if ch in ".)]}^$+":
            runs.append("".join(current))
            current = []
            i += 1
            continue

        current.append(ch)
        i += 1

    runs.append("".join(current))
    best = max(runs, key=len, default="")
    return best if len(best) >= MIN_PREFILTER_LITERAL else None


#: What may follow ``(?`` in a group that changes nothing outside itself: non-capturing ``(?:``,
#: lookarounds ``(?=`` ``(?!`` ``(?<=`` ``(?<!``, and named groups ``(?<name>`` / ``(?P<name>``.
#: Anything else there is a flag.
_NEUTRAL_GROUP_OPENERS = frozenset(":=!<P")


def _construct_end(regex: str, start: int) -> int | None:
    """Where the group, class or brace opened at ``start`` closes — or ``None`` when that cannot
    be known by counting, or the construct is an inline flag (see `mandatory_literal`)."""
    opener = regex[start]
    if opener == "{":
        end = regex.find("}", start)
        return end if end > start else None
    if opener == "[":
        return _regex_class_end(regex, start)
    depth = 0
    i = start
    while i < len(regex):
        ch = regex[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            end = _regex_class_end(regex, i)
            if end is None:
                return None
            i = end + 1
            continue
        if ch == "(":
            if regex.startswith("(?", i) and regex[i + 2:i + 3] not in _NEUTRAL_GROUP_OPENERS:
                return None
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return None


def _regex_class_end(regex: str, start: int) -> int | None:
    """The ``]`` closing the class opened at ``start``, or ``None`` if counting cannot find it."""
    i = start + 1
    if regex.startswith("^", i):
        i += 1
    if regex.startswith("]", i):
        return None
    while i < len(regex):
        ch = regex[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            return None
        if ch == "]":
            return i
        i += 1
    return None


#: Longest anchor worth showing a reader before it stops being a name and becomes a wall.
#:
#: An anchor is rendered on the same line as an entry's title, in a hook's output, in a
#: terminal. Past this it wraps and pushes the title off the line it was meant to explain.
MAX_READABLE_ANCHOR = 48


def readable_anchor(pattern: str) -> str:
    """The author's anchor as a name a reader recognises, or ``""`` if it is not one.

    The inverse of :func:`normalize_pattern_for_match`, for display only — it lives beside
    that function so the two cannot drift, and it is deliberately lossy: everything it strips
    is scaffolding this module added or the author typed to make a regex match, none of which
    means anything to somebody reading why an entry arrived.

    Empty is a real answer and the important one. An anchor like ``.*`` or ``.*\\..*`` says
    only "everything", and a delivery that explains itself with "because: everything" is worse
    than one that says nothing: it spends the reader's attention and returns no address. The
    caller renders a reason only when there is one.
    """
    text = (pattern or "").strip()
    if not text:
        return ""

    # Scaffolding, outside in: the body confinement this module splices on, then the
    # wildcards an author wraps by habit.
    if PROJECT_FQN_SEPARATOR in text:
        text = text.rpartition(PROJECT_FQN_SEPARATOR)[2]
    while text.startswith(".*"):
        text = text[2:]
    while text.endswith(".*"):
        text = text[:-2]

    # `\.` is the overwhelmingly common escape in a path anchor and reads as noise; the rest
    # are left alone, because an anchor that still needs regex to be understood is one this
    # function should decline rather than half-clean.
    text = text.replace("\\.", ".").replace("\\-", "-").replace("\\_", "_")

    # An interior `.*` is the one piece of regex a reader takes in at a glance — it is how
    # anchors like `ui/src/.*Page.tsx` are written, and refusing them would drop the address
    # from a whole class of real rules. Shown as an ellipsis, it reads as the gap it is.
    text = text.replace(".*", "\u2026")

    # What survives has to look like a name. Anything still carrying regex control characters
    # is not one, and printing it invites the reader to parse instead of recognise.
    if any(c in text for c in "*+?[](){}|^$\\"):
        return ""
    # And a name has to name something: `.*\\..*` reduces to a lone dot, which is true of
    # every path in the project and addresses none of them.
    if not any(c.isalnum() for c in text):
        return ""
    if len(text) > MAX_READABLE_ANCHOR:
        # A path anchor is the most addressed thing there is — it names the reader's own
        # file — and refusing it for length would throw away the best address to keep the
        # weakest ones. Its tail carries the recognition, so the tail is what is shown.
        # Measured on the live stack: `tests/unit/test_claude_bridge/test_claude_code_runner.py`
        # is 55 characters, was declined, and was the only entry of ten to arrive unaddressed.
        tail = "/".join(text.split("/")[-2:])
        if "/" in text and len(tail) <= MAX_READABLE_ANCHOR:
            return f"\u2026/{tail}"
        return ""
    return text


# ---------------------------------------------------------------------------
# Path globs — the third convention scope (ADR-111)
# ---------------------------------------------------------------------------
#
# An entity-bound rule can only reach a file the graph already knows, because
# `bind_convention` materialises edges against base `:Entity` nodes. Measured over
# 200 commits of this repository: 29.4% of changed files are new, 32.7% of those
# would match a live entity rule, so 9.6% of changed files silently get no
# applicable rule — 14 of the 21 rules involved are MUST
# (`knowledge/decision/e29b77d4651b4d01a4e4c59d37c8ddb7`).
#
# A path glob is matched against the REQUEST PATH, a string, so it needs no
# entity, no FQN and no layer — which is both why it reaches a file about to be
# created and why it cannot re-open "widen the entity end, never the convention
# end": there is no entity end here to widen.


def glob_path_regex(pattern: str) -> str:
    """Translate a path glob into a regex over a POSIX path: the project's one glob dialect.

    What it does not do, first. It has no braces (``{a,b}``), no negation (``!x``) and no
    escapes (``\\*``): measured 2026-09-29 over 820 ``grep_code`` calls in every transcript on
    the development machine, 239 distinct globs, none used them. And it does not anchor: the
    caller decides whether a glob must cover the whole path (``re.fullmatch``, as path rules
    do) or only its tail (as ``grep_code`` does), because that is a decision about the reader,
    not about the glob.

    A segment that is exactly ``**`` stands for any number of whole directories, none
    included: ``src/**/*.py`` reaches ``src/a.py`` and ``src/a/b/c.py``, ``dags/**`` every
    file below ``dags/``, and a trailing ``/`` means the same as a trailing ``/**``. Within a
    segment ``*`` is any run of characters except ``/``, ``?`` one such character, and
    ``[...]`` a class (``[!...]`` negated) — the ``fnmatch`` meanings, never crossing a
    separator; ``**`` inside a longer segment (``a**b``) is one star, as in ``.gitignore``.
    Everything else is literal: a ``.`` matches a dot and nothing else.

    It replaced two dialects that disagreed. ``grep_code`` matched with ``Path.match``, where
    ``**`` is ONE directory, so ``server-spi-private/**/X.java`` answered nothing on a tree that
    has the file; path rules used :func:`glob_to_regex`, written for FQN patterns, whose ``.``
    is any character and whose ``**/`` needs at least one directory — ``**/*.md`` never reached
    ``CLAUDE.md`` at the repository root. That translator stays for FQN patterns, where its
    output goes to Neo4j's ``=~`` and substring semantics are the point.
    """
    if pattern.endswith("/"):
        pattern += "**"
    segments = pattern.split("/")
    last = len(segments) - 1
    out: list[str] = []
    needs_separator = False
    previous_was_globstar = False
    for index, segment in enumerate(segments):
        if segment == "**":
            if index == last:
                # Everything below the name before it; after nothing (or after another `**`),
                # every path there is.
                out.append("(?:/[^/]+)+" if needs_separator else "[^/]+(?:/[^/]+)*")
            elif not previous_was_globstar:
                # Any number of whole directories, none included — it carries its own separators.
                if needs_separator:
                    out.append("/")
                out.append("(?:[^/]+/)*")
                needs_separator = False
            previous_was_globstar = True
            continue
        if needs_separator:
            out.append("/")
        out.append(_glob_segment_regex(segment))
        needs_separator = True
        previous_was_globstar = False
    return "".join(out)


def glob_reaches_directory(pattern: str) -> Callable[[str], bool]:
    """Whether a directory can hold a path ``pattern`` names, both read from the same root.

    What it does not do, first: it answers only for a glob anchored at the root the directory is
    read from. A glob matched from the right (``*.py``) can be satisfied under any directory, and
    a caller matching that way must not ask.

    It is for a walker that must not open every directory. ``keycloak/services/**/*.java`` can
    only be satisfied under ``keycloak/services``, so ``ui/`` and ``keycloak/model`` need not be
    entered; below a ``**`` every directory stays open; and a glob without one names files at
    exactly its own depth, so nothing deeper is entered (``dags/*.py`` never opens ``dags/sub``).
    Directories are given as ``a/b/c``; the root is ``""``.
    """
    if pattern.endswith("/"):
        pattern += "**"
    segments = pattern.split("/")
    # The last segment names the FILE — unless it is `**`, which names directories too.
    directory_segments = segments if segments[-1] == "**" else segments[:-1]
    fixed: list[re.Pattern[str]] = []
    open_below = False
    for segment in directory_segments:
        if segment == "**":
            open_below = True
            break
        fixed.append(re.compile(_glob_segment_regex(segment)))

    def reaches(directory: str) -> bool:
        parts = [part for part in directory.split("/") if part]
        for depth, part in enumerate(parts):
            if depth >= len(fixed):
                return open_below
            if fixed[depth].fullmatch(part) is None:
                return False
        return True

    return reaches


def _glob_segment_regex(segment: str) -> str:
    """One path segment of a glob as regex: ``*``, ``?`` and ``[...]`` stay inside the segment."""
    out: list[str] = []
    index = 0
    while index < len(segment):
        char = segment[index]
        if char == "*":
            while index + 1 < len(segment) and segment[index + 1] == "*":
                index += 1
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[" and (end := _class_end(segment, index)) is not None:
            body = segment[index + 1:end]
            negated = body.startswith("!")
            if negated:
                body = body[1:]
            escaped = "".join(c if c == "-" else re.escape(c) for c in body)
            out.append(f"[^/{escaped}]" if negated else f"[{escaped}]")
            index = end
        else:
            out.append(re.escape(char))
        index += 1
    return "".join(out)


def _class_end(segment: str, start: int) -> int | None:
    """Index of the ``]`` closing the class opened at ``start``, or ``None`` when it never closes.

    As in ``fnmatch``, a ``]`` right after the opening ``[`` (or after its ``!``) is a member of
    the class, not its end; an unclosed ``[`` is a literal bracket.
    """
    index = start + 1
    if index < len(segment) and segment[index] == "!":
        index += 1
    if index < len(segment) and segment[index] == "]":
        index += 1
    while index < len(segment) and segment[index] != "]":
        index += 1
    return index if index < len(segment) else None


def repo_path_readings(path: str, repo_roots: Sequence[str]) -> tuple[tuple[str, str], ...]:
    """Every way to read *path* as ``(repository, path from that repository's root)``.

    Repository ``""`` means "from the root of a repository the text does not name". The
    repository is read off by NAME: a first segment is one only when it IS one of ``repo_roots``,
    the project's repository directories. Never "the first segment" — measured 2026-09-23 it is
    not a repository everywhere: branch overlays store paths without it, and one project stores
    ``packages/…`` under a repository named ``e2e-import-target``. A directory whose name merely
    starts like a repository's (``ai-council-old/``) is not that repository.

    A first segment that does name a repository is ALSO read as a directory at a repository's
    root, so such a path has two readings. A repository routinely holds a top-level directory of
    its own name — a Python package (``mem0/mem0/…``) — and the text alone cannot say which is
    meant: read only as the repository, no spelling of a glob reached every road (defect
    f98e1d65, 2026-11-16). The reader tries both; neither is a guess about the author.
    """
    subject = path.lstrip("/")
    head, _, rest = subject.partition("/")
    if head and head in repo_roots:
        return (head, rest), ("", subject)
    return (("", subject),)


def path_matches_globs(
    path: str, globs: Sequence[str], repo_roots: Sequence[str] = (),
) -> bool:
    """True when *path* matches at least one of *globs*, both read from the repository root.

    What it does not do, first. It cannot tell which repository an UNPREFIXED path belongs to in a
    project of several: such a path is matched repository-relative against every glob, so a glob
    restricted to one repository still reaches it — the caller did not say, and refusing on a guess
    would drop a rule that may apply. Nor does it know the roots itself: with ``repo_roots`` empty
    (state-service unreachable, or a caller that never asked) both sides are compared exactly as
    spelled, which is how every path rule behaved before ADR-148. And a glob whose first directory
    is named like ANOTHER repository (``airflow/dags/**`` with a repository ``db-setup`` holding
    ``airflow/dags/``) also reaches that directory: it is one of the glob's readings.

    Callers spell one file several ways (ADR-148): the graph and a task stand from the PROJECT
    root (``ai-council/services/…``), the host hook and the reviewer usually from the repository
    root (``services/…``). Both sides are therefore read in every way they can be
    (:func:`repo_path_readings`), and the path matches when a pair of readings that do not name two
    different repositories matches. A glob without a repository's name governs that path in every
    repository; a glob starting with one governs that repository, and the directory of that name.
    In a project of ONE repository an unprefixed path is that repository's.

    The glob vocabulary is the project's one path dialect (:func:`glob_path_regex`): ``**`` is
    any number of directories, none included, ``*`` stops at a separator, ``?`` is a single
    character, and everything else is literal. The match is ANCHORED at both ends — without
    that, ``docs/*.md`` would also claim ``other/docs/x.md``, and an author naming one directory
    would silently govern every directory of that name. Only a repository's name is ever
    stripped, so the anchoring survives.

    An empty ``globs`` reaches NOTHING. A half-written rule must be inert, not a project-wide MUST
    on every file — the loudest possible consequence for the smallest possible mistake. An empty
    ``path`` likewise: a caller that could not resolve one must not be handed every path rule.

    A glob that cannot be compiled is SKIPPED, and the ones beside it still decide. The direction
    is deliberate: a missing rule is visible to its author in the editor, while raising here would
    take convention delivery down for the file.
    """
    if not path or not globs:
        return False
    sole = repo_roots[0] if len(repo_roots) == 1 else ""
    readings = [(repo or sole, rest) for repo, rest in repo_path_readings(path, repo_roots)]
    return any(_glob_reaches(glob, readings, repo_roots, sole) for glob in globs)


def _glob_reaches(
    glob: str, readings: Sequence[tuple[str, str]], repo_roots: Sequence[str], sole: str,
) -> bool:
    """Does one glob, in any of its readings, match one of the path's readings?"""
    for glob_repo, pattern in repo_path_readings(glob, repo_roots):
        try:
            expr = re.compile(glob_path_regex(pattern))
        except re.error:
            logger.warning("Skipping unusable path glob on a convention: %s", glob)
            return False
        glob_repo = glob_repo or sole
        for path_repo, subject in readings:
            if glob_repo and path_repo and glob_repo != path_repo:
                continue
            if expr.fullmatch(subject):
                return True
    return False
