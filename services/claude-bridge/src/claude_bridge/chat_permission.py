"""The AI Chat's ``permission_decider`` — one gate, parameterized by :class:`ChatPolicy`.

The Mode 5 control-protocol turn has ``stdin=PIPE`` and a stdio permission prompt,
so every tool that is not pre-approved in ``--allowedTools`` routes to THIS
decider. It is therefore the authoritative gate, and it is where the two chat
profiles actually differ:

* ``analyst`` — inspection only. Read-only git, GET/HEAD fetches, read-only SQL,
  and file writes confined to the session's scratch directory. The Bash token
  gate below is the analyst gate.
* ``operator`` — a TRUSTED session with an UNRESTRICTED shell. ``allows_shell``
  short-circuits :func:`_is_allowed_bash` to permit ANY non-empty command (shell
  variables, command substitution, pipes, any binary). This is the only coherent
  way to allow an authenticated request (``KEY=$(jq …); curl -H "…: $KEY" …``):
  once ``$(...)`` is permitted a per-command allow-list cannot bound the command.
  The boundary for an operator is the OS, not this parser — see the SECURITY
  POSTURE note. Scratch write-tools and knowledge-project pinning still apply.

Note that ``--allowedTools`` MUST stay minimal and free of Bash: a tool
pre-approved there never reaches this decider, so a ``Bash(...)`` allow rule
(in ``--allowedTools`` OR in an ambient ``settings.json`` ``permissions.allow``)
would bypass this gate entirely — for BOTH profiles, letting an analyst run what
only an operator should. The runner therefore isolates the chat's settings so
that ``canUseTool`` (this decider) is the sole Bash authority; all profile
differences live here.

``AskUserQuestion`` / ``ExitPlanMode`` never arrive: the can_use_tool dispatcher
routes those to the ``question_router`` before consulting the decider.

SECURITY POSTURE — read this before relying on the Bash policy
--------------------------------------------------------------
This is a best-effort GUARDRAIL over a COOPERATIVE model, NOT an OS sandbox. It
applies to the ANALYST profile only — the OPERATOR profile runs an unrestricted
shell and is exempt from everything in this section (see the OPERATOR note below).

The analyst Bash gate parses the command string with a flat token allow-list
(read-only git — incl. ``fetch`` / ``ls-remote`` — curl/wget under the flag policy
below, read-only database queries via psql / mysql / sqlite3 / redis-cli /
cypher-shell, and a small set of read-only stdin→stdout filters that may be PIPED
after them, e.g. ``git log | grep x | head``); it rejects the shell constructs
that would smuggle a hidden command past that parse — substitution ``$(...)`` /
backticks, parameter expansion ``$VAR`` / ``${...}``, embedded newlines, and file
redirects (the only redirect tolerated is the fd-merge ``2>&1``, which writes no
file). That closes the practical bypasses, but string-parsing a shell is
inherently leaky: exotic quoting / escaping could still slip something through.

The REAL boundary must be the OS, because the chat's ``claude`` runs UNSANDBOXED
as the host bridge user — any Bash escape (or a bug in this parser), and every
operator command, is host RCE, not a contained failure. For an untrusted-prompt /
multi-user deployment, run the chat runner in a sandbox (sysbox like the
workspace, or an unprivileged user + network-egress allow-list + read-only FS)
rather than trusting this allow-list. Threat surface includes prompt injection
from fetched web content (WebFetch / curl pull external text the model may act
on) — which is why the ANALYST curl gate refuses mutating requests entirely and,
where it once allowed operator mutations, aimed them only at external addresses
(:mod:`claude_bridge.egress_policy`, now reached only on the analyst path).

The analyst DB gate has the same posture: SQL/Cypher read-only-ness is enforced by
a statement-keyword policy (allowed first keyword per ``;``-separated statement +
a deny-regex for write keywords that can hide mid-statement, e.g.
``EXPLAIN ANALYZE DELETE``, ``WITH … INSERT``, ``SELECT … INTO``). A server-side
function with side effects invoked from a plain SELECT cannot be caught by
parsing — that residual risk is accepted for the cooperative-model threat model
and is one more reason the real boundary must be the OS / DB-account grants
(point the chat at a read-only DB user where it matters). Mutating SQL is denied
on the ANALYST path; the OPERATOR (full shell) can run it, so "read-only DB user"
is the only real control there.

OPERATOR PROFILE — full shell, and what that costs
--------------------------------------------------
The operator profile runs an UNRESTRICTED shell, so `$VAR` expansion and command
substitution work — an API token can be read from a file at call time
(``KEY=$(jq -r .api_key ~/.svc.json); curl -H "…: $KEY" …``) instead of being
pasted literally. Two consequences the ``operate`` grant deliberately accepts:
(1) the token still passes through the running process and any command it echoes,
and tool invocations are persisted to the outbox / rendered in the UI, so a token
written literally still lands in the transcript — prefer reading it from a file or
a short-lived credential; (2) a full shell can also touch the (disposable) project
checkout, ``git push``, reach internal hosts, and — under prompt injection from
fetched web text — be steered into arbitrary host commands. Grant ``operate`` only
to trusted users, and sandbox the bridge for untrusted-prompt deployments.
"""
from __future__ import annotations

import os
import re
import shlex
from typing import Any, Final

from claude_bridge.can_use_tool_dispatch import PermissionDecider
from claude_bridge.chat_policy import ChatPolicy
from claude_bridge.egress_policy import is_external_url, looks_like_url

# Inspection tools that never mutate state. Mirrors the read-only chat
# ``--allowedTools`` whitelist (build_claude_command) plus the obvious read-only
# siblings, so a tool the CLI routes here (rather than pre-approving) is still
# allowed when it is genuinely read-only.
_READONLY_TOOLS: Final[frozenset[str]] = frozenset({
    "Read", "Glob", "Grep", "ToolSearch", "NotebookRead", "LS",
    # Web research — read-only (no project mutation): the analyst chat may look
    # things up / pull external docs. Enabled at the user's request.
    "WebSearch", "WebFetch",
})

