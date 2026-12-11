"""Tests for the workspace task MCP tools (T-WD-009, ADR-034).

The three tools live behind the same MCP transport as every other
tool; tests exercise each one with the gateway client mocked so we
can pin XML output + dedup behaviour without standing up the
gateway / task-workspace-service.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

# ---------------------------------------------------------------------------
# resolve_task helper — env fallback semantics
# ---------------------------------------------------------------------------


class TestResolveTask:
    def test_explicit_arg_returned_verbatim(self) -> None:
        from mcp_server.client import resolve_task
        assert resolve_task("explicit-uuid") == "explicit-uuid"

    def test_falls_back_to_env_default(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("mcp_server.client.DEFAULT_TASK", "env-uuid")
        from mcp_server.client import resolve_task
        assert resolve_task(None) == "env-uuid"
        assert resolve_task("") == "env-uuid"

    def test_raises_when_no_arg_and_no_env(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("mcp_server.client.DEFAULT_TASK", "")
        from mcp_server.client import resolve_task
        with pytest.raises(ValueError, match="task_id is required"):
            resolve_task(None)


# ---------------------------------------------------------------------------
# get_task_diff
# ---------------------------------------------------------------------------


def _diff_response() -> dict:
    return {
        "raw_diff": "diff --git a/x b/x\n@@ -1 +1 @@\n+new\n",
        "files": [
            {
                "path": "src/foo.py",
                "old_path": "",
                "change_type": "MODIFIED",
                "lines_added": 3,
                "lines_removed": 1,
                "is_untracked": False,
            },
            {
                "path": "src/new_file.py",
                "old_path": "",
                "change_type": "ADDED",
                "lines_added": 10,
                "lines_removed": 0,
                "is_untracked": True,
            },
        ],
        "files_changed": 2,
        "lines_added": 13,
        "lines_removed": 1,
        "head_sha": "abc1234",
        "working_tree_hash": "wt5678",
        "base_commit": "deadbeef",
        "etag": "task_workspace:t-1:abc1234:wt5678",
        "not_modified": False,
    }


class TestGetTaskDiff:
    @pytest.mark.asyncio()
    async def test_happy_path_renders_summary_and_raw_diff(self) -> None:
        from mcp_server.tools.task_workspace import get_task_diff

        mock_client = MagicMock()
        mock_client.get_task_diff = AsyncMock(return_value=_diff_response())

        with (
            patch(
                "mcp_server.tools.task_workspace.resolve_project",
                new=AsyncMock(return_value="proj-id"),
            ),
            patch(
                "mcp_server.tools.task_workspace.get_client",
                return_value=mock_client,
            ),
        ):
            xml = await get_task_diff(task_id="t-1")

        # Identity surfaces at the root.
        assert 'head_sha="abc1234"' in xml
        assert 'working_tree_hash="wt5678"' in xml
        assert 'files_changed="2"' in xml
        # Per-file summary surfaces.
        assert 'path="src/foo.py"' in xml
        assert 'path="src/new_file.py"' in xml
        assert 'is_untracked="true"' in xml
        # Raw diff surfaces (HTML-escaped).
        assert "+new" in xml

    @pytest.mark.asyncio()
    async def test_not_modified_omits_raw_diff(self) -> None:
        from mcp_server.tools.task_workspace import get_task_diff

        body = _diff_response()
        body["not_modified"] = True
        body["raw_diff"] = ""
        body["files"] = []
        mock_client = MagicMock()
        mock_client.get_task_diff = AsyncMock(return_value=body)

        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            xml = await get_task_diff(task_id="t-1")

        assert 'not_modified="true"' in xml
        assert "<raw_diff>" not in xml

    @pytest.mark.asyncio()
    async def test_resolves_task_from_env_when_omitted(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from mcp_server.tools.task_workspace import get_task_diff

        monkeypatch.setattr("mcp_server.client.DEFAULT_TASK", "env-task-uuid")
        mock_client = MagicMock()
        mock_client.get_task_diff = AsyncMock(return_value=_diff_response())

        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            await get_task_diff()  # no explicit task_id

        # Backend was called with the env-resolved task id.
        mock_client.get_task_diff.assert_awaited_once()
        called_task_id = mock_client.get_task_diff.await_args.args[0]
        assert called_task_id == "env-task-uuid"

    @pytest.mark.asyncio()
    async def test_threads_include_untracked_and_base_commit(self) -> None:
        from mcp_server.tools.task_workspace import get_task_diff

        mock_client = MagicMock()
        mock_client.get_task_diff = AsyncMock(return_value=_diff_response())

        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            await get_task_diff(
                task_id="t-1",
                include_untracked=False,
                base_commit="anchor",
            )

        kwargs = mock_client.get_task_diff.await_args.kwargs
        assert kwargs["include_untracked"] is False
        assert kwargs["base_commit"] == "anchor"


# ---------------------------------------------------------------------------
# brief_me_on_diff — chained briefing + dedup
# ---------------------------------------------------------------------------


def _enrichment_response() -> dict:
    return {
        "file_to_fqn": [
            {
                "path": "src/foo.py",
                "fqns": ["proj::module/foo", "proj::module/foo.Bar"],
                "provisional": False,
            },
            {
                "path": "src/bar.py",
                # Same FQN appears in two files — chain must dedup.
                "fqns": ["proj::module/foo.Bar"],
                "provisional": False,
            },
        ],
        "applicable_conventions": [],
        "head_sha": "abc1234",
        "working_tree_hash": "wt5678",
        "etag": "task_workspace:t-1:abc1234:wt5678:enrichment",
        "not_modified": False,
    }


class TestBriefMeOnDiff:
    @pytest.mark.asyncio()
    async def test_chains_brief_per_unique_fqn_dedup(self) -> None:
        from mcp_server.tools.task_workspace import brief_me_on_diff

        mock_client = MagicMock()
        mock_client.get_task_diff_enrichment = AsyncMock(
            return_value=_enrichment_response(),
        )
        # Track which FQNs we've been asked to brief.
        seen_fqns: list[str] = []

        async def fake_brief(_pid: str, fqn: str, **_kwargs: object) -> dict:
            seen_fqns.append(fqn)
            return {
                "target_fqn": fqn,
                "target_type": "Module",
                "summary": f"summary for {fqn}",
                "conventions": [],
                "knowledge": [],
                "dependencies": [],
            }

        mock_client.brief_me_on = AsyncMock(side_effect=fake_brief)

        with (
            patch(
                "mcp_server.tools.task_workspace.resolve_project",
                new=AsyncMock(return_value="proj-id"),
            ),
            patch(
                "mcp_server.tools.task_workspace.get_client",
                return_value=mock_client,
            ),
        ):
            xml = await brief_me_on_diff(task_id="t-1", project="proj")

        # Two unique FQNs → two briefs (foo.Bar appears in both files).
        assert seen_fqns == ["proj::module/foo", "proj::module/foo.Bar"]
        assert 'fqn_count="2"' in xml
        assert "summary for proj::module/foo" in xml
        assert "summary for proj::module/foo.Bar" in xml

    @pytest.mark.asyncio()
    async def test_brief_failures_are_declared_not_skipped_silently(self) -> None:
        # Best-effort chain: one fqn raising must not sink the others — but it must not
        # vanish either. This test used to REQUIRE the silence ("foo.Bar" not in xml),
        # which is the AF-6 defect written down as a contract: an FQN missing from the
        # envelope reads as "this file has no rules and no knowledge", and the agent
        # about to edit it acts on that.
        from mcp_server.tools.task_workspace import brief_me_on_diff

        mock_client = MagicMock()
        mock_client.get_task_diff_enrichment = AsyncMock(
            return_value=_enrichment_response(),
        )

        async def fake_brief(_pid: str, fqn: str, **_kwargs: object) -> dict:
            if "foo.Bar" in fqn:
                raise RuntimeError("graph 503")
            return {
                "target_fqn": fqn,
                "target_type": "Module",
                "summary": f"ok {fqn}",
                "conventions": [],
                "knowledge": [],
                "dependencies": [],
            }

        mock_client.brief_me_on = AsyncMock(side_effect=fake_brief)

        with (
            patch(
                "mcp_server.tools.task_workspace.resolve_project",
                new=AsyncMock(return_value="proj-id"),
            ),
            patch(
                "mcp_server.tools.task_workspace.get_client",
                return_value=mock_client,
            ),
        ):
            xml = await brief_me_on_diff(task_id="t-1", project="proj")

        # The surviving brief surfaces as content...
        assert 'fqn_count="1"' in xml
        assert "ok proj::module/foo" in xml
        assert "<fqn target=\"proj::module/foo.Bar\"" not in xml, (
            "a failed brief was rendered as if it had answered"
        )
        # ...and the one that failed surfaces as a declared gap, with its reason.
        assert "<degraded" in xml
        assert "foo.Bar" in xml
        assert "graph 503" in xml

    @pytest.mark.asyncio()
    async def test_empty_enrichment_yields_zero_briefs(self) -> None:
        from mcp_server.tools.task_workspace import brief_me_on_diff

        empty = _enrichment_response()
        empty["file_to_fqn"] = []
        mock_client = MagicMock()
        mock_client.get_task_diff_enrichment = AsyncMock(return_value=empty)
        mock_client.brief_me_on = AsyncMock()

        with (
            patch(
                "mcp_server.tools.task_workspace.resolve_project",
                new=AsyncMock(return_value="proj-id"),
            ),
            patch(
                "mcp_server.tools.task_workspace.get_client",
                return_value=mock_client,
            ),
        ):
            xml = await brief_me_on_diff(task_id="t-1", project="proj")

        assert 'fqn_count="0"' in xml
        mock_client.brief_me_on.assert_not_awaited()


# ---------------------------------------------------------------------------
# check_diff_conventions
# ---------------------------------------------------------------------------


class TestCheckDiffConventions:
    @pytest.mark.asyncio()
    async def test_aggregates_conventions_and_lists_per_file(self) -> None:
        from mcp_server.tools.task_workspace import check_diff_conventions

        body = _enrichment_response()
        body["applicable_conventions"] = [
            {
                "convention_fqn": "p::convention/no-smart-api-gateway",
                "name": "no-smart-api-gateway",
                "severity": "must",
                "description": "thin proxy",
                "files": ["src/foo.py"],
                "any_provisional": False,
            },
            {
                "convention_fqn": "p::convention/python-naming",
                "name": "python-naming",
                "severity": "should",
                "description": "snake_case",
                "files": ["src/foo.py", "src/bar.py"],
                "any_provisional": True,
            },
        ]
        mock_client = MagicMock()
        mock_client.get_task_diff_enrichment = AsyncMock(return_value=body)

        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            xml = await check_diff_conventions(task_id="t-1")

        # Top-level convention list emits each rule once with severity +
        # provisional flag.
        assert 'name="no-smart-api-gateway"' in xml
        assert 'severity="must"' in xml
        assert 'provisional="false"' in xml
        assert 'name="python-naming"' in xml
        assert 'provisional="true"' in xml
        # Per-file blocks.
        assert 'path="src/foo.py"' in xml
        assert 'path="src/bar.py"' in xml
        # FQN bindings surface per-file.
        assert "<fqn>proj::module/foo</fqn>" in xml
        # Per-file applies link rules to paths.
        assert 'name="no-smart-api-gateway"' in xml

    @pytest.mark.asyncio()
    async def test_provisional_unknown_path_block(self) -> None:
        from mcp_server.tools.task_workspace import check_diff_conventions

        body = _enrichment_response()
        body["file_to_fqn"] = [
            {
                "path": "src/brand_new.py",
                "fqns": ["proj::module/src.brand_new"],
                "provisional": True,
            },
        ]
        body["applicable_conventions"] = []
        mock_client = MagicMock()
        mock_client.get_task_diff_enrichment = AsyncMock(return_value=body)

        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            xml = await check_diff_conventions(task_id="t-1")

        assert 'path="src/brand_new.py"' in xml
        assert 'provisional="true"' in xml


# ---------------------------------------------------------------------------
# Profile yml registration
# ---------------------------------------------------------------------------


class TestProfileRegistration:
    def test_three_tools_present_in_profile_yaml(self) -> None:
        # Sanity: the three tools appear in the packaged profile yml as
        # ReadOnly so dev/review profiles automatically include them. The yml
        # ships inside the ai_council_shared package (ADR-049); resolve it
        # through the same helper the loaders use.
        from ai_council_shared._resources import resource_path
        text = resource_path("mcp_tool_profiles.yml").read_text(encoding="utf-8")
        assert "get_task_diff:" in text
        assert "brief_me_on_diff:" in text
        assert "check_diff_conventions:" in text
        # Task-local analysis tools (T11.5.c.3.c).
        assert "run_task_analysis:" in text
        assert "get_task_analysis_report:" in text


# ---------------------------------------------------------------------------
# run_task_analysis / get_task_analysis_report (T11.5.c.3.c)
# ---------------------------------------------------------------------------


class TestRunTaskAnalysis:
    @pytest.mark.asyncio()
    async def test_returns_workflow_id(self) -> None:
        from mcp_server.tools.task_workspace import run_task_analysis

        mock_client = MagicMock()
        mock_client.run_task_analysis = AsyncMock(
            return_value={"workflow_id": "task-analysis-t-1"},
        )
        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            xml = await run_task_analysis(task_id="t-1")

        assert 'task_id="t-1"' in xml
        assert 'workflow_id="task-analysis-t-1"' in xml
        mock_client.run_task_analysis.assert_awaited_once_with("t-1")

    @pytest.mark.asyncio()
    async def test_resolves_task_from_env_when_omitted(
        self, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr("mcp_server.client.DEFAULT_TASK", "env-task")
        from mcp_server.tools.task_workspace import run_task_analysis

        mock_client = MagicMock()
        mock_client.run_task_analysis = AsyncMock(return_value={"workflow_id": "w"})
        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            await run_task_analysis()
        mock_client.run_task_analysis.assert_awaited_once_with("env-task")


def _report_response() -> dict:
    return {
        "task_id": "t-1",
        "project_id": "p-1",
        "head_sha": "abc1234",
        "base_commit": "deadbeef",
        "generated_at": "2026-05-29T00:00:00+00:00",
        "computed_at": "2026-05-29T00:01:00+00:00",
        "report": {"summary": {"smells": 4, "files": 12}},
        "delta": {
            "added": [
                {
                    "smell_type": "god_class", "severity": "high",
                    "entity_fqn": "p::class/New", "file_path": "src/new.py",
                },
            ],
            "resolved": [
                {
                    "smell_type": "long_method", "severity": "medium",
                    "entity_fqn": "p::fn/Old", "file_path": "src/old.py",
                },
            ],
            "unchanged_count": 3,
            "main_smell_count": 4,
            "task_smell_count": 4,
            "delta_available": True,
        },
    }


class TestGetTaskAnalysisReport:
    @pytest.mark.asyncio()
    async def test_renders_delta_and_summary(self) -> None:
        from mcp_server.tools.task_workspace import get_task_analysis_report

        mock_client = MagicMock()
        mock_client.get_task_analysis_report = AsyncMock(
            return_value=_report_response(),
        )
        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            xml = await get_task_analysis_report(task_id="t-1")

        assert 'head_sha="abc1234"' in xml
        assert 'available="true"' in xml
        assert 'introduced="1"' in xml
        assert 'resolved="1"' in xml
        assert 'type="god_class"' in xml
        assert 'type="long_method"' in xml
        # Absolute report summary surfaces.
        assert 'smells="4"' in xml

    @pytest.mark.asyncio()
    async def test_not_found_says_run_first(self) -> None:
        from mcp_server.tools.task_workspace import get_task_analysis_report

        mock_client = MagicMock()
        mock_client.get_task_analysis_report = AsyncMock(
            return_value={"status": "not_found"},
        )
        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            xml = await get_task_analysis_report(task_id="t-1")

        assert 'status="not_found"' in xml
        assert "run_task_analysis" in xml

    @pytest.mark.asyncio()
    async def test_delta_unavailable_flagged(self) -> None:
        from mcp_server.tools.task_workspace import get_task_analysis_report

        body = _report_response()
        body["delta"]["delta_available"] = False
        body["delta"]["added"] = []
        body["delta"]["resolved"] = []
        mock_client = MagicMock()
        mock_client.get_task_analysis_report = AsyncMock(return_value=body)
        with patch(
            "mcp_server.tools.task_workspace.get_client",
            return_value=mock_client,
        ):
            xml = await get_task_analysis_report(task_id="t-1")

        assert 'available="false"' in xml
        assert "Delta unavailable" in xml
