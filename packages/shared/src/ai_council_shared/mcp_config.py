"""Rendering the ``--mcp-config`` document for a spawned ``claude`` (single
source of truth).

Any host component that spawns a headless ``claude`` against the AI Council MCP
server (the chat bridge, the VM agent, the host ``agent-job-worker``) must hand
it a config whose ``ai-council`` server carries an ``Authorization: Bearer
<token>`` minted for the acting identity — never a shared admin key (see the KB
decision "AI Chat MCP scoped per dialog user (not shared admin key)"). The
mcp-server forwards that header verbatim to api-gateway, which scopes RBAC to the
token's subject (KB "MCP per-user auth: forward caller token").

This module holds the ONE renderer so every caller emits an identical document;
the token itself is minted with :func:`ai_council_shared.auth.mint_session_token`.
Where the document points is the caller's own setting. No spawner reads the host's
``~/.claude.json`` registration: it belongs to the interactive client and names the
address that client can reach, which for a spawner on the Council host is the long way
round (ADR-090, amendment 2026-10-01).
"""
from __future__ import annotations

from collections.abc import Collection
from typing import Literal, get_args

# The MCP server name every caller (install-hooks, VM agent, bridge, job worker)
# uses. A spawned claude keys the server by this exact name.
SERVER_NAME = "ai-council"

#: Header the mcp-server reads FIRST when resolving which session a tool call
#: belongs to (``mcp_server/telemetry/context.py``).
#:
#: It has to be us who fills it. MCP protocol revision 2026-07-28 made every
#: request self-contained — no ``initialize`` handshake and no ``Mcp-Session-Id``
#: — so the transport no longer carries identity between calls and never will
#: again. What it carries per request is ``clientInfo``, which is identical for
#: every session of the same client. Telemetry read the transport's session id
#: until the day mcp 2.0 reached the running server, and then read nothing:
#: 100% of calls attributed on 2026-08-17, zero on 2026-08-18.
#:
#: Every client of this server is one WE configure — the bridge writes a config
#: per session, the job worker per run, install-hooks per machine — so the
#: identity exists at the spawn site in each case. It simply was not travelling.
SESSION_ID_HEADER = "X-AI-Council-Session-ID"

#: Who filled the header above, stamped by the local stdio bridge
#: (the hook program's ``council-hooks mcp-bridge``) on every request:
#:
#:   ``hook``             the live SessionStart marker, checked against the client's start
#:                        time so it cannot be a previous tenant of a recycled pid
#:   ``hook-unverified``  the marker was there and one side could not produce a start time
#:   ``none``             a bridge is running and could not name the session
#:   ``spawner``          the host named its run — a Codex thread, a chat dialog, a host job or a
#:                        workspace task (``SESSION_SOURCE_SPAWNER``)
#:   *absent*             no bridge: the client speaks to us directly and cannot name itself
#:
#: The distinction earns its place in the ONE message an unattributed agent reads: "install
#: the bridge" and "the bridge is installed and its marker is missing" are different repairs,
#: and a notice offering the first to someone in the second state teaches people to ignore
#: notices. Read in ``mcp_server.telemetry.wrap``.
#:
#: **Attribution, not authentication.** Any local process can put any value in either header
#: — as it could in the direct HTTP registration. RBAC is resolved from the bearer token via
#: ``/auth/whoami``, and nothing may ever be granted on the strength of these two.
SESSION_SOURCE_HEADER = "X-AI-Council-Session-Source"

#: The ``SESSION_SOURCE_HEADER`` value of a session named by the host.
#: Without it such a caller read as "no bridge", and a refusal sent a chat or a job to run
#: install-hooks.sh — a remedy nothing inside either can apply (ADR-098).
SESSION_SOURCE_SPAWNER = "spawner"

#: Every value a client may put in ``SESSION_SOURCE_HEADER``.
#: The bridge ships without the repository and spells its own;
#: tests/unit/test_hooks/test_mcp_bridge.py holds the spellings together.
SessionSource = Literal["hook", "hook-unverified", "none", "spawner"]
SESSION_SOURCES: tuple[SessionSource, ...] = get_args(SessionSource)

#: What a tool call RECORDS as its session source when the header did not arrive at all — a
#: client talking to the server directly, with no bridge and no spawner to name it. Stamped by
#: the mcp-server, never sent by a client. Stored rather than left empty: an empty column means
#: the row predates the column (telemetry migration 024), and the two need different words.
SESSION_SOURCE_ABSENT = "absent"

#: The session sources a stored row can carry: what clients send, plus the server's own stamp.
RECORDED_SESSION_SOURCES: tuple[str, ...] = (*SESSION_SOURCES, SESSION_SOURCE_ABSENT)