# Read-only git subcommands. Never a working-tree / history mutation, in EITHER
# profile: ``push`` is a remote mutation, but the repository is the one thing the
# chat must never change — the workspace flow owns commits and pushes, with a
# review step and a push policy this surface does not have.
#
# ``fetch`` / ``ls-remote`` are network-READ operations: they update local refs
# (``origin/<branch>``, ``FETCH_HEAD``) so the analyst can inspect a branch that
# isn't in the lean single-branch clone (``git fetch origin <branch>`` →
# ``git log/diff origin/<branch>``), but never touch the working tree or rewrite
# history. They are the git sibling of the already-allowed read-only curl/wget;
# ``--upload-pack`` / ``--exec`` (run a command on the remote) are denied below.
_READONLY_GIT_SUBCOMMANDS: Final[frozenset[str]] = frozenset({
    "log", "diff", "show", "status", "blame", "branch", "tag", "remote",
    "rev-parse", "describe", "shortlog", "ls-files", "ls-tree", "cat-file",
    "reflog", "show-ref", "for-each-ref", "name-rev", "whatchanged",
    "fetch", "ls-remote",
})

# ``git fetch`` flags that run an arbitrary command on the remote side
# (``--upload-pack=<cmd>``; ``--exec`` is its documented alias). Not local RCE,
# but no analyst use-case needs them — deny the whole command if present.
_GIT_FETCH_DENY_FLAGS: Final[frozenset[str]] = frozenset({
    "--upload-pack", "--exec",
})

# Read-only stdin→stdout filters the chat may PIPE git/fetch output through
# (``git log | grep x | head``). Each only transforms stdin to stdout: it cannot
# write a file (redirects are denied globally; write-flags + path args are denied
# in :func:`_is_readonly_filter_segment`) nor read an arbitrary file (path-bearing
# tokens are rejected). ``cat`` / ``sed`` / ``awk`` / ``tee`` / ``rg`` are
# deliberately EXCLUDED — they read named files, write files, or recurse the FS.
_READONLY_FILTERS: Final[frozenset[str]] = frozenset({
    "grep", "egrep", "fgrep", "head", "tail", "wc", "sort", "uniq", "cut",
    "nl", "tr",
})

# Filter flags that read a pattern/input FILE or write an output FILE — denied so
# a "filter" can't become a file reader/writer (``grep -f patt``, ``sort -o f``,
# ``grep -r dir``). Combined with the path-token rejection below.
_FILTER_DENY_FLAGS: Final[frozenset[str]] = frozenset({
    "-f", "--file", "-o", "--output", "-r", "-R", "--recursive",
    "-d", "--directories", "--files0-from",
})

# The ONLY redirect tolerated: an fd-merge that writes no file (``git log 2>&1``
# folds stderr into stdout). Every other ``<`` / ``>`` token is a file redirect →
# denied. These are dropped before git/filter token validation (the real shell,
# not this parser, applies the redirect at exec time).
_FD_DUP_TOKENS: Final[frozenset[str]] = frozenset({"2>&1", "1>&2"})

# Network-fetch binaries the chat may run from Bash — the shell sibling of
# WebFetch. Read-only fetches (GET/HEAD, body-less) may reach ANY host, internal
# ones included, exactly as WebFetch always could. Mutating requests are gated by
# profile AND by :func:`claude_bridge.egress_policy.is_external_url`.
_NET_FETCH_COMMANDS: Final[frozenset[str]] = frozenset({"curl", "wget"})

# HTTP methods that do not change server state.
_SAFE_HTTP_METHODS: Final[frozenset[str]] = frozenset({"GET", "HEAD"})

# curl short flags that consume a value, either attached (``-XPOST``, ``-d@f``)
# or as the following token (``-X POST``). Needed so a value is never mistaken
# for a flag or a URL. Mapped to the canonical long name where the gate cares.
_CURL_SHORT_TO_LONG: Final[dict[str, str]] = {
    "X": "--request", "o": "--output", "d": "--data", "F": "--form",
    "T": "--upload-file", "D": "--dump-header", "c": "--cookie-jar",
    "K": "--config", "H": "--header", "u": "--user", "A": "--user-agent",
    "e": "--referer", "b": "--cookie", "E": "--cert", "w": "--write-out",
    "m": "--max-time", "y": "--speed-time", "Y": "--speed-limit",
}
# Short flags that take no value but still matter to the gate.
_CURL_SHORT_NOVALUE_TO_LONG: Final[dict[str, str]] = {
    "O": "--remote-name", "J": "--remote-header-name",
}

# Long flags that consume a value.
_CURL_VALUE_FLAGS: Final[frozenset[str]] = frozenset({
    "--request", "--output", "--data", "--data-raw", "--data-binary",
    "--data-ascii", "--data-urlencode", "--json", "--form", "--form-string",
    "--upload-file", "--dump-header", "--cookie-jar", "--config", "--header",
    "--user", "--user-agent", "--referer", "--cookie", "--cert", "--write-out",
    "--max-time", "--speed-time", "--speed-limit", "--url", "--output-dir",
    "--connect-timeout", "--retry", "--retry-delay", "--retry-max-time",
    "--proxy", "--resolve", "--interface", "--cacert", "--key",
})

# Denied in BOTH profiles. These write a file whose path the SERVER or a config
# file chooses (``-O`` uses the remote name, landing in cwd = the project),
# capture headers/cookies to disk, or read a config / local file that could carry
# any of the above (``-K``) or exfiltrate it (``-T`` uploads an arbitrary path).
_CURL_ALWAYS_DENY: Final[frozenset[str]] = frozenset({
    "--remote-name", "--remote-name-all", "--remote-header-name",
    "--output-dir", "--create-dirs",
    "--config", "--dump-header", "--cookie-jar", "--trace", "--trace-ascii",
    "--upload-file",
})

# Flags that carry a REQUEST BODY. Allowed only in the operator profile, and only
# toward an external host. Each has its own rule for when its value references a
# local FILE (see :func:`_curl_body_file_ref`).
_CURL_BODY_FLAGS: Final[frozenset[str]] = frozenset({
    "--data", "--data-raw", "--data-binary", "--data-ascii", "--data-urlencode",
    "--json", "--form", "--form-string",
})

