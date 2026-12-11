"""Two series of the keycloak measurement side by side: what each spent, what each changed, what the hidden tests
said, and what Council put into B — read off what the runner recorded, never re-measured.

The series directories are built in the shape the runner writes them (`run.json`, `evaluation.json`,
`reconcile.json`, `diff.patch`); the spend in them is read by `cli_stream`, the series' own reader.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from ai_council_eval import cli_stream
from ai_council_eval.dev_bench import compare

OPUS = "claude-opus-5-5"


def _spend(read: int, out: int, write: int) -> dict[str, Any]:
    event = {"type": "result", "subtype": "success", "is_error": False, "session_id": "s",
             "modelUsage": {OPUS: {"inputTokens": 10, "outputTokens": out, "cacheReadInputTokens": read,
                                   "cacheCreationInputTokens": write, "cacheCreationEphemeral1hInputTokens": write}}}
    spend = cli_stream.parse_stream([json.dumps(event)])["spend"]
    assert isinstance(spend, dict)
    return spend


def _patch(files: dict[str, tuple[int, int]]) -> str:
    out = []
    for path, (added, removed) in files.items():
        out += [f"diff --git a/{path} b/{path}", f"--- a/{path}", f"+++ b/{path}", f"@@ -1,{removed} +1,{added} @@"]
        out += ["-old"] * removed + ["+new"] * added
    return "\n".join(out) + "\n"


def _series(root: Path, series_id: str, variant: str, *, spend: dict[str, Any], files: dict[str, tuple[int, int]],
            hidden_failed: list[str], traces: dict[str, Any] | str, calls: list[dict[str, Any]]) -> Path:
    series_dir = root / series_id
    task = series_dir / "54280"
    task.mkdir(parents=True)
    (series_dir / "series.json").write_text(json.dumps({
        "id": series_id, "variant": variant, "tasks": ["54280"], "model": OPUS, "effort": "xhigh",
        "claude_version": "2.1.312 (Claude Code)", "snapshot": f"{variant}-snap",
        "copy": {"digest": {"graph": {"digest": "a5b44ff6"}}} if variant == "b" else None}))
    (task / "run.json").write_text(json.dumps({
        "ticket": "54280", "spend": spend, "calls": calls,
        "accepted": {"commit": f"{variant * 40}", "files": sorted(files)}}))
    (task / "diff.patch").write_text(_patch(files))
    hidden = ["T.a", "T.b", "T.c"]
    (task / "evaluation.json").write_text(json.dumps({
        "commit": variant * 40, "build": {"outcome": "ok", "exit": "0", "modules": ["services"]},
        "hidden": {"outcome": "ran", "tests": 3, "passed": [t for t in hidden if t not in hidden_failed],
                   "failed": hidden_failed, "errored": [], "skipped": 0},
        "regression": {"outcome": "ran", "tests": 2, "passed": ["R.x"], "failed": ["R.y"], "errored": [],
                       "skipped": 0},
        "own": {"outcome": "the task added or changed no tests"} if variant == "a" else {
            "outcome": "ran", "tests": 3, "passed": ["O.keeps"], "failed": ["O.expires", "O.denies"], "errored": [],
            "skipped": 0}}))
    (task / "reconcile.json").write_text(json.dumps({"difference": {OPUS: {"input_tokens": 0}}, "traces": traces}))
    return series_dir


def _call(kind: str, started: str, ended: str, turns: int, tools: int) -> dict[str, Any]:
    return {"kind": kind, "started": started, "ended": ended, "num_turns": turns, "tool_uses": tools, "stop": ""}


@pytest.fixture
def pair(tmp_path: Path) -> tuple[Path, Path]:
    a = _series(tmp_path, "A-1", "a", spend=_spend(1_000_000, 20_000, 50_000),
                files={"services/U.java": (10, 2), "server-spi-private/S.java": (3, 1)},
                hidden_failed=["T.b", "T.c"], traces={"mcp_servers": [], "mcp_calls": {}, "hook_records": 0,
                                                      "hook_chars": 0},
                calls=[_call("run", "2026-10-30T09:00:00+00:00", "2026-10-30T09:30:00+00:00", 40, 39)])
    b = _series(tmp_path, "B-1", "b", spend=_spend(4_000_000, 50_000, 100_000),
                files={"services/U.java": (12, 2), "docs/fgap.adoc": (4, 1)},
                hidden_failed=[], traces={"mcp_servers": ["ai-council: connected"],
                                          "mcp_calls": {"ai-council": {"brief_me_on": 3}}, "hook_records": 9,
                                          "hook_chars": 1_200},
                calls=[_call("run", "2026-10-30T10:00:00+00:00", "2026-10-30T11:00:00+00:00", 90, 88),
                       _call("rework", "2026-10-30T11:10:00+00:00", "2026-10-30T11:20:00+00:00", 10, 9)])
    return a, b


class TestComparingTwoSeries:
    def test_the_spend_is_each_series_own_total_by_kind_and_b_over_a(self, pair: tuple[Path, Path]) -> None:
        task = compare.compare_series(*pair)["tasks"]["54280"]

        assert task["spend"]["a"]["cache_read_input_tokens"] == 1_000_000
        assert task["spend"]["b"]["cache_read_input_tokens"] == 4_000_000
        assert task["spend"]["b_over_a"]["cache_read_input_tokens"] == pytest.approx(4.0)
        assert task["spend"]["b_over_a"]["output_tokens"] == pytest.approx(2.5)

    def test_the_work_counts_every_call_of_the_task(self, pair: tuple[Path, Path]) -> None:
        work = compare.compare_series(*pair)["tasks"]["54280"]["work"]

        assert work["a"] == {"calls": 1, "reworks": 0, "turns": 40, "tool_uses": 39, "minutes": 30.0}
        assert work["b"] == {"calls": 2, "reworks": 1, "turns": 100, "tool_uses": 97, "minutes": 70.0}

    def test_the_changes_name_what_only_one_of_them_touched(self, pair: tuple[Path, Path]) -> None:
        changes = compare.compare_series(*pair)["tasks"]["54280"]["changes"]

        assert changes["both"] == ["services/U.java"]
        assert changes["only_a"] == ["server-spi-private/S.java"]
        assert changes["only_b"] == ["docs/fgap.adoc"]
        assert changes["lines"] == {"a": {"added": 13, "removed": 3}, "b": {"added": 16, "removed": 3}}

    def test_the_line_count_reads_the_hunks_so_a_changed_line_that_looks_like_a_header_counts(
            self, pair: tuple[Path, Path]) -> None:
        a, b = pair
        (b / "54280" / "diff.patch").write_text(
            "diff --git a/docs/a.adoc b/docs/a.adoc\n--- a/docs/a.adoc\n+++ b/docs/a.adoc\n@@ -1,2 +1 @@\n-----\n"
            " text\ndiff --git a/S.java b/S.java\n--- a/S.java\n+++ b/S.java\n@@ -1 +1 @@\n-i++;\n+++i;\n")

        lines = compare.compare_series(a, b)["tasks"]["54280"]["changes"]["lines"]

        assert lines["b"] == {"added": 1, "removed": 2}, "an AsciiDoc listing's `----` and `++i;` are lines"

    def test_the_size_counts_clean_lines_by_kind_for_each(self, pair: tuple[Path, Path]) -> None:
        size = compare.compare_series(*pair)["tasks"]["54280"]["changes"]["size"]

        assert size["a"]["code"] == {"added": 13, "removed": 3} and size["a"]["docs"] == {"added": 0, "removed": 0}
        assert size["b"]["code"] == {"added": 12, "removed": 2} and size["b"]["docs"] == {"added": 4, "removed": 1}

    def test_the_size_of_the_kit_s_reference_solution_is_beside_them(self, pair: tuple[Path, Path],
                                                                     tmp_path: Path) -> None:
        a, b = pair
        kit = tmp_path / "kit"
        (kit / "hidden" / "54280").mkdir(parents=True)
        (kit / "hidden" / "54280" / "reference.patch").write_text(_patch({"services/R.java": (7, 2)}))
        recorded = json.loads((a / "series.json").read_text())
        (a / "series.json").write_text(json.dumps(recorded | {"kit": str(kit)}))

        size = compare.compare_series(a, b)["tasks"]["54280"]["changes"]["size"]

        assert size["reference"]["code"] == {"added": 7, "removed": 2}

    def test_a_missing_reference_is_named_not_read_as_an_empty_solution(self, pair: tuple[Path, Path],
                                                                       tmp_path: Path) -> None:
        a, b = pair
        assert compare.compare_series(a, b)["tasks"]["54280"]["changes"]["size"]["reference"] == "no kit recorded"
        recorded = json.loads((a / "series.json").read_text())
        (a / "series.json").write_text(json.dumps(recorded | {"kit": str(tmp_path / "kit")}))

        size = compare.compare_series(a, b)["tasks"]["54280"]["changes"]["size"]

        assert size["reference"] == "no reference in the kit"

    def test_the_hidden_tests_are_compared_test_by_test(self, pair: tuple[Path, Path]) -> None:
        tests = compare.compare_series(*pair)["tasks"]["54280"]["tests"]

        assert tests["hidden"]["a"] == {"outcome": "ran", "passed": 1, "of": 3}
        assert tests["hidden"]["b"] == {"outcome": "ran", "passed": 3, "of": 3}
        assert tests["hidden"]["only_b_passed"] == ["T.b", "T.c"] and tests["hidden"]["only_a_passed"] == []
        assert tests["regression"]["a"]["failed"] == ["R.y"]

    def test_the_task_s_own_tests_say_how_many_turn_red_without_the_change(self, pair: tuple[Path, Path]) -> None:
        own = compare.compare_series(*pair)["tasks"]["54280"]["tests"]["own"]

        assert own["a"] == "the task added or changed no tests"
        assert own["b"] == {"outcome": "ran", "of": 3, "red_on_base": 2, "green_on_base": 1}

    def test_council_s_traces_are_carried_for_each(self, pair: tuple[Path, Path]) -> None:
        traces = compare.compare_series(*pair)["tasks"]["54280"]["council"]

        assert traces["a"]["hook_records"] == 0 and traces["b"]["mcp_calls"] == {"ai-council": {"brief_me_on": 3}}

    def test_what_was_not_measured_says_so_rather_than_reading_as_zero(self, pair: tuple[Path, Path]) -> None:
        a, b = pair
        (a / "54280" / "evaluation.json").unlink()
        (b / "54280" / "reconcile.json").unlink()

        task = compare.compare_series(a, b)["tasks"]["54280"]

        assert task["tests"]["hidden"]["a"] == "not evaluated"
        assert task["council"]["b"] == "not reconciled"

    def test_a_pair_that_is_not_one_a_and_one_b_is_refused(self, pair: tuple[Path, Path]) -> None:
        a, _ = pair
        with pytest.raises(compare.CompareRefusedError, match="variant a and a series of variant b"):
            compare.compare_series(a, a)


CLEAN_LINES_PATCH = """\
diff --git a/services/src/main/java/org/x/Perm.java b/services/src/main/java/org/x/Perm.java
--- a/services/src/main/java/org/x/Perm.java
+++ b/services/src/main/java/org/x/Perm.java
@@ -1,4 +1,9 @@
 class Perm {
-    int b;
---i;
+    int a = 1;
+
+    // why a is one
+    /* a block
+     * comment
+     */
+    return a;
 }
