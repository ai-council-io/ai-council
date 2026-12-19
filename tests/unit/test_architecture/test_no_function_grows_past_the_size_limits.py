"""No function or class past the analyzer's size limits grows, and none starts there (`tests/size_ratchet.py`).

Measured 2026-10-21: the April decomposition took analysis-plugins from 176 long methods to 0
(changelog "Long Method & Complexity Refactoring"); six months later the dashboard counted 1 964
`long_method`, 527 `too_many_parameters` and 29 god classes. Nothing that runs during an edit looked
at size — ruff selects no C90/PLR rule, ESLint has no complexity rule — so the cleanup held for as
long as someone remembered it. This gate is that memory, executed.

The ratchet's own rules are tested on a throwaway repository measured by the REAL analyzer, with
answers known before the run; the repository itself is judged last, against the committed baseline.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests import size_ratchet
from tests.size_ratchet import (
    BASELINE,
    METRICS,
    initial,
    initial_kind,
    judge,
    limits,
    load_baseline,
    measure,
    save_baseline,
    tighten,
)

_LONG = "def long_one(x):\n" + "".join(f"    v{i} = x + {i}\n" for i in range(40)) + "    return v0\n"
_SMALL = "def small(a):\n    return a\n"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _write(repo: Path, rel: str, text: str) -> None:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    _git(repo, "add", rel)


@pytest.fixture()
def repo(tmp_path: Path) -> Path:
    """A repository whose sizes are known: one long function, one small, and two that must not count."""
    _git(tmp_path, "init", "-q")
    _write(tmp_path, "pyproject.toml", '[tool.ruff]\nextend-exclude = ["gen/**"]\n')
    _write(tmp_path, ".smellignore", "tests/\n")
    _write(tmp_path, "pkg/work.py", _LONG + "\n\n" + _SMALL)
    _write(tmp_path, "tests/test_work.py", _LONG.replace("long_one", "long_test"))
    _write(tmp_path, "gen/stub.py", _LONG.replace("long_one", "long_generated"))
    return tmp_path


def _names(problems: list[str]) -> list[str]:
    return sorted(p.split()[1].rsplit(".", 1)[-1] for p in problems)


class TestTheRatchet:
    def test_a_new_function_past_the_limits_is_refused(self, repo: Path) -> None:
        problems = judge(measure(repo), {}, limits())
        assert _names(problems) == ["long_one"], problems
        assert "is new and past the limits" in problems[0] and "loc 42 > 30" in problems[0]  # def + 40 + return

    def test_test_code_and_generated_code_are_not_measured(self, repo: Path) -> None:
        keys = " ".join(measure(repo))
        assert "long_one" in keys, "the positive control: the one function that must be measured"
        assert "long_test" not in keys and "long_generated" not in keys

    def test_a_file_git_ignores_is_not_measured(self, repo: Path) -> None:
        # Measured 2026-10-21: the working tree held katex's Python scripts under
        # services/diagram-validator/node_modules, and the ratchet recorded them — a dependency
        # bump would have turned it red on code nobody here wrote.
        _write(repo, ".gitignore", "node_modules/\n")
        vendored = repo / "pkg" / "node_modules" / "dep.py"
        vendored.parent.mkdir(parents=True)
        vendored.write_text(_LONG.replace("long_one", "long_vendored"), encoding="utf-8")
        _write(repo, "pkg/fresh.py", _LONG.replace("long_one", "long_fresh"))
        _git(repo, "reset", "-q", "pkg/fresh.py")  # new and not yet added: git would still commit it

        keys = " ".join(measure(repo))
        assert "long_one" in keys and "long_fresh" in keys, "the controls: tracked and new files count"
        assert "long_vendored" not in keys

    def test_the_analyzer_is_never_handed_what_git_ignores(
        self, repo: Path, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        # Measured 2026-10-24: `services/` analysed in place parsed the 9 317 files of
        # services/diagram-validator/node_modules — ignored only by the repository's root .gitignore,
        # which a walk starting below it never reads — and the gate held 15 GB for files the filter
        # above then threw away. Not measuring them is not enough: they must never be walked.
        _write(repo, ".gitignore", "node_modules/\n")
        vendored = repo / "pkg" / "node_modules" / "dep.py"
        vendored.parent.mkdir(parents=True)
        vendored.write_text(_LONG.replace("long_one", "long_vendored"), encoding="utf-8")
        walked: list[str] = []
        analyse = size_ratchet.run_analysis

        def _spy(path: Path, *args: object, **kwargs: object) -> object:
            walked.extend(str(p.relative_to(path)) for p in Path(path).rglob("*.py"))
            return analyse(path, *args, **kwargs)  # type: ignore[arg-type] — passed through as given

        monkeypatch.setattr(size_ratchet, "run_analysis", _spy)
        measure(repo)
        assert "work.py" in walked, "the control: a tracked file reaches the analyzer"
        assert not [p for p in walked if "node_modules" in p], walked

    def test_a_recorded_function_may_stay_but_not_grow(self, repo: Path) -> None:
        baseline = initial(measure(repo), limits())
        assert judge(measure(repo), baseline, limits()) == []

        _write(repo, "pkg/work.py", _LONG.replace("    return v0\n", "    w = 1\n    return v0\n") + _SMALL)
        problems = judge(measure(repo), baseline, limits())
        assert _names(problems) == ["long_one"]
        assert "grew past its recorded size: loc 43 > 42" in problems[0]

    def test_a_function_moved_unchanged_keeps_its_record(self, repo: Path) -> None:
        baseline = initial(measure(repo), limits())
        _git(repo, "mv", "pkg", "lib")
        moved = measure(repo)
        assert not any(k.startswith("pkg:") for k in moved), "the move must change the key"
        assert judge(moved, baseline, limits()) == []

    def test_tighten_lowers_records_and_never_adds_one(self, repo: Path) -> None:
        baseline = initial(measure(repo), limits())
        shorter = _LONG.replace("".join(f"    v{i} = x + {i}\n" for i in range(35, 40)), "")
        _write(repo, "pkg/work.py", shorter + _LONG.replace("long_one", "long_two"))
        tightened = tighten(measure(repo), baseline, limits())
        assert [entry["loc"] for entry in tightened.values()] == [37]
        assert not any("long_two" in key for key in tightened), "tighten must never bless a new one"


def _many_small(count: int, prefix: str = "f") -> str:
    """A file of small functions: every function within the limits, the file as long as asked."""
    return "".join(f"def {prefix}{i}(a):\n    return a + {i}\n\n" for i in range(count))


def _file_problems(problems: list[str]) -> list[str]:
    return [p for p in problems if ":file/" in p.split()[1]]


class TestTheRatchetOnFiles:
    """A file is judged like a function: L8's `large_file` limit, effective lines of code.

    Measured 2026-11-19 (RF-D3): `graph_service/domain/knowledge.py` grew 6 595 → 7 076 lines while
    this gate stayed green — every function in it was within the limits, and the file itself was
    measured by nobody.
    """

    def test_a_new_file_past_the_limits_is_refused_though_every_function_is_small(self, repo: Path) -> None:
        _write(repo, "pkg/big.py", _many_small(400))
        problems = _file_problems(judge(measure(repo), {}, limits()))
        assert len(problems) == 1 and "pkg/big.py" in problems[0], problems
        assert "is new and past the limits: effective_loc 800 > 750" in problems[0], problems

    def test_a_file_within_the_limits_is_not_refused(self, repo: Path) -> None:
        _write(repo, "pkg/fits.py", _many_small(300))
        assert _file_problems(judge(measure(repo), {}, limits())) == []

    def test_a_recorded_file_may_stay_but_not_grow(self, repo: Path) -> None:
        _write(repo, "pkg/big.py", _many_small(400))
        baseline = initial(measure(repo), limits())
        assert _file_problems(judge(measure(repo), baseline, limits())) == []

        _write(repo, "pkg/big.py", _many_small(400) + "def one_more(a):\n    return a\n")
        problems = _file_problems(judge(measure(repo), baseline, limits()))
        assert len(problems) == 1 and "grew past its recorded size: effective_loc 802 > 800" in problems[0], problems

    def test_a_file_moved_unchanged_keeps_its_record(self, repo: Path) -> None:
        _write(repo, "pkg/big.py", _many_small(400))
        baseline = initial(measure(repo), limits())
        _git(repo, "mv", "pkg/big.py", "pkg/renamed.py")
        moved = measure(repo)
        assert "pkg:file/renamed.py" in moved, "the control: the moved file is measured under its new key"
        assert _file_problems(judge(moved, baseline, limits())) == []

    def test_tighten_lowers_a_file_record_and_never_adds_one(self, repo: Path) -> None:
        _write(repo, "pkg/big.py", _many_small(400))
        baseline = initial(measure(repo), limits())
        _write(repo, "pkg/big.py", _many_small(390))
        _write(repo, "pkg/other.py", _many_small(400, prefix="g"))
        tightened = tighten(measure(repo), baseline, limits())
        files = {key: entry for key, entry in tightened.items() if entry["kind"] == "File"}
        assert [entry["effective_loc"] for entry in files.values()] == [780], files
        assert not any("other.py" in key for key in files), "tighten must never bless a new file"

    def test_a_new_kind_joins_the_baseline_without_retaking_the_others(self, repo: Path) -> None:
        # Files joined the ratchet on 2026-11-19 (RF-D3). `--init --force` would retake every record
        # and bless whatever had grown; the new kind is recorded beside the others, once.
        functions_only = {k: v for k, v in initial(measure(repo), limits()).items() if v["kind"] != "File"}
        _write(repo, "pkg/big.py", _many_small(400))
        _write(repo, "pkg/work.py", _LONG.replace("    return v0\n", "    w = 1\n    return v0\n") + _SMALL)

        joined = initial_kind(measure(repo), limits(), functions_only, "File")
        assert {k: v for k, v in joined.items() if v["kind"] != "File"} == functions_only, "the others are untouched"
        assert [v["effective_loc"] for v in joined.values() if v["kind"] == "File"] == [800]
        assert _names(judge(measure(repo), joined, limits())) == ["long_one"], "the grown function stays red"
        with pytest.raises(SystemExit, match="already records File"):
            initial_kind(measure(repo), limits(), joined, "File")


def test_tighten_moves_a_record_to_the_paid_baseline(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    open_path = repo / "tests" / BASELINE.name
    paid_path = repo / "ee" / BASELINE.name
    monkeypatch.setattr(size_ratchet, "BASELINE", open_path)
    monkeypatch.setattr(size_ratchet, "PAID_BASELINE", paid_path)
    lim = limits()
    before = initial(measure(repo), lim)
    save_baseline(before)
    assert load_baseline(open_path) == before
    assert not paid_path.exists()

    paid_path.parent.mkdir()
    _git(repo, "mv", "pkg/work.py", "ee/work.py")
    current = measure(repo)
    assert not judge(current, load_baseline(), lim)
    save_baseline(tighten(current, load_baseline(), lim))

    assert load_baseline(open_path) == {}
    paid = load_baseline(paid_path)
    assert len(paid) == 1 and next(iter(paid)).startswith("ee:")
    assert list(paid.values()) == list(before.values())
    assert load_baseline() == paid
    assert not judge(current, load_baseline(), lim)


class TestTheRepository:
    @pytest.fixture(scope="class")
    def measured(self) -> dict:
        return measure()

    def test_the_instrument_measured_the_repository(self, measured: dict) -> None:
        functions = sum(1 for item in measured.values() if item.kind == "Function")
        assert functions > 5_000, f"only {functions} functions measured — the walk lost its roots"

    def test_every_record_names_its_kind_and_its_reason(self) -> None:
        baseline = load_baseline()
        assert baseline, f"{BASELINE} is missing or empty"
        bad = [key for key, entry in baseline.items() if entry.get("kind") not in METRICS or not entry.get("reason")]
        assert not bad, f"records without a kind or a reason: {bad[:5]}"

    def test_no_function_or_class_grew_past_the_size_limits(self, measured: dict) -> None:
        problems = judge(measured, load_baseline(), limits())
        assert not problems, (
            "Past the size limits L8 uses for the quality dashboard (loc, cyclomatic complexity, "
            "parameters; class loc and methods). Split the function or class. If it genuinely cannot "
            "be split, record why: `uv run --frozen python -m tests.size_ratchet --accept KEY --reason "
            "'...'` — the reason is read in review.\n" + "\n".join(problems)
        )