# wget flags that write extra files, recurse, or send a body → denied in both
# profiles. wget stays a downloader: curl covers request bodies.
_WGET_DENY_FLAGS: Final[frozenset[str]] = frozenset({
    "-r", "--recursive", "-m", "--mirror", "-i", "--input-file",
    "-p", "--page-requisites", "-P", "--directory-prefix", "-N",
    "-c", "--continue", "-k", "--convert-links", "--save-cookies",
    "--post-data", "--post-file", "--body-data", "--body-file",
})

# Shell control operators that separate independent commands. Every segment of a
# compound command must pass — otherwise a benign leading ``git log`` would let a
# trailing ``&& rm -rf`` through.
_SHELL_SEPARATORS: Final[frozenset[str]] = frozenset({"&&", "||", ";", "|", "&"})

# ---------------------------------------------------------------------------
# Read-only database queries.
#
# The analyst chat serves QA / tech writers / managers as well as developers —
# answering their questions often means going to the project's LIVE data
# (PostgreSQL / MySQL / SQLite / Redis / Neo4j), not just the code. The gate
# therefore allows the common CLI clients, confined to READ statements by the
# keyword policy below. Flag policy per client: psql/mysql use a deny-list of
# the enumerable dangerous flags (file exec / file output / pager / variable
# injection — everything else is formatting), while redis-cli / cypher-shell /
# sqlite3 fail closed on anything outside a small known-flag surface.
# ---------------------------------------------------------------------------

# First keyword a ``;``-separated SQL statement may start with (read class).
# Everything else — INSERT/UPDATE/DDL, but also psql/mysql client escapes
# (``\!``, ``system``, ``source``) and sqlite dot-commands — fails this check.
_SQL_READONLY_STARTS: Final[frozenset[str]] = frozenset({
    "select", "with", "explain", "show", "table", "values", "describe", "desc",
})

# Write keywords that can hide MID-statement behind an allowed first keyword:
# ``EXPLAIN ANALYZE DELETE`` (executes the DML in PG), ``WITH x AS (…) INSERT``,
# ``SELECT … INTO tbl``, ``CREATE TABLE AS`` under EXPLAIN, plus SELECT-callable
# functions with side effects (nextval/setval, lo_import/lo_export, dblink,
# pg_terminate/cancel_backend, sqlite CLI writefile). Word-boundary match keeps
# ``created_at`` / ``updated_at`` / ``deleted_items`` safe; a quoted string
# literal containing a keyword is a tolerated false-positive (fail closed).
_SQL_WRITE_WORDS: Final[re.Pattern[str]] = re.compile(
    r"\b(insert|update|delete|merge|create|drop|alter|truncate|grant|revoke"
    r"|copy|into|writefile|lo_import|lo_export|dblink|nextval|setval"
    r"|pg_terminate_backend|pg_cancel_backend)\b",
    re.IGNORECASE,
)

# Informational psql meta-commands (``\dt`` / ``\d users`` / ``\l`` / ``\z`` /
# ``\sf func``). Anchored so ``\lo_import`` (reads a client file into the DB)
# cannot match via the ``\l`` prefix; ``\copy`` / ``\o`` / ``\!`` / ``\i`` are
# simply not in the alternation.
_PSQL_META_RE: Final[re.Pattern[str]] = re.compile(
    r"^\\(d[a-zA-Z+*]*|l\+?|list\+?|z\+?|conninfo|sf\+?|sv\+?)(\s|$)",
)

# psql flags that execute a script file, write an output/log file, or inject
# variables into the -c command (``-v x=… -c 'select :x'`` would bypass the SQL
# check). Everything else (connection, formatting) is harmless.
_PSQL_DENY_FLAGS: Final[frozenset[str]] = frozenset({
    "-f", "--file", "-o", "--output", "-L", "--log-file",
    "-v", "--variable", "--set",
})
# Letters of the denied psql short flags, caught in bundles (``-1f``).
_PSQL_DENY_LETTERS: Final[frozenset[str]] = frozenset("foLv")

# mysql flags that write a file (--tee), run a command (--pager), execute extra
# SQL (--init-command), enable local file loads, or pull any of those from an
# attacker-suppliable config file.
_MYSQL_DENY_FLAGS: Final[frozenset[str]] = frozenset({
    "--tee", "--pager", "--init-command", "--local-infile",
    "--load-data-local-dir", "--defaults-file", "--defaults-extra-file",
})

# redis-cli: connection flags that take a value / boolean formatting flags.
# Any OTHER flag fails closed (e.g. ``--eval`` runs Lua, ``--pipe`` mass-writes,
# ``--rdb`` dumps to a file). The first non-flag token is the command word.
_REDIS_VALUE_FLAGS: Final[frozenset[str]] = frozenset({
    "-h", "-p", "-s", "-a", "-u", "-n", "--user", "--pass",
})
_REDIS_BOOL_FLAGS: Final[frozenset[str]] = frozenset({
    "--no-auth-warning", "--tls", "--json", "--raw", "--csv", "-4", "-6",
})
# Redis commands that only read. Deliberately excludes SORT (has a STORE
# option), GETSET/GETDEL/GETEX (write or mutate expiry), CONFIG/CLIENT/CLUSTER/
# SCRIPT/FUNCTION/DEBUG (admin), and MONITOR/SUBSCRIBE (block forever).
_REDIS_READONLY_COMMANDS: Final[frozenset[str]] = frozenset({
    "get", "mget", "getrange", "strlen", "exists", "type", "ttl", "pttl",
    "keys", "scan", "randomkey", "dbsize", "info", "ping", "echo", "time",
    "lastsave", "memory", "object", "command", "select",
    "hget", "hmget", "hgetall", "hkeys", "hvals", "hlen", "hstrlen", "hscan",
    "hrandfield", "lrange", "llen", "lindex", "lpos",
    "smembers", "sismember", "smismember", "scard", "srandmember", "sscan",
    "sinter", "sintercard", "sunion", "sdiff",
    "zrange", "zrangebyscore", "zrangebylex", "zrevrange", "zrevrangebyscore",
    "zcard", "zcount", "zscore", "zmscore", "zrank", "zrevrank", "zscan",
    "zrandmember", "zdiff", "zinter", "zunion",
    "xrange", "xrevrange", "xlen", "xinfo",
    "bitcount", "bitpos", "getbit", "bitfield_ro", "pfcount",
    "geopos", "geodist", "geosearch", "geohash", "lcs", "touch",
})

