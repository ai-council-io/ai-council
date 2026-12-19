"""Regression controls for the historical file lookup in the KR-13 probe."""

import json
import subprocess
from pathlib import Path

import pytest

from scripts.internal import kr13_probe as probe

PHP_ORM = "packages/analysis-plugins/src/ai_council_plugins/data_layer/php_orm.py"
DOTTED = PHP_ORM.removesuffix(".py").replace("/", ".")
SYMBOL = f"python_function/ai-council.{DOTTED}._parse_doctrine_columns"


def git(root: Path, *args: str) -> str:
    return subprocess.check_output(["git", "-C", str(root), *args], text=True, timeout=10).strip()


@pytest.fixture
def history(tmp_path: Path) -> tuple[Path, str]:
    git(tmp_path, "init", "-q")
    file = tmp_path / PHP_ORM
    file.parent.mkdir(parents=True)
    file.write_text("def _parse_doctrine_columns(): pass\nclass Owner:\n    def run(self): pass\n")
    git(tmp_path, "add", ".")
    git(
        tmp_path,
        "-c",
        "user.name=Test",
        "-c",
        "user.email=test@example.com",
        "-c",
        "commit.gpgsign=false",
        "-c",
        "core.hooksPath=/dev/null",
        "commit",
        "-qm",
        "Old code",
    )
    sha = git(tmp_path, "rev-parse", "HEAD")
    file.unlink()
    return tmp_path, sha


@pytest.mark.parametrize(
    ("extra", "unanchored", "expected"),
    [
        ([], 0, "inside"),
        (["domain/search.py", "ui/src/components/ui/scroll-area.tsx"], 2, "outside, counted"),
        (["domain/search.py"], 0, "outside, NOT counted"),
    ],
)
def test_a_deleted_symbol_still_covers_its_historical_file(history, extra, unanchored, expected):
    root, sha = history
    row = {
        "answer": json.dumps(
            {"grounds": [{"source": "code", "ref": path, "file": path, "line": 1} for path in [PHP_ORM, *extra]]}
        ),
        "checked": json.dumps({SYMBOL: "fingerprint"}),
        "sha": sha,
        "unanchored": unanchored,
        "fqn": "claim-review/control",
    }

    counts = probe.Counts()
    counts.add(row, probe.recorded_check(row), {}, root)

    assert counts.after == {expected: 1}
    assert counts.missing == {SYMBOL}
    assert counts.missing_rows == 1


def test_methods_recover_the_module_and_unsupported_identities_are_unplaced(history):
    root, sha = history
    method = f"python_function/ai-council.{DOTTED}.Owner.run"
    unknown = "typescript_function/ai-council.ui.src.unknown"
    direct = "file/ai-council/ui/src/App.tsx"
    legacy_file = "file/legacy.txt"
    check = probe.Check(frozenset({method, unknown, direct, legacy_file}), sha)

    held, missing, unresolved = probe.checked_files(check, {}, root)

    assert held == {PHP_ORM, "ui/src/App.tsx", "legacy.txt"}
    assert missing == {method, unknown}
    assert unresolved == {unknown}
    assert probe.after_bucket([PHP_ORM], held, unresolved, 0) == probe.UNPLACED
