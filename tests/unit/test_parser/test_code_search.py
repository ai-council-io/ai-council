"""Tests for parser-service CodeSearch — pattern compilation, walker caps, RPC contract.

Three layers:
- ``compile_pattern`` — literal/regex compilation and the smart-case rule.
- ``collect_matches`` — pure synchronous walker; covers per-call caps.
  These caps are what prevented the 2026-04-30 incident (a wide ``glob=*``
  on big-crm froze the *gateway* event loop because the walker
  used to live there). Keeping the caps tested here means the parser
  process can never be talked into an unbounded walk either.
- ``ParserServiceImpl.code_search`` — the gRPC adapter; covers
  path-traversal rejection, defaulting, input validation, and offload
  to a worker thread.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import regex
from ai_council_proto.ai_council.parser.v1 import CodeSearchRequest
from grpclib import GRPCError, Status
from parser_service import code_search as cs
from parser_service.servicer import ParserServiceImpl


def _write(root: Path, rel: str, content: str) -> None:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(content, encoding="utf-8")


def _lit(pattern: str) -> regex.Pattern[str]:
    """Compile a literal pattern with default (smart-case) semantics."""
    return cs.compile_pattern(pattern, is_regex=False, case_mode="smart")


# ---------------------------------------------------------------------------
# compile_pattern — literal/regex modes and the smart-case rule
# ---------------------------------------------------------------------------


class TestCompilePattern:
    def test_literal_pattern_is_escaped(self) -> None:
        p = cs.compile_pattern("a.b", is_regex=False, case_mode="smart")
        assert p.search("a.b")
        assert p.search("axb") is None

    def test_smart_case_lowercase_is_insensitive(self) -> None:
        p = cs.compile_pattern("odoo_", is_regex=False, case_mode="smart")
        assert p.search("ODOO_HOST")
        assert p.search("dwh_merchant_odoo_id")

    def test_smart_case_uppercase_is_sensitive(self) -> None:
        """The ODOO_ incident: an uppercase pattern must not match odoo_id."""
        p = cs.compile_pattern("ODOO_", is_regex=False, case_mode="smart")
        assert p.search("ODOO_HOST")
        assert p.search("dwh_merchant_odoo_id") is None

    def test_explicit_insensitive_overrides_uppercase(self) -> None:
        p = cs.compile_pattern("ODOO_", is_regex=False, case_mode="insensitive")
        assert p.search("dwh_merchant_odoo_id")

    def test_explicit_sensitive_overrides_lowercase(self) -> None:
        p = cs.compile_pattern("odoo_", is_regex=False, case_mode="sensitive")
        assert p.search("ODOO_HOST") is None
        assert p.search("odoo_client")

    def test_regex_mode(self) -> None:
        p = cs.compile_pattern(r"def \w+_search", is_regex=True, case_mode="smart")
        assert p.search("def code_search(root):")
        assert p.search("def search(root):") is None

    def test_smart_case_ignores_regex_escapes(self) -> None:
        """``\\S`` must not flip an otherwise-lowercase regex to sensitive."""
        p = cs.compile_pattern(r"\Sfoo", is_regex=True, case_mode="smart")
        assert p.search("XFOO")

    def test_invalid_regex_raises(self) -> None:
        with pytest.raises(cs.PatternError):
            cs.compile_pattern("(unclosed", is_regex=True, case_mode="smart")

    def test_empty_case_mode_means_smart(self) -> None:
        p = cs.compile_pattern("HIT", is_regex=False, case_mode="")
        assert p.search("hit") is None


# ---------------------------------------------------------------------------
# collect_matches — pure walker
# ---------------------------------------------------------------------------


def test_collect_matches_finds_pattern_with_context(tmp_path: Path) -> None:
    _write(tmp_path, "pkg/a.py", "alpha\nbeta\nNEEDLE here\ngamma\ndelta\n")
    _write(tmp_path, "pkg/b.py", "no match in this file\n")

    result = cs.collect_matches(tmp_path, _lit("needle"), "*.py", limit=50, context_lines=2)

    assert result.truncated is False
    assert result.reason == ""
    assert len(result.matches) == 1
    m = result.matches[0]
    assert m.file_path == "pkg/a.py"
    assert m.line_number == 3
    assert "NEEDLE" in m.line_content
    assert m.context == ["1: alpha", "2: beta", "4: gamma", "5: delta"]


def test_collect_matches_smart_case_regression(tmp_path: Path) -> None:
    """End-to-end regression for the ODOO_ incident."""
    _write(tmp_path, "dag.py", "old_odoo_id = row.dwh_merchant_odoo_id\n")
    _write(tmp_path, "client.py", 'host = os.getenv("ODOO_HOST")\n')

    result = cs.collect_matches(tmp_path, _lit("ODOO_"), "*.py", limit=50, context_lines=0)

    paths = [m.file_path for m in result.matches]
    assert paths == ["client.py"]


def test_collect_matches_skips_excluded_dirs_and_extensions(tmp_path: Path) -> None:
    _write(tmp_path, "src/keep.py", "MARKER inside src\n")
    _write(tmp_path, ".git/objects/pack.py", "MARKER inside git\n")
    _write(tmp_path, "node_modules/foo.py", "MARKER inside node_modules\n")
    _write(tmp_path, "build/bar.py", "MARKER inside build\n")
    (tmp_path / "src/img.png").write_bytes(b"MARKER")

    result = cs.collect_matches(tmp_path, _lit("marker"), "*", limit=50, context_lines=0)

    paths = sorted(m.file_path for m in result.matches)
    assert paths == ["src/keep.py"]


def test_collect_matches_does_not_descend_into_excluded_dirs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """``.git/objects/**`` must never count toward ``_MAX_FILES_VISITED``.

    Regression for the post-hoc filtering bug: the previous walker used
    ``rglob`` which yielded every path under ``.git/`` and only filtered
    *after* incrementing ``visited``. With ``_MAX_FILES_VISITED=3`` and
    five .git files plus a real source file, the source would never be
    reached. The fix prunes the descent in-place via ``os.walk``.
    """
    monkeypatch.setattr(cs, "_MAX_FILES_VISITED", 3)
    for i in range(50):
        _write(tmp_path, f".git/objects/o{i}.py", "junk\n")
    _write(tmp_path, "src/keep.py", "MARKER\n")

    result = cs.collect_matches(tmp_path, _lit("marker"), "*.py", limit=50, context_lines=0)

    paths = [m.file_path for m in result.matches]
    assert paths == ["src/keep.py"]
    # Walker did NOT trip the visited cap because it never entered .git/.
    assert result.reason != "max_files"


def test_collect_matches_rejects_symlink_escape(tmp_path: Path) -> None:
    """Symlink under the project that points outside must not be read.

    Without this check, a symlink ``project/leak.py -> /etc/passwd``
    would be opened and its contents returned over gRPC.
    """
    project_root = tmp_path / "project"
    outside = tmp_path / "outside"
    project_root.mkdir()
    outside.mkdir()
    secret = outside / "secret.py"
    secret.write_text("PASSWORD here\n", encoding="utf-8")

    leak = project_root / "leak.py"
    leak.symlink_to(secret)
    # Sanity check — also a real in-project file with a different match
    # so we know the walker did run.
    _write(project_root, "real.py", "innocuous content\n")

    result = cs.collect_matches(project_root, _lit("password"), "*.py", limit=50, context_lines=0)

    assert result.matches == []


def test_collect_matches_skips_binary_files_via_nul_sniff(tmp_path: Path) -> None:
    """Binary files outside ``_SKIP_EXTENSIONS`` must still be skipped."""
    (tmp_path / "data.parquet").write_bytes(b"PAR1\x00\x00\x00MARKER\x00\x00")
    _write(tmp_path, "code.py", "MARKER\n")

    result = cs.collect_matches(tmp_path, _lit("marker"), "*", limit=50, context_lines=0)

    paths = [m.file_path for m in result.matches]
    assert paths == ["code.py"]


def test_collect_matches_caps_oversize_line_content(tmp_path: Path) -> None:
    """A multi-megabyte single line must not blow up the response.

    The cap is windowed around the match: even when the match sits past
    ``_MAX_LINE_CHARS``, the reported content must still CONTAIN the
    matched text (both edges elided with ``…``).
    """
    huge_prefix = "x" * 5000
    _write(tmp_path, "wide.py", f"{huge_prefix}MARKER{'y' * 5000}\n")

    result = cs.collect_matches(tmp_path, _lit("marker"), "*.py", limit=50, context_lines=0)

    assert len(result.matches) == 1
    content = result.matches[0].line_content
    assert len(content) <= cs._MAX_LINE_CHARS + 2
    assert "MARKER" in content
    assert content.startswith("…")
    assert content.endswith("…")


def test_collect_matches_short_prefix_match_keeps_line_start(tmp_path: Path) -> None:
    """A match near the start of a long line keeps the line's beginning."""
    _write(tmp_path, "wide.py", f"MARKER{'y' * 5000}\n")

    result = cs.collect_matches(tmp_path, _lit("marker"), "*.py", limit=50, context_lines=0)

    content = result.matches[0].line_content
    assert content.startswith("MARKER")
    assert content.endswith("…")


def test_collect_matches_redos_pattern_raises_timeout(tmp_path: Path) -> None:
    """The ReDoS guard: a catastrophically backtracking regex must abort
    with TimeoutError quickly instead of freezing the process."""
    _write(tmp_path, "bait.py", "a" * 200 + "b\n")
    pattern = cs.compile_pattern(r"(a|aa)+$", is_regex=True, case_mode="sensitive")

    with pytest.raises(TimeoutError):
        cs.collect_matches(tmp_path, pattern, "*.py", limit=50, context_lines=0)


def test_collect_matches_scans_only_line_prefix(tmp_path: Path) -> None:
    """Matching is bounded to the first ``_MAX_SCAN_CHARS`` of a line.

    This caps the worst-case cost of a single ``re`` call (ReDoS guard);
    a match buried beyond the window is not found — documented behavior.
    """
    _write(tmp_path, "wide.py", "x" * (cs._MAX_SCAN_CHARS + 10) + "MARKER\n")

    result = cs.collect_matches(tmp_path, _lit("marker"), "*.py", limit=50, context_lines=0)

    assert result.matches == []


def test_collect_matches_honours_match_limit(tmp_path: Path) -> None:
    for i in range(5):
        _write(tmp_path, f"f{i}.py", "HIT\n")

    result = cs.collect_matches(tmp_path, _lit("hit"), "*.py", limit=3, context_lines=0)

    assert result.truncated is True
    assert result.reason == "limit"
    assert len(result.matches) == 3


def test_collect_matches_per_file_cap(tmp_path: Path) -> None:
    _write(tmp_path, "f.py", "HIT\n" * 5)

    result = cs.collect_matches(
        tmp_path, _lit("hit"), "*.py", limit=50, context_lines=0,
        max_matches_per_file=2,
    )

    assert len(result.matches) == 2
    assert result.truncated is False
    assert result.capped_files == [cs.FileCap("f.py", total_matches=5, shown_matches=2)]


def test_collect_matches_per_file_cap_zero_means_unlimited(tmp_path: Path) -> None:
    _write(tmp_path, "f.py", "HIT\n" * 5)

    result = cs.collect_matches(
        tmp_path, _lit("hit"), "*.py", limit=50, context_lines=0,
        max_matches_per_file=0,
    )

    assert len(result.matches) == 5
    assert result.capped_files == []


def test_collect_matches_suppressed_do_not_consume_global_limit(tmp_path: Path) -> None:
    """One noisy file must not starve matches from other files."""
    _write(tmp_path, "a_noisy.py", "HIT\n" * 10)
    _write(tmp_path, "b_signal.py", "HIT\n")

    result = cs.collect_matches(
        tmp_path, _lit("hit"), "*.py", limit=4, context_lines=0,
        max_matches_per_file=2,
    )

    paths = [m.file_path for m in result.matches]
    assert paths == ["a_noisy.py", "a_noisy.py", "b_signal.py"]
    assert result.truncated is False
    assert result.capped_files == [
        cs.FileCap("a_noisy.py", total_matches=10, shown_matches=2),
    ]


def test_collect_matches_skips_files_above_size_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cs, "_MAX_FILE_BYTES", 16)
    _write(tmp_path, "small.py", "HIT\n")
    _write(tmp_path, "big.py", "HIT " * 100)

    result = cs.collect_matches(tmp_path, _lit("hit"), "*.py", limit=50, context_lines=0)

    paths = {m.file_path for m in result.matches}
    assert paths == {"small.py"}


def test_collect_matches_caps_total_bytes_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cs, "_MAX_TOTAL_BYTES_READ", 32)
    for i in range(10):
        _write(tmp_path, f"f{i}.py", "HIT padding padding padding\n")

    result = cs.collect_matches(tmp_path, _lit("hit"), "*.py", limit=50, context_lines=0)

    assert result.truncated is True
    assert result.reason == "max_bytes"
    assert len(result.matches) < 10


def test_collect_matches_caps_files_visited(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cs, "_MAX_FILES_VISITED", 3)
    for i in range(20):
        _write(tmp_path, f"f{i}.py", "noise\n")

    result = cs.collect_matches(tmp_path, _lit("hit"), "*.py", limit=50, context_lines=0)

    assert result.matches == []
    assert result.truncated is True
    assert result.reason == "max_files"


def test_collect_matches_caps_walltime(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(cs, "_MAX_WALL_SECONDS", 0.5)
    for i in range(5):
        _write(tmp_path, f"f{i}.py", "HIT\n")
    ticks = iter([100.0] + [1000.0] * 100)
    monkeypatch.setattr(cs.time, "monotonic", lambda: next(ticks))

    result = cs.collect_matches(tmp_path, _lit("hit"), "*.py", limit=50, context_lines=0)

    assert result.matches == []
    assert result.truncated is True
    assert result.reason == "max_walltime"


def test_collect_matches_caps_walltime_inside_line_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The wall-time budget must interrupt scanning WITHIN a single file.

    Directory- and file-level checks alone cannot stop a scan of one
    huge file (ReDoS hardening): with the clock jumping right after the
    file is opened, the per-line check must abort before emitting all
    matches.
    """
    monkeypatch.setattr(cs, "_MAX_WALL_SECONDS", 0.5)
    _write(tmp_path, "big.py", "HIT\n" * 200)
    # Calls: started, dir-level check, file-level check — then the line
    # loop. Everything from the first in-file check onward sees a clock
    # far past the budget.
    ticks = iter([100.0, 100.0, 100.0] + [1000.0] * 100)
    monkeypatch.setattr(cs.time, "monotonic", lambda: next(ticks))

    result = cs.collect_matches(tmp_path, _lit("hit"), "*.py", limit=500, context_lines=0)

    assert result.truncated is True
    assert result.reason == "max_walltime"
    assert len(result.matches) < 200


# ---------------------------------------------------------------------------
# ParserServiceImpl.code_search — RPC adapter
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_rpc_returns_matches_under_projects_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Pretend tmp_path is the canonical /projects root so the security
    # check accepts it without us mounting an actual /projects on the host.
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,))
    project = tmp_path / "demo"
    _write(project, "x.py", "HELLO world\n")

    impl = ParserServiceImpl()
    resp = await impl.code_search(CodeSearchRequest(
        project_path=str(project),
        pattern="HELLO",
        glob="*.py",
        limit=10,
        context_lines=0,
    ))

    assert resp.truncated is False
    assert resp.truncation_reason == ""
    assert len(resp.matches) == 1
    assert resp.matches[0].file_path == "x.py"
    assert resp.matches[0].line_number == 1
    assert resp.matches[0].line_content == "HELLO world"


@pytest.mark.asyncio
async def test_rpc_rejects_paths_outside_projects_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Walker must refuse paths outside /projects, even for valid dirs."""
    safe_root = tmp_path / "safe"
    safe_root.mkdir()
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", safe_root)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (safe_root,))

    outside = tmp_path / "outside"
    outside.mkdir()
    _write(outside, "secret.py", "TOKEN here\n")

    impl = ParserServiceImpl()
    resp = await impl.code_search(CodeSearchRequest(
        project_path=str(outside),
        pattern="TOKEN",
        glob="*.py",
        limit=10,
        context_lines=0,
    ))

    assert resp.matches == []
    assert resp.truncated is False


@pytest.mark.asyncio
async def test_rpc_defaults_glob_and_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,))
    project = tmp_path / "demo"
    _write(project, "x.py", "HIT\n")
    _write(project, "y.txt", "HIT\n")

    impl = ParserServiceImpl()
    # glob="" -> default *.py; limit=0 -> default 50
    resp = await impl.code_search(CodeSearchRequest(
        project_path=str(project), pattern="HIT", glob="", limit=0, context_lines=0,
    ))

    paths = {m.file_path for m in resp.matches}
    assert paths == {"x.py"}


@pytest.mark.asyncio
async def test_rpc_empty_case_mode_means_smart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Proto3 default ``case_mode=""`` must behave as smart-case."""
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,))
    project = tmp_path / "demo"
    _write(project, "x.py", "odoo_id = 1\nODOO_HOST = 2\n")

    impl = ParserServiceImpl()
    resp = await impl.code_search(CodeSearchRequest(
        project_path=str(project), pattern="ODOO_", glob="*.py", limit=10,
    ))

    assert len(resp.matches) == 1
    assert resp.matches[0].line_number == 2


@pytest.mark.asyncio
async def test_rpc_regex_mode_and_per_file_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,))
    project = tmp_path / "demo"
    _write(project, "x.py", "def one_search():\ndef two_search():\ndef three_search():\n")

    impl = ParserServiceImpl()
    resp = await impl.code_search(CodeSearchRequest(
        project_path=str(project),
        pattern=r"def \w+_search",
        glob="*.py",
        limit=10,
        regex=True,
        max_matches_per_file=2,
    ))

    assert len(resp.matches) == 2
    assert len(resp.capped_files) == 1
    cap = resp.capped_files[0]
    assert cap.file_path == "x.py"
    assert cap.total_matches == 3
    assert cap.shown_matches == 2


@pytest.mark.asyncio
async def test_rpc_invalid_regex_raises_invalid_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,))
    project = tmp_path / "demo"
    _write(project, "x.py", "content\n")

    impl = ParserServiceImpl()
    with pytest.raises(GRPCError) as excinfo:
        await impl.code_search(CodeSearchRequest(
            project_path=str(project), pattern="(unclosed", glob="*.py",
            limit=10, regex=True,
        ))

    assert excinfo.value.status == Status.INVALID_ARGUMENT
    assert "invalid regex" in (excinfo.value.message or "")


@pytest.mark.asyncio
async def test_rpc_redos_pattern_raises_invalid_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A catastrophic regex must surface as a clear client fault, not hang."""
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,))
    project = tmp_path / "demo"
    _write(project, "bait.py", "a" * 200 + "b\n")

    impl = ParserServiceImpl()
    with pytest.raises(GRPCError) as excinfo:
        await impl.code_search(CodeSearchRequest(
            project_path=str(project), pattern=r"(a|aa)+$", glob="*.py",
            limit=10, regex=True, case_mode="sensitive",
        ))

    assert excinfo.value.status == Status.INVALID_ARGUMENT
    assert "timed out" in (excinfo.value.message or "")


@pytest.mark.asyncio
async def test_rpc_overlong_pattern_raises_invalid_argument(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("parser_service.servicer._PROJECTS_ROOT", tmp_path)
    monkeypatch.setattr("parser_service.servicer._ALLOWED_FILE_ROOTS", (tmp_path,))
    project = tmp_path / "demo"
    _write(project, "x.py", "content\n")

    impl = ParserServiceImpl()
    with pytest.raises(GRPCError) as excinfo:
        await impl.code_search(CodeSearchRequest(
            project_path=str(project), pattern="x" * 513, glob="*.py", limit=10,
        ))

    assert excinfo.value.status == Status.INVALID_ARGUMENT


class TestMultiRepoSymlinks:
    """ADR-046 (M2.7): local repos are top-level symlinks under the root."""

    def test_symlinked_repo_files_are_searched(self, tmp_path: Path) -> None:
        live = tmp_path / "projects" / "web"
        (live / "src").mkdir(parents=True)
        (live / "src" / "main.py").write_text("class WebRenderer: pass\n")
        root = tmp_path / "clones" / "pid"
        root.mkdir(parents=True)
        (root / "web").symlink_to(live, target_is_directory=True)

        result = cs.collect_matches(root, _lit("WebRenderer"), "", 10, 0)
        assert len(result.matches) == 1
        assert result.matches[0].file_path == "web/src/main.py"

    def test_symlink_cycle_does_not_hang(self, tmp_path: Path) -> None:
        root = tmp_path / "root"
        (root / "repo").mkdir(parents=True)
        (root / "repo" / "a.py").write_text("needle = 1\n")
        (root / "repo" / "loop").symlink_to(root, target_is_directory=True)

        result = cs.collect_matches(root, _lit("needle"), "", 10, 0)
        assert len(result.matches) == 1

    def test_escape_symlink_outside_sanctioned_roots_rejected(
        self, tmp_path: Path,
    ) -> None:
        # A symlinked FILE deep in the tree pointing outside every allowed
        # root must stay invisible (the guard only sanctions TOP-LEVEL
        # directory symlinks — the ADR-046 repo shape).
        secret = tmp_path / "secret.py"
        secret.write_text("needle = 1\n")
        root = tmp_path / "root"
        (root / "repo").mkdir(parents=True)
        (root / "repo" / "leak.py").symlink_to(secret)

        result = cs.collect_matches(root, _lit("needle"), "", 10, 0)
        assert result.matches == []
