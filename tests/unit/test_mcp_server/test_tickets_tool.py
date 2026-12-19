"""Tests for the ticket MCP tools (ADR-056, phase 3-MCP).

Mock the gateway_client boundary — each tool is exercised against a stubbed
AsyncHTTPClient so the XML-ish LLM formatting and the two-layer (raw ticket +
distilled knowledge) union logic are verified without a live gateway.
"""

from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from ai_council_shared.ticket_providers import TICKET_PROVIDER_KEYS
from mcp_server.writer_line import NO_LINE

#: Every tracker's `source=` tag, as the listing asks for them — read off the one provider
#: list, so a tracker added there is asked for here without this test restating it.
_EVERY_SOURCE_TAG = [f"source={key}" for key in sorted(TICKET_PROVIDER_KEYS)]

def _patch(client: MagicMock):
    """Patch resolve_project + get_client on the tickets tool module."""
    client.get_session_branch = AsyncMock(return_value={"branch": ""})
    return (
        patch("mcp_server.tools.tickets.resolve_project", new=AsyncMock(return_value="pid")),
        patch("mcp_server.tools.tickets.get_client", return_value=client),
    )


@pytest.mark.asyncio
async def test_list_tickets_formats_summary() -> None:
    from mcp_server.tools.tickets import list_tickets

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={
        "tickets": [
            {"external_id": "42", "tracker": "Feature", "subject": "Add rate limiting",
             "status": "In Progress", "distill_state": "distilled", "source_id": "redmine",
             "url": "https://r/issues/42"},
            {"external_id": "7", "tracker": "Bug", "subject": "Login crash",
             "status": "New", "distill_state": "pending", "source_id": "redmine",
             "url": "https://r/issues/7"},
        ],
    })
    p1, p2 = _patch(client)
    with p1, p2:
        result = await list_tickets(project="ai-council", limit=50)

    client.list_tickets.assert_awaited_once_with("pid", source_id="", limit=50)
    assert 'id="42"' in result
    assert "Add rate limiting" in result
    assert 'status="In Progress"' in result
    assert 'tracker="Feature"' in result
    assert 'distill="distilled"' in result
    assert "https://r/issues/42" in result
    assert 'id="7"' in result


@pytest.mark.asyncio
async def test_list_tickets_source_filter_and_cap() -> None:
    from mcp_server.tools.tickets import list_tickets

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={"tickets": []})
    p1, p2 = _patch(client)
    with p1, p2:
        result = await list_tickets(project="ai-council", source_id="redmine", limit=9000)

    # limit is capped to the endpoint max (1000); source_id forwarded.
    client.list_tickets.assert_awaited_once_with("pid", source_id="redmine", limit=1000)
    assert 'count="0"' in result
    assert 'source_id="redmine"' in result


@pytest.mark.asyncio
async def test_get_ticket_full_body() -> None:
    from mcp_server.tools.tickets import get_ticket

    client = MagicMock()
    client.get_ticket = AsyncMock(return_value={
        "external_id": "42", "tracker": "Feature", "subject": "Add rate limiting",
        "description": "We must throttle the gateway.", "status": "In Progress",
        "priority": "High", "assignee": "alice", "author": "bob",
        "url": "https://r/issues/42", "content_hash": "abc",
        "distill_state": "distilled",
    })
    p1, p2 = _patch(client)
    with p1, p2:
        result = await get_ticket(external_id="42", project="ai-council")

    client.get_ticket.assert_awaited_once_with("pid", "42", line=NO_LINE)
    assert "We must throttle the gateway." in result
    assert 'status="In Progress"' in result
    assert "<assignee>alice</assignee>" in result
    assert "<author>bob</author>" in result
    # No journals on the projection -> honest note, not silence.
    assert "no change history" in result