#: What KIND of run the calling client belongs to, stamped by the process that started it —
#: a person's interactive client (the session bridge), a chat dialog (the chat bridge), a
#: workspace task (the VM agent), a background job (the job worker), or the release gate's smoke.
#:
#: MCP Live used to show all of them as one population, and they behave nothing alike: measured
#: 2026-10-21, 59 % of the window's calls were ticket distillation, so "list_knowledge found
#: nothing 56 %" described the distiller (87 % empty, as expected for a new ticket) and not the
#: people (11 %). The spawner knows what it is; nothing downstream can work it out — a session id's
#: prefix is a habit of one spawner, not a contract, and a list of prefixes would be a registry to
#: remember. Absent means "not declared" (a client started before the header existed), never
#: "a person". Attribution, not authentication, like the two headers above.
RUN_KIND_HEADER = "X-AI-Council-Run-Kind"

RunKind = Literal["interactive", "chat", "task", "job", "smoke"]

#: The closed set, derived from the type so the two cannot drift.
RUN_KINDS: tuple[RunKind, ...] = get_args(RunKind)

#: What a declared value outside its closed set is recorded as.
UNKNOWN_MARK = "unknown"


def recorded_mark(declared: str | None, vocabulary: Collection[str]) -> str:
    """How a caller's declaration is STORED: itself when ``vocabulary`` knows it, ``unknown``
    when it does not, and empty when nothing was declared.

    Kept rather than dropped: a spawner that misspells its kind has to show up as one, not read
    as "not declared". Bounded rather than passed through: any local process can put anything in
    a header, and the column that stores it is short — one oversized value would otherwise fail
    the insert of the whole batch it travels in. Not a judgement of who the caller is: these
    headers are attribution, never authentication.
    """
    value = (declared or "").strip()
    if not value:
        return ""
    return value if value in vocabulary else UNKNOWN_MARK

#: Which working tree the calling client was STARTED in: the first 16 hex digits of
#: sha256(`git rev-parse --show-toplevel`), stamped by the session bridge on every request.
#:
#: It is the key the gateway's branch memo files readings under — the same value the context hook
#: (`council-hooks context`) sends as ``tree`` — so a knowledge write can find the branch of ITS OWN
#: tree when its session has not reported one yet, instead of falling back to every tree of the
#: project and refusing.
#: `tests/unit/test_hooks/test_a_tree_has_one_identity_on_both_roads.py` executes both
#: derivations on the same repositories.
#:
#: What it does not say: where the client is NOW. A stdio server is spawned once, so a session
#: that moves to another worktree mid-way keeps naming the tree it started in; the gateway
#: therefore answers from the session's own readings first. Absent when the client did not
#: start inside a working tree. Attribution, not authentication, like the two above.
TREE_HEADER = "X-AI-Council-Tree"

#: The branch git reads in the tree the bridge names — `git rev-parse --abbrev-ref HEAD` in the
#: folder the client works in, measured ON EVERY TOOL CALL and not once at start-up, because a
#: session that switched branches must not anchor a write on the one it left (defect 09173aad).
#:
#: It is the same measurement the context hook sends (`council-hooks context`), taken one hop
#: earlier: the hook fires on a file operation, so a session that writes knowledge before opening
#: any file has no reading anywhere, and its entry was written as knowledge of the project with
#: "the writer's branch was not measured" although its checkout was right there (measured
#: 2026-12-14: a write at 07:34, the session's first file read at 07:36).
#:
#: A measurement, not the caller's recollection: the bridge runs git in the caller's own working
#: tree. The server uses it only where the gateway's memo has nothing — the hooks' reading of the
#: session's own tree is finer, since a stdio server is spawned once. Absent outside a tree, on a
#: detached HEAD, and from any client that does not run the bridge. Attribution, not
#: authentication, like the headers above.
BRANCH_HEADER = "X-AI-Council-Branch"

#: The `params._meta` key of a tool call under which the stdio bridge says what git knows about each
#: absolute path among the call's arguments: `{path: {repo_path, same_repository, remote, why}}`
#: (`repo_identity.file_facts` in the hook package). In the request body rather than a header because
#: a call may name dozens of paths, and an nginx in front of mcp-server refuses a header line over
#: 8 KB. Evidence for placing a path in a project, read by `mcp_server.caller_paths`; like the
#: headers above it narrows a question the caller may already ask and grants nothing.
PATH_FACTS_META = "ai-council/paths"

#: The one tool whose arguments name files the stdio bridge READS on the agent's machine
#: (`council-hooks/src/bridge/local_files.rs`) instead of carrying their text through the model. The bridge
#: recognises the call by this name and nothing else: reading files is a contract with one tool, not a
#: shape any tool's arguments could happen to have.
KNOWLEDGE_FILES_TOOL = "store_knowledge_files"

#: The `params._meta` key under which the bridge sends those files: `{path as the call named it:
#: {"shown", "text", "sha256", "bytes", "notes"}}`, or `{"shown", "refused": {"rule", "detail"}}` for a
#: file it would not send. Present and empty means a bridge that reads files and was given none; absent
#: means no bridge read anything — `mcp_server.tools.knowledge_files_tool` says which, in words.
KNOWLEDGE_FILES_META = "ai-council/files"

