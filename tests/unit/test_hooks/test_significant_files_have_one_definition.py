"""Which changed files a hook treats as significant is decided in ONE place.

Three hooks once each carried their own include-list of extensions, so a PHP or Go project never
fired the Stop checkpoint, while `config.json` shipped an `exclude_patterns` key that nothing read.
The definition is now the hook program's `git::changed_files`: a changed file is significant unless
the exclude pattern matches it, and the pattern is `AI_COUNCIL_EXCLUDE`, else `exclude_patterns` of
`config.json`, else the program's `DEFAULT_EXCLUDE`.

Driven through the real program — `council-hooks doc-reminder`, which reminds the agent exactly when
the session's tree holds a significant change — beside a copy of the hook package whose
`config.json` the test writes, so the rule is executed rather than restated in Python.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import uuid
from pathlib import Path

import pytest

from tests.council_hooks_program import program_beside
from tests.hook_invocation_gate import hook_isolation_env

ROOT = Path(__file__).resolve().parents[3]
HOOKS = ROOT / "scripts" / "hooks" / "ai-council-conventions"
CONFIG_RS = ROOT / "council-hooks" / "src" / "config.rs"
PROGRAM_SOURCE = ROOT / "council-hooks" / "src"
REMINDER = "store_knowledge"


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)  # noqa: S603, S607


def _repo(tmp_path: Path, changed: str | None) -> Path:
    """A repo with a PHP file and a vendored JS file committed; `changed` is then rewritten.

    Neither extension is on any include-list a hook once carried, so a list answers "nothing
    significant" for `index.php` where the exclude rule answers "index.php".
    """
    r = tmp_path / "repo"
    r.mkdir()
    _git(r, "init", "-q")
    _git(r, "config", "user.email", "t@t")
    _git(r, "config", "user.name", "t")
    (r / "index.php").write_text("<?php echo 1;\n")
    (r / "node_modules").mkdir()
    (r / "node_modules" / "x.js").write_text("1\n")
    _git(r, "add", "-f", ".")
    _git(r, "commit", "-qm", "init")
    if changed is not None:
        (r / changed).write_text("2\n")
    return r


def _package(tmp_path: Path, **overrides: object) -> Path:
    """A copy of the hook package whose config.json carries the given keys."""
    copy = tmp_path / "ai-council-conventions"
    shutil.copytree(HOOKS, copy, ignore=shutil.ignore_patterns("__pycache__"))
    config = json.loads((copy / "config.json").read_text())
    config.update(overrides)
    (copy / "config.json").write_text(json.dumps(config))
    return copy


def _reminded(tmp_path: Path, project: Path, **env: str) -> bool:
    """Does the program remind the agent on a prompt in `project`? A fresh session each time, so
    the reminder's ten-minute quiet never decides."""
    package = tmp_path / "ai-council-conventions"
    if not package.exists():
        _package(tmp_path)
    home = tmp_path / "home"
    home.mkdir(exist_ok=True)
    payload = {"session_id": f"s-{uuid.uuid4()}", "hook_event_name": "UserPromptSubmit", "prompt": "go"}
    done = subprocess.run(  # noqa: S603 — the program built from this tree
        [str(program_beside(package)), "--agent", "claude-code", "doc-reminder"],
        input=json.dumps(payload), capture_output=True, text=True, check=False, timeout=60,
        env={
            "PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(home),
            **hook_isolation_env(),
            "AI_COUNCIL_HOOKS_ROOT": str(tmp_path / "hooks-root"),
            "CLAUDE_PROJECT_DIR": str(project),
            "GIT_CEILING_DIRECTORIES": str(tmp_path),
            **env,
        },
    )
    assert done.returncode == 0, done.stderr
    return REMINDER in done.stdout


def test_a_php_change_is_significant(tmp_path: Path) -> None:
    assert _reminded(tmp_path, _repo(tmp_path, "index.php"))


def test_a_vendored_change_is_not(tmp_path: Path) -> None:
    assert not _reminded(tmp_path, _repo(tmp_path, "node_modules/x.js"))


@pytest.mark.parametrize(("changed", "reminded"), [("index.php", False), ("node_modules/x.js", True)])
def test_the_exclude_pattern_is_read_from_config_json(tmp_path: Path, changed: str, reminded: bool) -> None:
    """With `\\.php$` as the pattern the PHP file stops counting and the vendored one starts — the
    second row is the control that the program read the file at all."""
    _package(tmp_path, exclude_patterns=r"\.php$")
    assert _reminded(tmp_path, _repo(tmp_path, changed)) is reminded


def test_the_env_override_beats_config(tmp_path: Path) -> None:
    _package(tmp_path, exclude_patterns=r"\.php$")
    assert _reminded(tmp_path, _repo(tmp_path, "index.php"), AI_COUNCIL_EXCLUDE="node_modules")


def test_a_file_the_session_created_is_significant(tmp_path: Path) -> None:
    """A file an agent creates is untracked, and `git diff HEAD` never names it — the turn most in
    need of the checklist was the one that went without it (HK-7.46)."""
    repo = _repo(tmp_path, None)
    (repo / "created.php").write_text("<?php echo 2;\n")
    assert _reminded(tmp_path, repo)


def test_a_screenshot_the_session_dropped_is_not(tmp_path: Path) -> None:
    """The other side of the same rule: a binary file is not work a checklist can check."""
    repo = _repo(tmp_path, None)
    (repo / "screenshot.png").write_bytes(b"\x89PNG\r\n\x1a\n\x00\x00\x00\r")
    assert not _reminded(tmp_path, repo)


def test_a_directory_that_is_not_a_repo_counts_nothing(tmp_path: Path) -> None:
    plain = tmp_path / "plain"
    plain.mkdir()
    (plain / "index.php").write_text("<?php\n")
    assert not _reminded(tmp_path, plain)


def test_the_packaged_default_and_the_program_s_fallback_agree() -> None:
    """Two copies of one regex — `config.json` and the program's `DEFAULT_EXCLUDE` — under one gate:
    they must not drift, or the same file is significant on one machine and not on another."""
    found = re.findall(r'^pub const DEFAULT_EXCLUDE: &str = r"([^"]*)";$', CONFIG_RS.read_text(encoding="utf-8"),
                       re.MULTILINE)
    assert len(found) == 1, "config.rs must declare DEFAULT_EXCLUDE exactly once, where this test reads it"
    packaged = json.loads((HOOKS / "config.json").read_text())["exclude_patterns"]
    assert found[0] == packaged


def test_no_program_module_restates_the_exclude_regex() -> None:
    """The other half of the same class: the exclude regex written out again as a literal."""
    offenders = [
        f"{path.relative_to(ROOT)}:{n}"
        for path in sorted(PROGRAM_SOURCE.rglob("*.rs"))
        if path != CONFIG_RS
        for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1)
        if "node_modules|" in line and not line.lstrip().startswith("//")
    ]
    assert "node_modules|" in CONFIG_RS.read_text(encoding="utf-8"), "control: the literal is where it belongs"
    assert not offenders, "\n".join(offenders)