@pytest.mark.asyncio
async def test_get_ticket_renders_journals_and_attachments() -> None:
    from mcp_server.tools.tickets import get_ticket

    client = MagicMock()
    client.get_ticket = AsyncMock(return_value={
        "external_id": "42", "tracker": "Bug", "subject": "Boom",
        "description": "It broke.", "status": "In Progress",
        "url": "https://r/issues/42", "distill_state": "pending",
        "category": "Payments", "done_ratio": "40",
        "estimated_hours": "8.5", "spent_hours": "0.0",
        "start_date": "2026-07-07", "due_date": "2026-07-14",
        "journals": [
            {
                "author": "alice", "notes": "reproduced on staging",
                "changes": ["status_id: 1 -> 2"],
                "created_on": "2026-07-08T09:30:00+00:00",
            },
        ],
        "attachments": [
            {
                "filename": "trace.log", "filesize": 20480,
                "content_url": "https://r/attachments/11/trace.log",
                "description": "", "author": "alice", "created_on": "",
            },
        ],
    })
    p1, p2 = _patch(client)
    with p1, p2:
        result = await get_ticket(external_id="42", project="ai-council")

    # Metadata surfaced; "0.0" spent_hours is treated as unset (omitted).
    assert "<category>Payments</category>" in result
    assert "<done_ratio>40</done_ratio>" in result
    assert "<estimated_hours>8.5</estimated_hours>" in result
    assert "<spent_hours>" not in result
    assert "<start_date>2026-07-07</start_date>" in result
    # Journals rendered with notes + field changes.
    assert 'author="alice"' in result
    assert "reproduced on staging" in result
    assert "status_id: 1 -&gt; 2" in result
    # Attachments rendered with filename + download url.
    assert 'filename="trace.log"' in result
    assert "https://r/attachments/11/trace.log" in result
    # A ticket WITH journals must not emit the "no change history" note.
    assert "no change history" not in result


@pytest.mark.asyncio
async def test_get_ticket_not_found() -> None:
    from mcp_server.tools.tickets import get_ticket

    client = MagicMock()
    client.get_ticket = AsyncMock(return_value={"status": "not_found"})
    p1, p2 = _patch(client)
    with p1, p2:
        result = await get_ticket(external_id="999", project="ai-council")

    assert "<ticket_error" in result
    assert "not found" in result


@pytest.mark.asyncio
async def test_find_tickets_for_unions_and_merges_layers() -> None:
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={
        "tickets": [
            {"external_id": "42", "subject": "Add rate limiting to gateway",
             "status": "Closed", "tracker": "Feature", "distill_state": "distilled",
             "url": "https://r/issues/42", "source_id": "redmine"},
            {"external_id": "7", "subject": "Fix login crash",
             "status": "New", "tracker": "Bug", "distill_state": "pending",
             "url": "https://r/issues/7", "source_id": "redmine"},
        ],
    })
    client.list_knowledge = AsyncMock(return_value={
        "entries": [
            {"fqn": "pid::knowledge/note/aaa", "title": "Ticket #42: Add rate limiting to gateway",
             "type": "note", "tags": ["source=redmine", "ticket_id=42"]},
            {"fqn": "pid::knowledge/note/old", "title": "Ticket #42: Add rate limiting",
             "type": "note", "tags": ["source=redmine", "ticket_id=42"],
             "history": {"tickets": [{"number": "42", "secondary": True}]}},
        ],
    })
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(query="rate limiting", project="ai-council")

    client.list_tickets.assert_awaited_once_with("pid", source_id="", limit=200)
    # AF-160 widened this ONE read to carry both tag vocabularies — the distillation's
    # `source=` and a `ticket_ref=` per scanned ticket — because the filter is ANY-of. Still
    # one call: the join for work that merely NAMED a ticket costs no extra round trip.
    client.list_knowledge.assert_awaited_once_with(
        "pid", tags=[*_EVERY_SOURCE_TAG, "ticket_ref=42", "ticket_ref=7"],
        limit=200,
    )
    # Ticket 42 matches both the raw subject and the distilled note -> merged.
    assert 'rank="1"' in result
    assert 'ticket_id="42"' in result
    assert 'match="ticket+knowledge"' in result
    assert "pid::knowledge/note/aaa" in result
    assert "pid::knowledge/note/old" not in result
    # Non-matching ticket 7 is excluded.
    assert 'ticket_id="7"' not in result
    # Distilled notes exist -> no "distillation has not run" warning.
    assert "has not run" not in result


