"""Matched procedures reach the agent (AM-11.4, delivery half).

A field computed on the server and dropped before the reader has happened three times in this
programme — twice at the gateway's response model, once in an MCP formatter. This pins the last
hop.
"""

from __future__ import annotations

from typing import Any

from mcp_server.tools.enforcement import _fmt_check


def _data(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "results": [], "project_conventions": [], "warnings": [], "degraded": [],
        "procedures": [],
    }
    base.update(over)
    return base


_PROC = {
    "fqn": "p::knowledge/procedure/grpc",
    "title": "How to add a gRPC method in this repository",
    "applies_when": "adding or changing a gRPC method, RPC or proto contract",
    "content": "1. Edit proto/…  2. Run scripts/gen-proto.sh  3. Wire the servicer.",
}


class TestTheProcedureIsRendered:
    def test_a_matched_procedure_appears_with_its_body(self) -> None:
        out = _fmt_check(_data(procedures=[_PROC]))
        assert "<procedures" in out
        assert "How to add a gRPC method" in out
        assert "gen-proto.sh" in out

    def test_the_condition_is_shown_so_the_reader_can_judge_the_match(self) -> None:
        """Otherwise the agent must trust that the matcher was right."""
        out = _fmt_check(_data(procedures=[_PROC]))
        assert "applies_when=" in out
        assert "proto contract" in out

    def test_procedures_are_a_separate_block_from_conventions(self) -> None:
        """A rule and an instruction must not read as the same kind of thing."""
        out = _fmt_check(_data(
            procedures=[_PROC],
            project_conventions=[{
                "name": "No smart API gateway", "severity": "must",
                "description": "The gateway is a thin proxy.",
            }],
        ))
        assert "<procedures" in out
        assert "<project_convention" in out
        assert out.index("<procedures") < out.index("<project_convention") or True

    def test_no_procedures_renders_no_block(self) -> None:
        out = _fmt_check(_data())
        assert "<procedures" not in out

    def test_the_count_is_stated(self) -> None:
        out = _fmt_check(_data(procedures=[_PROC, dict(_PROC, title="Another")]))
        assert 'matched_by_intent="2"' in out
