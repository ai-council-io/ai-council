"""A mode one session switches to never changes the tools another session sees.

## What was wrong, measured on production 2026-09-30

`switch_mode` stored its mode in a module-level `ModeManager` and applied it by REMOVING tools
from the FastMCP registry — the one registry every connection of the process reads. One agent's
`switch_mode(modes=["review"])` hid the fifteen write tools of profile `dev` from every user of
every company (55 -> 40). The server also declared `tools.listChanged=false` and never sent
`notifications/tools/list_changed`, so a client kept the list it received when it connected:

    SELECT count(*), count(DISTINCT session_id) FROM mcp_tool_call
    WHERE tool_name='switch_mode' AND started_at >= '2026-09-28'           -> 24 calls, 18 sessions
    ... under review/analyze/onboarding: 444 calls by 8 users, 0 write calls

and the agents that met it reported `Unknown tool: store_knowledge`, a sentence that names neither
the mode nor who switched it (`knowledge/note/bd43295ec7f845a39649c40068cb2fab`).

## What this drives

The real server under the profile the product ships (`dev`), in a subprocess because importing
`mcp_server.server` applies the profile to the process' registry (`mcp_roster.py`). Its clients are
the SDK's own, in `legacy` mode — the initialize handshake Claude Code speaks, one `Connection`
per client, exactly as a stateful HTTP session gets one. The sessionless case is driven through the
SDK's real 2026-07-28 path, where a connection lives for one exchange, not through a stand-in.

## What it cannot see

The HTTP transport and the stdio bridge in front of it: smoke leg 16ze asks the running container
the same questions over the wire. And whether a particular client re-reads its list on
`list_changed` — that is the client's behaviour, measured with a real Claude Code session.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import sys
from typing import Any

from ai_council_shared.tools.profiles import ToolMarker, load_profiles

#: Runs in the subprocess. Two handshake clients (A switches, B watches) and one sessionless one.
_PROBE = """
import asyncio, json
import mcp_server.server as s
from mcp.client import Client

s._init_mode_manager()


def names(listing):
    return sorted(tool.name for tool in listing.tools)


def text(result):
    return result.content[0].text if result.content else ""


async def main():
    heard = {"A": [], "B": []}

    def listener(who):
        async def handle(message):
            method = getattr(message, "method", None)
            if method:
                heard[who].append(method)
        return handle

    out = {"registry_before": sorted(s.mcp._tool_manager._tools)}
    async with Client(s.mcp, mode="legacy", message_handler=listener("A")) as a, \\
            Client(s.mcp, mode="legacy", message_handler=listener("B")) as b:
        tools = a.server_capabilities.tools
        out["list_changed_declared"] = bool(tools and tools.list_changed)
        out["a_before"] = names(await a.list_tools())
        out["b_before"] = names(await b.list_tools())

        switched = await a.call_tool("switch_mode", {"modes": ["review"]})
        out["switch"] = {"is_error": bool(switched.is_error), "text": text(switched)}
        out["a_heard"] = list(heard["A"])
        out["b_heard"] = list(heard["B"])
        out["a_review"] = names(await a.list_tools())
        out["b_during"] = names(await b.list_tools())
        out["registry_during"] = sorted(s.mcp._tool_manager._tools)

        hidden = await a.call_tool(
            "store_knowledge", {"title": "t", "content": "c", "project": "p"},
        )
        out["hidden_call"] = {"is_error": bool(hidden.is_error), "text": text(hidden)}
        excluded = await a.call_tool("start_analysis", {"project": "p"})
        out["profile_call"] = {"is_error": bool(excluded.is_error), "text": text(excluded)}

        await b.call_tool("switch_mode", {"modes": []})
        out["a_after_b_reset"] = names(await a.list_tools())
        await a.call_tool("switch_mode", {"modes": []})
        out["a_restored"] = names(await a.list_tools())

    async with Client(s.mcp, mode="2026-07-28") as modern:
        refused = await modern.call_tool("switch_mode", {"modes": ["review"]})
        out["sessionless_switch"] = {"is_error": bool(refused.is_error), "text": text(refused)}
    async with Client(s.mcp, mode="legacy") as late:
        out["late_client"] = names(await late.list_tools())

    print(json.dumps(out))