@pytest.mark.asyncio
async def test_a_note_distilled_from_github_is_found_without_naming_the_tracker() -> None:
    """ADR-173. With no source filter the read used to ask for `source=redmine` alone, so
    every note a GitHub source distilled was invisible to the question it answers."""
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={"tickets": [
        {"external_id": "4711", "subject": "SAML encrypted assertions", "status": "Open",
         "tracker": "Issue", "distill_state": "distilled", "url": "", "source_id": "github"},
    ]})
    client.list_knowledge = AsyncMock(return_value={"entries": [
        {"fqn": "pid::knowledge/note/saml", "title": "Ticket #4711: SAML encrypted assertions",
         "type": "note", "tags": ["source=github", "ticket_id=4711"]},
    ]})
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(query="SAML", project="ai-council")

    assert "source=github" in client.list_knowledge.await_args.kwargs["tags"]
    assert "pid::knowledge/note/saml" in result


@pytest.mark.asyncio
async def test_a_named_tracker_narrows_the_read_to_its_own_notes() -> None:
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={"tickets": []})
    client.list_knowledge = AsyncMock(return_value={"entries": []})
    p1, p2 = _patch(client)
    with p1, p2:
        await find_tickets_for(query="SAML", project="ai-council", source_id="github")

    assert client.list_knowledge.await_args.kwargs["tags"] == ["source=github"]


@pytest.mark.asyncio
async def test_find_tickets_for_warns_when_not_distilled() -> None:
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={
        "tickets": [
            {"external_id": "42", "subject": "Add rate limiting to gateway",
             "status": "Closed", "tracker": "Feature", "distill_state": "pending",
             "url": "https://r/issues/42", "source_id": "redmine"},
        ],
    })
    client.list_knowledge = AsyncMock(return_value={"entries": []})
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(query="rate limiting", project="ai-council")

    # Raw ticket still surfaces, but with the honesty caveat.
    assert 'ticket_id="42"' in result
    assert 'match="ticket"' in result
    assert "has not run" in result


@pytest.mark.asyncio
async def test_a_project_with_no_tickets_never_blames_distillation() -> None:
    """Defect a8601490: with no tickets at all the answer named distillation as the cause.

    Nothing exists for the distiller to work on, so that sentence sent the reader to a
    worker with nothing to do and away from the ticket source that is actually absent —
    the one place where the answer could have been fixed.
    """
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={"tickets": []})
    client.list_knowledge = AsyncMock(return_value={"entries": []})
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(query="rate limiting", project="ai-council")

    assert 'scanned_tickets="0"' in result
    # The cause is the missing source, not a distillation that has never had an input.
    assert "no ticket source is bound" in result
    assert "Distillation is not the reason" in result
    assert "has not run" not in result
    # The emptiness is stated once: no second "nothing matched" line about tickets.
    assert "No tickets or notes matched the query" not in result


@pytest.mark.asyncio
async def test_zero_tickets_from_a_named_tracker_names_the_filter() -> None:
    """The same emptiness, reached through ``source_id`` — the note names what was limited."""
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={"tickets": []})
    client.list_knowledge = AsyncMock(return_value={"entries": []})
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(
            query="SAML", project="ai-council", source_id="github",
        )

    assert 'source_id="github"' in result
    assert "has not run" not in result


@pytest.mark.asyncio
async def test_find_tickets_for_rejects_empty_query() -> None:
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(query="   ", project="ai-council")

    assert "<ticket_search_error>" in result
    client.list_tickets.assert_not_called()


def _advice_payload(**overrides: object) -> dict:
    """A full advice report, so a test overrides one section rather than rebuilding all."""
    payload = {
        "ticket": {
            "external_id": "42", "subject": "Add rate limiting", "status": "In Progress",
            "url": "https://r/issues/42", "tracker": "Feature",
            "distill_state": "distilled",
        },
        "code": [
            {
                "external_id": "42", "fqn": "pid::python_module/api_gateway.limits",
                "name": "limits", "kind": "PythonModule",
                "file_path": "services/api-gateway/src/api_gateway/limits.py",
                "source": "distilled", "via": "pid::knowledge/note/aaa",
            },
        ],
        "files_enriched": 1,
        "files_total": 1,
        "emptiness": {"reason": "linked", "what_to_do": "", "patterns": [],
                      "pattern_matches": {}},
        "conventions": [
            {"fqn": "pid::convention/c1", "name": "thin-gateway", "severity": "must",
             "description": "The gateway is a thin proxy."},
            {"fqn": "pid::convention/c2", "name": "log-english", "severity": "note",
             "description": "Log messages in English."},
        ],
        "risks": [
            {"severity": "high", "type": "god_component", "file_path": "limits.py",
             "description": "Too many responsibilities."},
        ],
        "knowledge": [{"fqn": "pid::knowledge/decision/k1", "title": "Rate limiting"}],
        "co_change": [],
        "related_tickets": [
            {"external_id": "17", "subject": "Earlier throttling work",
             "status": "Closed", "url": "", "shared": 2},
        ],
        "plan_check": {"provided": True, "mentioned": [], "unmentioned": ["limits"]},
        "advice": [
            {"severity": "must", "title": "Obey 1 must-rule(s) bound to the code this "
                                          "ticket touched", "detail": "thin-gateway"},
        ],
    }
    payload.update(overrides)
    return payload