# cypher-shell: known flags (value-taking / boolean); anything else — notably
# ``-f/--file`` (executes a script we can't inspect) — fails closed. Exactly
# one positional arg (the query) is required.
_CYPHER_VALUE_FLAGS: Final[frozenset[str]] = frozenset({
    "-a", "--address", "-u", "--username", "-p", "--password",
    "-d", "--database", "--format", "-P", "--param",
})
_CYPHER_BOOL_FLAGS: Final[frozenset[str]] = frozenset({"--non-interactive"})

_CYPHER_READONLY_STARTS: Final[frozenset[str]] = frozenset({
    "match", "optional", "return", "show", "explain", "profile", "with",
    "unwind", "use",
})
# CALL is denied wholesale (apoc.* procedures can write / reach the network);
# label/property introspection has read-only equivalents (SHOW, MATCH+labels()).
_CYPHER_WRITE_WORDS: Final[re.Pattern[str]] = re.compile(
    r"\b(create|merge|delete|detach|set|remove|drop|load|foreach|call"
    r"|grant|revoke|deny|alter|rename|start|stop|terminate)\b",
    re.IGNORECASE,
)

# File-mutating tools allowed ONLY inside the per-session scratch directory.
# Their target path is a clean, validatable argument — unlike a Bash redirect —
# so writes can be path-contained without parsing a shell.
_SCRATCH_WRITE_TOOLS: Final[frozenset[str]] = frozenset({
    "Write", "Edit", "MultiEdit", "NotebookEdit",
})

# MCP tools that PERSIST knowledge. The chat may READ any project the caller can
# see (friendly projects included), but knowledge is always written to the
# session's current project — otherwise a note about project A silently lands in
# B. The system prompt says so; this set is what makes it true.
# Which tools belong here is derived, not remembered:
# tests/unit/test_claude_bridge/test_every_knowledge_write_is_pinned_to_the_chat_s_project.py reads every
# MCP tool tagged Write that takes `project` and fails until it is listed here or exempted with a reason.
_KNOWLEDGE_WRITE_TOOLS: Final[frozenset[str]] = frozenset({
    "mcp__ai-council__store_knowledge",
    "mcp__ai-council__store_knowledge_files",
    "mcp__ai-council__batch_store_knowledge",
    "mcp__ai-council__update_knowledge",
    "mcp__ai-council__supersede_knowledge",
    "mcp__ai-council__delete_knowledge",
    "mcp__ai-council__merge_knowledge",
    "mcp__ai-council__import_project_knowledge",
    "mcp__ai-council__create_convention",
    "mcp__ai-council__update_convention",
    "mcp__ai-council__delete_convention",
    "mcp__ai-council__create_defect",
    "mcp__ai-council__update_defect",
})

_DENY_TOOL_ANALYST = (
    "This is a read-only chat — I can inspect the project (read files, run "
    "read-only git / HTTP / database queries) but can't modify files or change "
    "anything. I can still draft the change, query, or command for you to "
    "apply yourself."
)
_DENY_TOOL_OPERATOR = (
    "This chat can act on remote systems, but it cannot modify anything on this "
    "machine outside its scratch directory. That tool changes local state, so "
    "it's not available. I can draft the change for you to apply yourself."
)
_DENY_BASH_ANALYST = (
    "This chat only runs READ-ONLY commands: git inspection (git log / diff / "
    "show / status / blame / branch / fetch / ls-remote …), network fetches — "
    "curl (GET/HEAD, no file output) or wget with -O- (stream to stdout) — and "
    "database queries (psql -c / mysql -e / sqlite3 with SELECT-class SQL, "
    "redis-cli read commands, cypher-shell read-only Cypher), optionally piped "
    "through read-only filters (grep / head / tail / wc / sort / uniq / cut). "
    "No file writes, uploads, POST bodies, INSERT/UPDATE/DELETE/DDL, `git "
    "config` or other mutations, and no shell redirects except `2>&1`. Re-run "
    "within those limits, or ask me to inspect the repo."
)
_DENY_BASH_OPERATOR = (
    # Operator has a full shell (see ``_is_allowed_bash`` / ``allows_shell``), so
    # the only command this rejects is an empty one.
    "No command was provided. Send a non-empty Bash command."
)
_DENY_SCRATCH_WRITE = (
    "This chat can only write inside your scratch directory ({scratch}) — save "
    "any article / analysis / report / download there and it becomes "
    "downloadable. Writing anywhere else (the project, system paths) is not "
    "allowed."
)
_DENY_NO_SCRATCH = (
    "This chat has no writable directory in this session, so it cannot create "
    "files. I can output the content in chat instead."
)
_DENY_KNOWLEDGE_PROJECT = (
    "Knowledge is written only to the current project — call {tool} with "
    'project="{current}". Friendly projects are readable, never writable.'
)


def _split_segments(command: str) -> list[list[str]]:
    """Tokenize a shell command and split it into operator-separated segments.

    Returns one token list per segment. A parse failure (unbalanced quotes,
    etc.) yields ``[[]]`` so the caller denies — fail closed on anything we
    can't reason about.
    """
    try:
        tokens = shlex.split(command)
    except ValueError:
        return [[]]  # unparseable → one empty segment → denied
    segments: list[list[str]] = [[]]
    for tok in tokens:
        if tok in _SHELL_SEPARATORS:
            segments.append([])
        else:
            segments[-1].append(tok)
    return segments