\\ No newline at end of file
diff --git a/tests/base/src/test/java/org/x/PermTest.java b/tests/base/src/test/java/org/x/PermTest.java
new file mode 100644
--- /dev/null
+++ b/tests/base/src/test/java/org/x/PermTest.java
@@ -0,0 +1,4 @@
+class PermTest {
+
+    void denies() {}
+}
diff --git a/docs/guide/x.adoc b/docs/guide/x.adoc
--- a/docs/guide/x.adoc
+++ b/docs/guide/x.adoc
@@ -0,0 +1,3 @@
+== Section
+
+Linking a provider needs the scope.
diff --git a/js/admin/messages_en.properties b/js/admin/messages_en.properties
--- a/js/admin/messages_en.properties
+++ b/js/admin/messages_en.properties
@@ -1 +1,2 @@
-label=Old
+# note
+label=New
"""


class TestCountingCleanLines:
    """A change's size is read in lines that carry something: blank lines and lines that are only a comment do not
    count, and each line counts for the kind of file it is in — production code, tests, documentation, the rest."""

    def test_each_kind_counts_its_lines_and_leaves_out_blanks_and_comments(self) -> None:
        size = compare.clean_lines(CLEAN_LINES_PATCH)

        assert size["code"] == {"added": 2, "removed": 2}, "int a, return a; int b and a removed `--i;`"
        assert size["tests"] == {"added": 3, "removed": 0}
        assert size["docs"] == {"added": 2, "removed": 0}
        assert size["other"] == {"added": 1, "removed": 1}

    def test_a_removed_line_that_starts_with_two_dashes_is_code_not_a_file_header(self) -> None:
        patch = ("diff --git a/S.java b/S.java\n--- a/S.java\n+++ b/S.java\n@@ -1 +1 @@\n---i;\n+++i;\n"
                 "diff --git a/db/V2.sql b/db/V2.sql\n--- a/db/V2.sql\n+++ b/db/V2.sql\n@@ -1,2 +0,0 @@\n"
                 "--- the old table\n-DROP TABLE t;\n")

        size = compare.clean_lines(patch)

        assert size["code"] == {"added": 1, "removed": 2}, "`--i;`, `++i;`, the DROP; `-- the old table` is a comment"

    def test_a_plain_diff_with_its_own_prefixes_and_timestamps_is_read_by_its_paths(self) -> None:
        patch = ("diff -ruN before/services/src/main/java/U.java after/services/src/main/java/U.java\n"
                 "--- a/services/src/main/java/U.java\t2026-10-30 17:30:54.938886355 +0300\n"
                 "+++ b/services/src/main/java/U.java\t2026-10-30 17:31:00.909811290 +0300\n"
                 "@@ -1 +1,2 @@\n auth.users().requireManage(user);\n+auth.users().requireManageCredentials(user);\n"
                 "diff -ruN a/docs/x.adoc b/docs/x.adoc\n--- a/docs/x.adoc\t1970-01-01 04:00:00.000000000 +0400\n"
                 "+++ b/docs/x.adoc\t2026-10-29 15:24:17.819353055 +0300\n@@ -0,0 +1 @@\n+A new paragraph.\n")

        size = compare.clean_lines(patch)

        assert size["code"] == {"added": 1, "removed": 0} and size["docs"] == {"added": 1, "removed": 0}
        assert size["other"] == {"added": 0, "removed": 0}

    def test_a_file_known_only_by_its_directory_and_a_deleted_file_keep_their_kind(self) -> None:
        patch = ("diff -ruN before/testsuite/utils/Helper.java after/testsuite/utils/Helper.java\n"
                 "--- a/testsuite/utils/Helper.java\t2026-10-30 17:30:54 +0300\n"
                 "+++ b/testsuite/utils/Helper.java\t2026-10-30 17:31:00 +0300\n@@ -1 +1,2 @@\n x();\n+y();\n"
                 "diff --git a/services/src/main/java/Gone.java b/services/src/main/java/Gone.java\n"
                 "deleted file mode 100644\n--- a/services/src/main/java/Gone.java\n+++ /dev/null\n"
                 "@@ -1,2 +0,0 @@\n-class Gone {\n-}\n")

        size = compare.clean_lines(patch)

        assert size["tests"] == {"added": 1, "removed": 0}, "testsuite/ is tests by its directory alone"
        assert size["code"] == {"added": 0, "removed": 2}, "a deleted file is named by its --- header"

    def test_a_trailer_after_the_last_hunk_is_not_a_line_of_the_change(self) -> None:
        patch = ("From eb3ac9a4 Mon Sep 17 00:00:00 2001\nSubject: [PATCH] Fix\n\n---\n X.java | 2 +-\n\n"
                 "diff --git a/src/main/X.java b/src/main/X.java\n--- a/src/main/X.java\n+++ b/src/main/X.java\n"
                 "@@ -1,3 +1,3 @@\n class X {\n-  int a;\n+  int b;\n }\n-- \n2.43.0\n")

        assert compare.clean_lines(patch)["code"] == {"added": 1, "removed": 1}, "git format-patch signs off with `-- `"

    def test_two_plain_diffs_one_after_another_are_two_files(self) -> None:
        patch = ("--- before/src/main/X.java\t2026-10-01 10:00:00\n+++ after/src/main/X.java\t2026-10-01 10:00:00\n"
                 "@@ -1,2 +1,2 @@\n class X {\n-  int a;\n+  int b;\n"
                 "--- before/src/test/XTest.java\t2026-10-01 10:00:00\n"
                 "+++ after/src/test/XTest.java\t2026-10-01 10:00:00\n@@ -1 +1,2 @@\n class XTest {\n+  void t() {}\n")

        size = compare.clean_lines(patch)

        assert size["code"] == {"added": 1, "removed": 1} and size["tests"] == {"added": 1, "removed": 0}

    def test_a_side_that_ends_without_a_newline_does_not_end_the_hunk(self) -> None:
        patch = ("diff --git a/a.properties b/a.properties\n--- a/a.properties\n+++ b/a.properties\n"
                 "@@ -1,2 +1,2 @@\n keep=1\n-last=old\n\\ No newline at end of file\n+last=new\n"
                 "\\ No newline at end of file\n")

        assert compare.clean_lines(patch)["other"] == {"added": 1, "removed": 1}

    def test_a_line_holding_a_form_feed_is_one_line(self) -> None:
        patch = ("diff --git a/X.java b/X.java\n--- a/X.java\n+++ b/X.java\n"
                 "@@ -1,2 +1,3 @@\n class X {\x0c}\n-int a;\n+int b;\n+int c;\n")

        assert compare.clean_lines(patch)["code"] == {"added": 2, "removed": 1}, "diff ends a line at \\n alone"

    def test_a_path_git_quotes_is_read_unquoted(self) -> None:
        patch = ('diff --git "a/core/\\321\\204.java" "b/core/\\321\\204.java"\n--- "a/core/\\321\\204.java"\n'
                 '+++ "b/core/\\321\\204.java"\n@@ -0,0 +1 @@\n+class F {}\n')

        assert compare.clean_lines(patch)["code"] == {"added": 1, "removed": 0}, "core.quotePath C-quotes non-ASCII"

    def test_a_hunk_shorter_than_its_header_says_ends_at_the_next_file(self) -> None:
        patch = ("diff --git a/X.java b/X.java\n--- a/X.java\n+++ b/X.java\n@@ -1,3 +1,4 @@\n x();\n+y();\n"
                 "diff --git a/docs/a.adoc b/docs/a.adoc\n--- a/docs/a.adoc\n+++ b/docs/a.adoc\n"
                 "@@ -0,0 +1 @@\n+Text.\n")

        size = compare.clean_lines(patch)

        assert size["code"] == {"added": 1, "removed": 0} and size["docs"] == {"added": 1, "removed": 0}