@pytest.mark.asyncio
async def test_recommend_for_ticket_advises_from_the_graph_without_an_llm() -> None:
    """The tool keeps its promise now: the advice is computed, not deferred."""
    from mcp_server.tools.tickets import recommend_for_ticket

    client = MagicMock()
    client.get_ticket_advice = AsyncMock(return_value=_advice_payload())
    p1, p2 = _patch(client)
    with p1, p2:
        result = await recommend_for_ticket(
            external_id="42", plan="hammer the endpoint with 1000 rps",
            project="ai-council",
        )

    client.get_ticket_advice.assert_awaited_once_with(
        "pid", "42", plan="hammer the endpoint with 1000 rps",
    )
    # The words that made this tool a broken promise are gone, and nothing points at an
    # unwired LLM seam any more.
    assert "deferred" not in result
    assert "agent-job-worker" not in result
    # Every section of the recommendation reaches the reader.
    assert "Obey 1 must-rule" in result
    assert 'severity="must"' in result
    assert "thin-gateway" in result
    assert "god_component" in result
    assert 'ticket id="17"' in result
    # The code area is a RESOLVED entity, not the pattern string that produced it.
    assert "api_gateway.limits" in result
    assert 'kind="PythonModule"' in result


@pytest.mark.asyncio
async def test_an_empty_answer_says_which_cause_and_what_to_do() -> None:
    """The defect this replaces: four causes, one indistinguishable empty list.

    The control case is the test above — with links, no `<none>` block is emitted at all.
    """
    from mcp_server.tools.tickets import recommend_for_ticket

    client = MagicMock()
    client.get_ticket_advice = AsyncMock(return_value=_advice_payload(
        code=[],
        conventions=[],
        risks=[],
        related_tickets=[],
        knowledge=[],
        emptiness={
            "reason": "no_match",
            "what_to_do": "Nothing the note named exists in this project's graph.",
            "patterns": ["examplepay"],
            "pattern_matches": {"examplepay": 0},
        },
        advice=[{"severity": "must", "title": "This ticket has no resolved link to code",
                 "detail": "Nothing the note named exists in this project's graph."}],
    ))
    p1, p2 = _patch(client)
    with p1, p2:
        result = await recommend_for_ticket(external_id="42", project="ai-council")

    assert 'reason="no_match"' in result
    assert "exists in this project's graph" in result
    assert 'matched_entities="0"' in result
    assert "examplepay" in result


@pytest.mark.asyncio
async def test_a_failed_read_is_announced_before_any_content() -> None:
    """An incomplete answer must never read as a ticket that touches nothing."""
    from mcp_server.tools.tickets import recommend_for_ticket

    client = MagicMock()
    client.get_ticket_advice = AsyncMock(return_value=_advice_payload(
        code=[],
        degraded=[{"kind": "ticket_links", "target": "42", "detail": "connection refused"}],
    ))
    p1, p2 = _patch(client)
    with p1, p2:
        result = await recommend_for_ticket(external_id="42", project="ai-council")

    assert "<degraded" in result
    assert result.index("<degraded") < result.index("<code_areas")


@pytest.mark.asyncio
async def test_a_trimmed_section_says_how_much_it_dropped() -> None:
    """A page that ends silently reads as a complete one."""
    from mcp_server.tools.tickets import recommend_for_ticket

    client = MagicMock()
    client.get_ticket_advice = AsyncMock(return_value=_advice_payload(
        code=[
            {
                "external_id": "42",
                "fqn": f"pid::python_function/very.long.module.path.number{i}." + "x" * 400,
                "name": f"fn{i}", "kind": "Function",
                "file_path": f"services/whatever/module_{i}.py",
                "source": "distilled", "via": "pid::knowledge/note/aaa",
            }
            for i in range(200)
        ],
    ))
    p1, p2 = _patch(client)
    with p1, p2:
        result = await recommend_for_ticket(external_id="42", project="ai-council")

    assert 'count="200"' in result
    assert "omitted=" in result
    assert 'omitted_reason="response size budget"' in result