def _is_readonly_git_segment(tokens: list[str]) -> bool:
    """True iff ``tokens`` is a ``git <read-only-subcommand> …`` invocation.

    Skips leading ``git -c key=val`` / ``-C path`` style global flags so a
    mutation can't hide behind them (``git -c x=y push`` must still be denied).
    """
    if not tokens or tokens[0] != "git":
        return False
    i = 1
    while i < len(tokens) and tokens[i].startswith("-"):
        # ``-c key=val`` / ``-C path`` take a value; bare flags don't.
        if tokens[i] in {"-c", "-C", "--git-dir", "--work-tree"}:
            i += 2
        else:
            i += 1
    if i >= len(tokens):
        return False  # bare ``git`` / only flags → nothing to inspect → deny
    subcommand = tokens[i]
    if subcommand not in _READONLY_GIT_SUBCOMMANDS:
        return False
    # ``git fetch`` may not smuggle a remote-side command via
    # ``--upload-pack`` / ``--exec`` (matched bare or as ``--flag=value``).
    return not (
        subcommand == "fetch"
        and any(
            tok.split("=", 1)[0] in _GIT_FETCH_DENY_FLAGS
            for tok in tokens[i + 1 :]
        )
    )


# Shell constructs a FLAT token allow-list cannot safely reason about, because
# they make the shell run something our per-token checks never see:
#   * command substitution ``$(...)`` / backticks  → ``curl https://x/$(rm -rf y)``
#   * parameter expansion ``$VAR`` / ``${...}``     → ``$IFS`` tricks, nested subst
#   * an embedded newline                            → a command separator bash
#                                                      honours but shlex flattens
# Any of these in the raw command → deny outright (we can't prove it's read-only).
_DANGEROUS_SHELL_CHARS: Final[str] = "`$\n\r"


def _has_dangerous_metachars(command: str) -> bool:
    return any(c in command for c in _DANGEROUS_SHELL_CHARS)


def _has_redirect(tokens: list[str]) -> bool:
    """A shell redirect (``>`` / ``>>`` / ``<`` / ``2>`` …) writes or reads a file
    regardless of the command (``git log > /etc/x``). shlex keeps redirect
    operators as tokens and a legitimate URL/flag never contains a literal
    ``<`` / ``>`` (they'd be percent-encoded), so any whitespace-free token
    bearing one is a redirect → deny. Applied to EVERY segment.

    A token CONTAINING whitespace can only have come from a QUOTED argument
    (that is the only way shlex yields it as one token), and the real shell
    never treats a quoted ``<`` / ``>`` as a redirect — so such tokens are data,
    e.g. a SQL comparison ``-c "… WHERE a > 5"`` or a Cypher relationship arrow
    ``"MATCH (a)-[:R]->(b) RETURN b"``, not redirects.

    The other exception is the fd-merge ``2>&1`` (and ``1>&2``): it redirects one
    file descriptor onto another, writing NO file, and is the idiom the model
    reaches for to capture stderr (``git fetch origin x 2>&1``)."""
    return any(
        ("<" in t or ">" in t)
        and t not in _FD_DUP_TOKENS
        and not any(c.isspace() for c in t)
        for t in tokens
    )


def _is_readonly_filter_segment(tokens: list[str]) -> bool:
    """True iff ``tokens`` is a read-only stdin→stdout filter (see
    :data:`_READONLY_FILTERS`). Only valid as a DOWNSTREAM pipe segment — the
    caller anchors the first segment to git/fetch so a bare ``grep``/``wc`` can't
    be the whole command.

    Denied: a write/read-file flag (:data:`_FILTER_DENY_FLAGS`) or any
    path-bearing token (contains ``/``) — together these stop a "filter" from
    reading an arbitrary file (``grep secret /etc/passwd``, ``grep -f /tmp/p``)
    or writing one (``sort -o /tmp/out``). Redirects are already rejected
    globally."""
    if not tokens or tokens[0] not in _READONLY_FILTERS:
        return False
    for tok in tokens[1:]:
        if "/" in tok:
            return False
        if tok.split("=", 1)[0] in _FILTER_DENY_FLAGS:
            return False
    return True


def _is_within_scratch(target: str, scratch_real: str) -> bool:
    """True iff ``target`` resolves to a path strictly inside ``scratch_real``.

    Security-critical containment: this ONE predicate is what keeps the project
    tree clean, for Write/Edit tools and for ``curl -o`` / ``wget -O`` alike.
    ``target`` must be an ABSOLUTE path (relative paths are ambiguous against the
    repo cwd — rejected; the agent is told the absolute scratch path).
    ``os.path.realpath`` canonicalises through symlinks even for a not-yet-created
    file (Write creates it), so ``scratch/link -> /etc`` escapes resolve OUTSIDE
    scratch and are denied. ``commonpath`` compares whole path components, so a
    sibling like ``scratch-evil`` cannot masquerade as being under ``scratch``.
    """
    if not scratch_real or not target or not os.path.isabs(target):
        return False
    real = os.path.realpath(target)
    if real == scratch_real:
        return False  # the scratch dir itself is not a writable file target
    try:
        return os.path.commonpath([real, scratch_real]) == scratch_real
    except ValueError:
        # Different drives / mixed absolute-relative — not contained.
        return False


def _curl_flags(tokens: list[str]) -> tuple[list[tuple[str, str | None]], list[str]]:
    """Normalise a curl invocation into ``(flags, positionals)``.

    Flags are canonical long names paired with their value (``None`` when the
    flag takes none). Both attached (``-XPOST``, ``-o/tmp/x``, ``--data=x``) and
    detached (``-X POST``, ``--data x``) forms are handled, as are bundles
    (``-fsSL``, ``-sO``, ``-qO-``): letters are consumed left to right until one
    takes a value, and the remainder of the token becomes that value.

    A malformed invocation (a value-taking flag with nothing after it) yields a
    flag with ``None`` value; callers that need the value must fail closed.
    """
    flags: list[tuple[str, str | None]] = []
    positionals: list[str] = []
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok.startswith("--"):
            name, sep, value = tok.partition("=")
            if sep:
                flags.append((name, value))
            elif name in _CURL_VALUE_FLAGS:
                flags.append((name, tokens[i + 1] if i + 1 < n else None))
                i += 1
            else:
                flags.append((name, None))
        elif tok.startswith("-") and len(tok) > 1:
            rest = tok[1:]
            while rest:
                letter, rest = rest[0], rest[1:]
                if letter in _CURL_SHORT_TO_LONG:
                    long = _CURL_SHORT_TO_LONG[letter]
                    if rest:
                        flags.append((long, rest))
                    else:
                        flags.append((long, tokens[i + 1] if i + 1 < n else None))
                        i += 1
                    break
                flags.append((_CURL_SHORT_NOVALUE_TO_LONG.get(letter, f"-{letter}"), None))
        else:
            positionals.append(tok)
        i += 1
    return flags, positionals