#: The largest file the bridge reads for a `store_knowledge_files` call, and the most file text one
#: call may carry, in bytes. Ten times the largest file measured for the tool fits the first
#: (`tests/scale_profile.py`). The bridge mirrors both as literals — it ships without the repository:
#: `council-hooks/src/bridge/local_files.rs`; the crate's own `tests/bridge.rs` holds the mirror equal
#: to these.
KNOWLEDGE_FILE_MAX_BYTES = 8 * 1024 * 1024
KNOWLEDGE_FILES_CALL_MAX_BYTES = 16 * 1024 * 1024

#: The largest MCP message mcp-server accepts over HTTP, in bytes. The MCP SDK refuses a larger body
#: with 413 before parsing it, and its own default (4 MiB) is smaller than one `store_knowledge_files`
#: call may legitimately be: the bridge reads up to `KNOWLEDGE_FILES_CALL_MAX_BYTES` of file text per
#: call, and JSON escaping adds to it. Twice that budget leaves the escaping room; the bridge measures
#: the encoded message against this number before sending and refuses a larger one in words. It mirrors
#: this as a literal, held equal like the two limits above.
MCP_MAX_REQUEST_BODY_BYTES = 32 * 1024 * 1024

#: The environment variable through which a SPAWNER tells the hooks of the `claude` it starts which
#: session its MCP calls are named with. The chat bridge names them by the dialog (`ws_id`), while
#: the hooks report under the CLI's own session id, which no MCP call of that dialog carries — so a
#: branch the hooks measured could never be found by the dialog's knowledge write.
#: The context hook (`council-hooks/src/hooks/context_delivery.rs`) sends it to the gateway as ``spawner_session``;
#: tests/unit/test_claude_bridge/test_the_chat_s_hooks_speak_as_the_dialog.py holds the spellings together.
SPAWNER_SESSION_ENV = "AI_COUNCIL_SPAWNER_SESSION_ID"

#: An INTERACTIVE client cannot fill ``SESSION_ID_HEADER`` itself, whatever template it is
#: given: MCP header templates are resolved before the client mints its session id, so the
#: value is empty on every interactive run (measured 2026-09-08 against a recording server —
#: a static header sent beside it arrived intact). ``install-hooks.sh`` therefore registers a
#: stdio bridge, which the client SPAWNS: a child can be told what its parent cannot say.
#: The renderer below stays for the spawners that DO know their session id — the chat bridge,
#: the job worker, the VM agent — each of which passes it explicitly and talks to the server
#: directly, at an address of its own, so what it renders is the HTTP form whatever the host
#: itself registered.


def render_user_mcp_config(
    url: str,
    token: str,
    session_id: str = "",
    *,
    run_kind: RunKind,
) -> dict:
    """Render the ``--mcp-config`` document for a single ai-council server.

    ``run_kind`` has no default on purpose: every spawner knows what it is starting, and a
    default would let the next one inherit somebody else's kind without saying so.

    Always the HTTP form — the shape ``scripts/install-hooks.sh`` writes under
    ``AI_COUNCIL_MCP_TRANSPORT=http`` — with only the ``Authorization`` header differing
    (a per-identity minted token instead of the shared admin key).

    There is no transport to choose. The document carries ``url`` and ``headers``, which
    only the HTTP form reads, and the server speaks streamable HTTP. This function once
    took a transport, and the chat bridge copied it from the host's registration; when
    that registration became the stdio session bridge (ADR-090), every chat was spawned
    with a stdio server that had no command — which the CLI never starts — and production
    AI Chat had no Council tools for a day and a half (2026-09-13).
    """
    headers = {"Authorization": f"Bearer {token}", RUN_KIND_HEADER: run_kind}
    # Omitted rather than sent empty: an empty value would look like an answer
    # ("this call belongs to session ''") where the truth is that this caller
    # has no session to name. The server treats a missing header as unattributed.
    if session_id:
        headers[SESSION_ID_HEADER] = session_id
        headers[SESSION_SOURCE_HEADER] = SESSION_SOURCE_SPAWNER
    return {
        "mcpServers": {
            SERVER_NAME: {
                "type": "http",
                "url": url,
                "headers": headers,
            },
        },
    }


__all__ = [
    "BRANCH_HEADER",
    "RECORDED_SESSION_SOURCES",
    "RUN_KINDS",
    "KNOWLEDGE_FILES_CALL_MAX_BYTES",
    "KNOWLEDGE_FILES_META",
    "KNOWLEDGE_FILES_TOOL",
    "KNOWLEDGE_FILE_MAX_BYTES",
    "MCP_MAX_REQUEST_BODY_BYTES",
    "PATH_FACTS_META",
    "RUN_KIND_HEADER",
    "SERVER_NAME",
    "SESSION_ID_HEADER",
    "SESSION_SOURCES",
    "SESSION_SOURCE_ABSENT",
    "SESSION_SOURCE_HEADER",
    "SESSION_SOURCE_SPAWNER",
    "SPAWNER_SESSION_ENV",
    "TREE_HEADER",
    "UNKNOWN_MARK",
    "RunKind",
    "SessionSource",
    "recorded_mark",
    "render_user_mcp_config",
]