@pytest.mark.asyncio
async def test_a_long_convention_is_dropped_whole_never_truncated() -> None:
    """One live rule in this project is ~4 000 characters on its own.

    The project's own must-rule forbids truncating convention text, so an oversized
    section sheds whole rules and says how many — and the most binding one survives,
    because the cut takes them in severity order.
    """
    from mcp_server.tools.tickets import recommend_for_ticket

    long_body = "x" * 9000
    client = MagicMock()
    client.get_ticket_advice = AsyncMock(return_value=_advice_payload(
        conventions=[
            {"fqn": f"pid::convention/c{i}", "name": f"rule-{i}",
             "severity": "note" if i else "must", "description": long_body}
            for i in range(6)
        ],
    ))
    p1, p2 = _patch(client)
    with p1, p2:
        result = await recommend_for_ticket(external_id="42", project="ai-council")

    assert 'count="6"' in result
    assert "omitted=" in result
    # Whole rules dropped, never a clipped one: every rendered body is intact.
    assert result.count(long_body) == result.count("<convention ")
    # The must-rule is the one that survived.
    assert 'name="rule-0"' in result


@pytest.mark.asyncio
async def test_recommend_for_ticket_not_found() -> None:
    from mcp_server.tools.tickets import recommend_for_ticket

    client = MagicMock()
    client.get_ticket_advice = AsyncMock(return_value={"status": "not_found"})
    p1, p2 = _patch(client)
    with p1, p2:
        result = await recommend_for_ticket(external_id="999", project="ai-council")

    assert "<ticket_error" in result


@pytest.mark.asyncio
async def test_find_tickets_for_ranks_evidence_above_word_matches() -> None:
    """A proven `:MENTIONS` link beats a subject that merely contains the word (AF-69)."""
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={
        "tickets": [
            {"external_id": "99", "subject": "Mentions limits in passing",
             "status": "New", "tracker": "Bug", "distill_state": "pending",
             "url": "", "source_id": "redmine"},
        ],
    })
    client.list_knowledge = AsyncMock(return_value={"entries": []})
    client.search_entities = AsyncMock(return_value={
        "entities": [{"fqn": "pid::python_module/api_gateway.limits"}],
    })
    client.get_ticket_links = AsyncMock(return_value={
        "tickets": [
            {"external_id": "42", "subject": "Add rate limiting", "status": "Closed",
             "url": "https://r/issues/42", "fqn": "pid::python_module/api_gateway.limits",
             "source": "distilled", "via": "pid::knowledge/note/aaa"},
        ],
    })
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(query="limits", project="ai-council")

    client.get_ticket_links.assert_awaited_once_with(
        "pid", entity_fqns=["pid::python_module/api_gateway.limits"],
    )
    assert 'match="code"' in result
    assert "<code_area>" in result
    # Evidence first: the word match exists but ranks below it.
    assert result.index('ticket_id="42"') < result.index('ticket_id="99"')


@pytest.mark.asyncio
async def test_find_tickets_for_survives_an_evidence_lookup_failure() -> None:
    """The evidence layer adds precision; losing it must not lose the answer.

    Control case: the test above proves the layer really does something when it works,
    so a green here is graceful degradation rather than a layer that never ran.
    """
    from mcp_server.tools.tickets import find_tickets_for

    client = MagicMock()
    client.list_tickets = AsyncMock(return_value={
        "tickets": [
            {"external_id": "99", "subject": "limits somewhere", "status": "New",
             "tracker": "Bug", "distill_state": "pending", "url": "",
             "source_id": "redmine"},
        ],
    })
    client.list_knowledge = AsyncMock(return_value={"entries": []})
    client.search_entities = AsyncMock(side_effect=RuntimeError("graph is down"))
    p1, p2 = _patch(client)
    with p1, p2:
        result = await find_tickets_for(query="limits", project="ai-council")

    assert 'ticket_id="99"' in result
    assert 'match="ticket"' in result