def _curl_body_file_ref(flag: str, value: str) -> str | None:
    """The local path a body flag's value reads, or ``None`` when it reads none.

    curl's file syntax is per-flag, and getting it wrong in either direction is
    bad: too loose and ``-d @/etc/passwd`` exfiltrates a file; too strict and a
    JSON body containing an e-mail address is refused. Rules:

    * ``--data`` / ``--data-binary`` / ``--data-ascii`` / ``--json`` — a file iff
      the value STARTS with ``@``. ``@-`` is stdin, not a file.
    * ``--data-raw`` / ``--form-string`` — never a file, by curl's own definition.
    * ``--data-urlencode`` — ``@file`` or ``name@file``.
    * ``--form`` — ``name=@file`` or ``name=<file``.
    """
    if flag in {"--data-raw", "--form-string"}:
        return None
    if flag == "--form":
        _, sep, rhs = value.partition("=")
        if sep and rhs[:1] in {"@", "<"}:
            return rhs[1:]
        return None
    if flag == "--data-urlencode":
        if value.startswith("@"):
            return value[1:]
        name, sep, rhs = value.partition("@")
        return rhs if sep and "=" not in name else None
    if value.startswith("@"):
        return value[1:]
    return None


def _curl_is_allowed(tokens: list[str], policy: ChatPolicy, scratch_real: str) -> bool:
    """The curl policy, in one place.

    Read-only (GET/HEAD, no body) fetches are allowed in both profiles and may
    reach any host — same reach WebFetch always had. A MUTATING request (any
    other method, or a request body) requires the operator profile and an
    external destination. Writing the response to a file requires the operator
    profile and a path inside scratch.
    """
    flags, positionals = _curl_flags(tokens[1:])
    method = "GET"
    has_body = False
    urls = [tok for tok in positionals if looks_like_url(tok)]

    for flag, value in flags:
        if flag in _CURL_ALWAYS_DENY:
            return False
        if flag == "--url":
            if value is None:
                return False
            urls.append(value)
        elif flag == "--request":
            if value is None:
                return False
            method = value
        elif flag == "--output":
            if value is None or not policy.allows_downloads:
                return False
            if not _is_within_scratch(value, scratch_real):
                return False
        elif flag in _CURL_BODY_FLAGS:
            if value is None or not policy.allows_remote_writes:
                return False
            has_body = True
            ref = _curl_body_file_ref(flag, value)
            # ``@-`` is stdin (no file); any real path must live in scratch, so a
            # downloaded attachment can be posted but ``/etc/passwd`` cannot.
            if ref is not None and ref != "-" and not _is_within_scratch(ref, scratch_real):
                return False

    if method.upper() in _SAFE_HTTP_METHODS and not has_body:
        return True
    if not policy.allows_remote_writes:
        return False
    # A mutating request must have a destination we can prove is external.
    if not urls:
        return False
    return all(is_external_url(url, policy.allowed_internal_hosts) for url in urls)


def _wget_output_target(tokens: list[str]) -> str | None:
    """wget's ``-O`` value: ``"-"`` for stdout, a path, or ``None`` when absent.

    wget writes a file by DEFAULT (into cwd — the project), so a missing ``-O``
    is never acceptable. Handles ``-O-``, ``-O -``, ``--output-document=-`` and
    bundles such as ``-qO-``.
    """
    for j, tok in enumerate(tokens[1:], start=1):
        if tok.startswith("--output-document="):
            return tok.split("=", 1)[1]
        if tok == "--output-document":
            return tokens[j + 1] if j + 1 < len(tokens) else None
        if tok == "-O":
            return tokens[j + 1] if j + 1 < len(tokens) else None
        if tok.startswith("-") and not tok.startswith("--") and "O" in tok:
            attached = tok.split("O", 1)[1]
            if attached:
                return attached
            return tokens[j + 1] if j + 1 < len(tokens) else None
    return None


def _wget_is_allowed(tokens: list[str], policy: ChatPolicy, scratch_real: str) -> bool:
    """wget is a downloader: stream to stdout, or (operator) save into scratch."""
    for tok in tokens[1:]:
        if tok.split("=", 1)[0] in _WGET_DENY_FLAGS:
            return False
    target = _wget_output_target(tokens)
    if target is None:
        return False  # would write the remote-named file into the project cwd
    if target == "-":
        return True
    return policy.allows_downloads and _is_within_scratch(target, scratch_real)


def _is_net_fetch_segment(
    tokens: list[str], policy: ChatPolicy, scratch_real: str,
) -> bool:
    """True iff ``tokens`` is a curl/wget invocation this policy permits.
    (Redirects + shell metachars are rejected globally in :func:`_is_allowed_bash`.)
    """
    if not tokens or tokens[0] not in _NET_FETCH_COMMANDS:
        return False
    if tokens[0] == "curl":
        return _curl_is_allowed(tokens, policy, scratch_real)
    return _wget_is_allowed(tokens, policy, scratch_real)