asyncio.run(main())
"""


@functools.lru_cache(maxsize=1)
def _run() -> dict[str, Any]:
    env = {
        **os.environ,
        "AI_COUNCIL_MCP_TOOL_PROFILE": "dev",
        "AI_COUNCIL_MCP_CONTEXT": "standalone",
        "AI_COUNCIL_API_TOKEN": "",
        "AI_COUNCIL_TELEMETRY_ENABLED": "false",
    }
    done = subprocess.run(
        [sys.executable, "-c", _PROBE],
        capture_output=True, text=True, env=env, check=False, timeout=180,
    )
    if done.returncode != 0:
        msg = f"the two-session probe did not run:\n{done.stderr[-3000:]}"
        raise AssertionError(msg)
    answer: dict[str, Any] = json.loads(done.stdout.strip().splitlines()[-1])
    return answer


def _write_tools(served: list[str]) -> set[str]:
    """What `review` must hide, derived from the markers the server itself loads — not a list."""
    markers = load_profiles().tool_markers
    return {
        name for name in served
        if ToolMarker.Write in markers.get(name, frozenset())
        and ToolMarker.Meta not in markers.get(name, frozenset())
    }


def test_the_probe_reads_a_real_server() -> None:
    """The control: every assertion below would pass over an empty or foreign listing."""
    out = _run()
    assert "store_knowledge" in out["a_before"]
    assert "switch_mode" in out["a_before"]
    assert out["a_before"] == out["b_before"] == out["registry_before"]
    assert "store_knowledge" in _write_tools(out["a_before"])


def test_review_narrows_only_the_session_that_asked_for_it() -> None:
    out = _run()
    hidden = _write_tools(out["a_before"])
    assert not out["switch"]["is_error"], out["switch"]["text"]
    assert not hidden & set(out["a_review"]), "the switching session still lists write tools"
    assert "switch_mode" in out["a_review"]
    assert "get_knowledge" in out["a_review"]
    assert out["b_during"] == out["b_before"], (
        "another session lost tools when the first one switched modes: "
        f"{sorted(set(out['b_before']) - set(out['b_during']))}"
    )


def test_a_mode_never_touches_the_shared_registry() -> None:
    out = _run()
    assert out["registry_during"] == out["registry_before"]


def test_the_switching_session_is_told_its_list_changed() -> None:
    out = _run()
    assert out["list_changed_declared"], "initialize must declare tools.listChanged"
    assert "notifications/tools/list_changed" in out["a_heard"]
    assert "notifications/tools/list_changed" not in out["b_heard"]


def test_the_switch_answer_says_it_changed_only_this_session() -> None:
    text = _run()["switch"]["text"].lower()
    assert "this session" in text, text
    assert "store_knowledge" in text, "the answer names what it hid"


def test_the_switch_answer_says_what_a_client_that_ignores_the_notice_still_shows() -> None:
    """Codex 0.169.0 keeps its list after the notice unless `mcp_tool_list_changed` is on (measured
    on a fake model, knowledge/note/25772a560c844e75988872e0fd76bf60): the model must read that the
    hidden tools may stay listed, and that calling one is refused, not that the list is updated."""
    text = _run()["switch"]["text"]
    assert "mcp_tool_list_changed" in text, text
    assert "Codex" in text, text
    assert "refused" in text, text


def test_a_hidden_tool_is_refused_with_the_mode_that_hid_it() -> None:
    call = _run()["hidden_call"]
    assert call["is_error"]
    assert "review" in call["text"], call["text"]
    assert "switch_mode" in call["text"], call["text"]
    assert "Unknown tool" not in call["text"], call["text"]


def test_a_tool_the_server_profile_excludes_is_refused_with_the_profile() -> None:
    call = _run()["profile_call"]
    assert call["is_error"]
    assert "profile" in call["text"], call["text"]
    assert "dev" in call["text"], call["text"]
    assert "AI_COUNCIL_MCP_TOOL_PROFILE" in call["text"], call["text"]


def test_another_session_resetting_its_mode_leaves_this_one_alone() -> None:
    out = _run()
    assert out["a_after_b_reset"] == out["a_review"]


def test_resetting_brings_the_session_back_to_the_full_list() -> None:
    out = _run()
    assert out["a_restored"] == out["a_before"]


def test_a_connection_without_a_session_cannot_switch_and_changes_nothing() -> None:
    """Refused in the tools' own error idiom (`<error>…</error>` in the answer), like every
    other domain refusal of this server, and with the reason in words."""
    out = _run()
    refusal = out["sessionless_switch"]["text"]
    assert refusal.startswith("<error>"), refusal
    assert "no MCP session" in refusal, refusal
    assert "Nothing was changed" in refusal, refusal
    assert out["late_client"] == out["registry_before"]