def _sql_is_readonly(sql: str) -> bool:
    """Keyword policy for a SQL command string (see the constants above).

    Every ``;``-separated statement must start with a read-class keyword
    (leading ``(`` of a parenthesized UNION arm is skipped) and the WHOLE
    string must be free of the mid-statement write keywords. Backslashes are
    denied outright — they are client escapes (psql meta, mysql ``\\!``), never
    part of read-only SQL the model needs.
    """
    if "\\" in sql:
        return False
    statements = [s.strip() for s in sql.split(";") if s.strip()]
    if not statements:
        return False
    for stmt in statements:
        first = stmt.lstrip("(").split(None, 1)[0].lower() if stmt.lstrip("(") else ""
        if first not in _SQL_READONLY_STARTS:
            return False
    return not _SQL_WRITE_WORDS.search(sql)


def _psql_command_ok(sql: str) -> bool:
    """A single psql ``-c`` value: read-only SQL, or ONE informational meta."""
    sql = sql.strip()
    if sql.startswith("\\"):
        return (
            _PSQL_META_RE.match(sql) is not None
            and sql.count("\\") == 1
            and ";" not in sql
        )
    return _sql_is_readonly(sql)


def _psql_is_safe(tokens: list[str]) -> bool:
    """``psql … -c '<read-only sql>'`` — at least one ``-c``, every one checked;
    script/output/variable flags denied. Positionals (dbname / conninfo URI)
    are connection data and pass through."""
    commands: list[str] = []
    i, n = 1, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in {"-c", "--command"}:
            if i + 1 >= n:
                return False
            commands.append(tokens[i + 1])
            i += 2
            continue
        if tok.startswith("--command="):
            commands.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok.startswith("-c") and not tok.startswith("--") and len(tok) > 2:
            commands.append(tok[2:])  # attached form: -c'select …'
            i += 1
            continue
        if tok.split("=", 1)[0] in _PSQL_DENY_FLAGS:
            return False
        if (
            tok.startswith("-")
            and not tok.startswith("--")
            and any(ch in _PSQL_DENY_LETTERS for ch in tok[1:])
        ):
            return False  # denied short flag, possibly bundled (``-1f``)
        i += 1
    return bool(commands) and all(_psql_command_ok(c) for c in commands)


def _mysql_is_safe(tokens: list[str]) -> bool:
    """``mysql … -e '<read-only sql>'`` — at least one ``-e``, every one checked;
    file/pager/init-command/config flags denied. Client escapes (``system`` /
    ``source`` / ``\\!``) fail the SQL keyword policy."""
    commands: list[str] = []
    i, n = 1, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in {"-e", "--execute"}:
            if i + 1 >= n:
                return False
            commands.append(tokens[i + 1])
            i += 2
            continue
        if tok.startswith("--execute="):
            commands.append(tok.split("=", 1)[1])
            i += 1
            continue
        if tok.startswith("-e") and not tok.startswith("--") and len(tok) > 2:
            commands.append(tok[2:])
            i += 1
            continue
        if tok.split("=", 1)[0] in _MYSQL_DENY_FLAGS:
            return False
        i += 1
    return bool(commands) and all(_sql_is_readonly(c) for c in commands)


def _sqlite_is_safe(tokens: list[str]) -> bool:
    """``sqlite3 [flags] <db-file> '<read-only sql>'`` — exactly two positionals
    (no interactive mode); ``-cmd`` / ``-init`` (execute hidden SQL/dot-commands)
    and ``-A…`` (archive mode extracts files) denied. sqlite accepts one or two
    leading dashes for every flag, hence the ``lstrip``. Dot-commands in the SQL
    arg fail the keyword policy (``.shell`` / ``.output`` never start with a
    read keyword). A value-taking formatting flag makes its value look like a
    third positional → denied, fail closed."""
    positionals: list[str] = []
    for tok in tokens[1:]:
        if tok.startswith("-"):
            flag = tok.lstrip("-")
            if flag in {"cmd", "init", "append"} or flag.startswith("A"):
                return False
            continue
        positionals.append(tok)
    if len(positionals) != 2:
        return False
    return _sql_is_readonly(positionals[1])


def _redis_is_safe(tokens: list[str]) -> bool:
    """``redis-cli [conn flags] <READ-COMMAND> [args…]`` — the first non-flag
    token must be a read-only command; its arguments are keys/patterns (data).
    Unknown flags fail closed (``--eval`` / ``--pipe`` / ``--rdb`` …)."""
    i, n = 1, len(tokens)
    while i < n:
        tok = tokens[i]
        if tok in _REDIS_VALUE_FLAGS:
            i += 2
            continue
        if tok in _REDIS_BOOL_FLAGS:
            i += 1
            continue
        if tok.startswith("-"):
            return False
        return tok.lower() in _REDIS_READONLY_COMMANDS
    return False  # no command word at all


def _cypher_is_readonly(query: str) -> bool:
    """Keyword policy for a Cypher query — read-clause starts per ``;``-separated
    statement, plus a deny-regex for write clauses that appear mid-query
    (``MATCH … SET/DELETE``) and for CALL."""
    statements = [s.strip() for s in query.split(";") if s.strip()]
    if not statements:
        return False
    for stmt in statements:
        first = stmt.split(None, 1)[0].lower()
        if first not in _CYPHER_READONLY_STARTS:
            return False
    return not _CYPHER_WRITE_WORDS.search(query)


def _cypher_is_safe(tokens: list[str]) -> bool:
    """``cypher-shell [conn flags] '<read-only cypher>'`` — exactly one
    positional (the query); unknown flags — notably ``-f/--file`` — fail
    closed."""
    queries: list[str] = []
    i, n = 1, len(tokens)
    while i < n:
        tok = tokens[i]
        base = tok.split("=", 1)[0]
        if base in _CYPHER_VALUE_FLAGS:
            i += 1 if "=" in tok else 2
            continue
        if tok in _CYPHER_BOOL_FLAGS:
            i += 1
            continue
        if tok.startswith("-"):
            return False
        queries.append(tok)
        i += 1
    return len(queries) == 1 and _cypher_is_readonly(queries[0])


def _is_db_query_segment(tokens: list[str]) -> bool:
    """True iff ``tokens`` is a read-only database query via a known CLI client
    (see the DB policy constants above). Identical in both profiles: a live
    database has no per-request authorization the way an HTTP API does."""
    if not tokens:
        return False
    cmd = tokens[0]
    if cmd == "psql":
        return _psql_is_safe(tokens)
    if cmd in {"mysql", "mariadb"}:
        return _mysql_is_safe(tokens)
    if cmd == "sqlite3":
        return _sqlite_is_safe(tokens)
    if cmd == "redis-cli":
        return _redis_is_safe(tokens)
    if cmd == "cypher-shell":
        return _cypher_is_safe(tokens)
    return False


def _is_allowed_bash(
    tool_input: dict[str, Any], policy: ChatPolicy, scratch_real: str,
) -> bool:
    """Each segment must be a read-only git invocation OR a curl/wget fetch the
    policy permits OR a read-only database query (psql / mysql / sqlite3 /
    redis-cli / cypher-shell) OR — for a DOWNSTREAM pipe segment only — a
    read-only stdin→stdout filter (``git log | grep x | head``). A compound
    command passes only if EVERY segment does (``curl url && rm x`` denied), no
    segment redirects to a file (``2>&1`` excepted), and the whole command is
    free of substitution / expansion / newline tricks that would smuggle a
    hidden command past the per-token checks.

    The FIRST segment must be git/fetch/db-query — never a bare filter — so the
    command is anchored to inspection rather than a standalone ``grep``/``cat``
    of the filesystem.

    This is a best-effort GUARDRAIL over a cooperative model, not an OS sandbox —
    see the module docstring on the residual risk and the real boundary.

    The OPERATOR profile is exempt from all of the above: ``policy.allows_shell``
    grants an unrestricted shell (the only coherent way to permit an authenticated
    request such as ``KEY=$(jq …); curl -H "…: $KEY" …`` — once command
    substitution is allowed the per-command allow-list cannot bound the command).
    Any non-empty command is therefore permitted; the boundary is the OS, per the
    module docstring. Only the read-only ANALYST path runs the token gate below.
    """
    command = tool_input.get("command")
    if not isinstance(command, str) or not command.strip():
        return False
    if policy.allows_shell:
        return True  # operator = trusted full shell; real boundary is the OS
    if _has_dangerous_metachars(command):
        return False
    segments = _split_segments(command)
    for idx, seg in enumerate(segments):
        if not seg or _has_redirect(seg):
            return False
        # Drop the fd-merge token (``2>&1``) — it's a real redirect the shell
        # applies at exec time, but it is not a command argument, so it must not
        # confuse the git/filter token validation below.
        clean = [t for t in seg if t not in _FD_DUP_TOKENS]
        if not clean:
            return False
        if (
            _is_readonly_git_segment(clean)
            or _is_net_fetch_segment(clean, policy, scratch_real)
            or _is_db_query_segment(clean)
        ):
            continue
        if idx > 0 and _is_readonly_filter_segment(clean):
            continue
        return False
    return True


def _write_target(tool_name: str, tool_input: dict[str, Any]) -> str:
    """The filesystem path a write-tool invocation targets ('' when absent).

    ``NotebookEdit`` carries ``notebook_path``; Write / Edit / MultiEdit carry
    ``file_path``.
    """
    key = "notebook_path" if tool_name == "NotebookEdit" else "file_path"
    path = tool_input.get(key, "")
    return path if isinstance(path, str) else ""


def _knowledge_project_ok(tool_input: dict[str, Any], policy: ChatPolicy) -> bool:
    """True iff a knowledge-write tool targets the session's current project.

    An empty ``project`` is NOT acceptable: the MCP server would fall back to its
    own ``AI_COUNCIL_DEFAULT_PROJECT`` environment variable, which has nothing to
    do with this chat session.
    """
    project = tool_input.get("project")
    if not isinstance(project, str) or not project.strip():
        return False
    wanted = {
        v.casefold()
        for v in (policy.current_project_id, policy.current_project_name)
        if v
    }
    return project.strip().casefold() in wanted


def build_permission_decider(policy: ChatPolicy) -> PermissionDecider:
    """The chat's authoritative gate for one session, bound to its policy.

    Deny-by-default: anything not in the read-only inspection set, the Council
    MCP surface, a policy-permitted Bash command, or a scratch-contained write is
    refused with a reason the model surfaces to the user.
    """
    scratch_real = os.path.realpath(policy.scratch_dir) if policy.scratch_dir else ""
    deny_tool = (
        _DENY_TOOL_OPERATOR if policy.allows_remote_writes else _DENY_TOOL_ANALYST
    )
    deny_bash = (
        _DENY_BASH_OPERATOR if policy.allows_remote_writes else _DENY_BASH_ANALYST
    )
    pins_knowledge = bool(policy.current_project_id or policy.current_project_name)

    async def permission_decider(
        tool_name: str, tool_input: dict[str, Any],
    ) -> tuple[bool, str]:
        if not tool_name:
            return False, deny_tool
        if tool_name in _SCRATCH_WRITE_TOOLS:
            if not policy.can_write_scratch:
                return False, _DENY_NO_SCRATCH
            if _is_within_scratch(_write_target(tool_name, tool_input), scratch_real):
                return True, ""
            return False, _DENY_SCRATCH_WRITE.format(scratch=scratch_real)
        if tool_name in _KNOWLEDGE_WRITE_TOOLS and pins_knowledge:
            if _knowledge_project_ok(tool_input, policy):
                return True, ""
            current = policy.current_project_name or policy.current_project_id
            return False, _DENY_KNOWLEDGE_PROJECT.format(
                tool=tool_name.removeprefix("mcp__ai-council__"), current=current,
            )
        if tool_name in _READONLY_TOOLS:
            return True, ""
        # Council MCP tools are the chat's value-add (architecture analysis,
        # code exploration, knowledge). Pre-approved in --allowedTools; allowed
        # here too as a safety net if the CLI routes them rather than pre-approving.
        # Knowledge WRITES were already pinned to the current project above.
        if tool_name.startswith("mcp__ai-council__"):
            return True, ""
        if tool_name == "Bash":
            if _is_allowed_bash(tool_input, policy, scratch_real):
                return True, ""
            return False, deny_bash
        return False, deny_tool

    return permission_decider


__all__ = ["build_permission_decider"]
