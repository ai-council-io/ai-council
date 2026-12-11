"""A directory name is turned into a task id in ONE module, and this gate says so.

Production, 2026-09-14: three listings in `dispatcher.py` each cut the `task-` prefix
themselves, and all three read a task's private home (`task-<id>.claude`, a SIBLING of the
stand — ADR-084) as a stand whose id is `<id>.claude`. The orphan sweep then asked Council about
that, state-service refused the malformed UUID 2344 times, the answer failed 586 times, and
since an unanswered question reclaims nothing, **no orphan stand on that VM had been reclaimed
for three days**.

Fixing the three sites does not stop the fourth. The rule that does is: PARSING a directory name
belongs to `work_dir_layout`, so a new listing inherits the home's existence without its author
having to know the home exists.

## What this gate does NOT govern, and why

COMPOSING a path — `work_dir / f"task-{task_id}"` — is left alone. Twenty-four call sites do it
from an id that has already been validated, and for them the string is an output, not an input:
spelling it produces the right directory. The defect class is one-directional, and so is the
rule. (Composition would still be better read from one place; that is tidiness, and this file is
not the lever for it — `work_dir_layout.stand_path` exists for whoever picks it up.)
"""

from __future__ import annotations

import ast
import io
import re
import tokenize
from pathlib import Path

_AGENT_SRC = Path(__file__).resolve().parents[3] / "services/council-agent/src/council_agent"

#: The module allowed to turn a name into an id.
_PARSER = "work_dir_layout.py"

#: Shapes that read a directory NAME rather than compose one: a prefix test, and the slice that
#: cuts the prefix off. Both appear in the production listings that caused the incident.
_PARSE_SHAPES = re.compile(
    r"""startswith\(\s*["']task-["']|"""
    r"""startswith\(\s*\w*STAND_PREFIX|"""
    r"""len\(\s*["']task-["']\s*\)|"""
    r"""len\(\s*\w*STAND_PREFIX\s*\)""",
)


def _sources() -> list[Path]:
    return sorted(
        path for path in _AGENT_SRC.rglob("*.py") if path.name != _PARSER
    )


def _code_lines(path: Path) -> list[tuple[int, str]]:
    """The file's lines with COMMENTS and DOCSTRINGS blanked out.

    Prose is not code, and this gate found that out about itself: the first run flagged the
    sentence explaining the defect in `dispatcher.py`'s own docstring. String LITERALS are left
    alone — `startswith("task-")` is exactly what is being looked for, so blanking them would
    blind the gate to the thing it exists to see.
    """
    source = path.read_text()
    lines = source.splitlines()
    spans: list[tuple[int, int, int, int]] = []
    try:
        for token in tokenize.generate_tokens(io.StringIO(source).readline):
            if token.type == tokenize.COMMENT:
                spans.append((*token.start, *token.end))
        for node in ast.walk(ast.parse(source)):
            body = getattr(node, "body", None)
            statements = body if isinstance(body, list) else []
            for statement in statements:
                if (
                    isinstance(statement, ast.Expr)
                    and isinstance(statement.value, ast.Constant)
                    and isinstance(statement.value.value, str)
                    and statement.end_lineno is not None
                    and statement.end_col_offset is not None
                ):
                    spans.append((
                        statement.lineno, statement.col_offset,
                        statement.end_lineno, statement.end_col_offset,
                    ))
    except (SyntaxError, tokenize.TokenError):  # pragma: no cover — a file we cannot read
        return list(enumerate(lines, start=1))

    for start_line, start_col, end_line, end_col in spans:
        for number in range(start_line, end_line + 1):
            line = lines[number - 1]
            first = start_col if number == start_line else 0
            last = end_col if number == end_line else len(line)
            lines[number - 1] = line[:first] + " " * (last - first) + line[last:]
    return list(enumerate(lines, start=1))


def test_the_walk_finds_the_agent() -> None:
    """A gate that scans nothing passes. The floor sits under the module count measured when
    this file was written (37) with room for the surface to shrink."""
    assert _AGENT_SRC.is_dir(), _AGENT_SRC
    assert len(_sources()) >= 25, [path.name for path in _sources()]


def test_the_shapes_are_recognised_where_they_were_measured() -> None:
    """The known-answer control: the gate must match the lines production actually ran, or its
    silence over the tree means nothing."""
    for line in (
        '        if not entry.name.startswith(_STAND_PREFIX):',
        '        candidates.append(entry.name[len(_STAND_PREFIX):])',
        '            if not entry.is_dir() or not entry.name.startswith("task-"):',
        '            task_id = entry.name[len("task-"):]',
    ):
        assert _PARSE_SHAPES.search(line), line


def test_prose_about_the_defect_is_not_the_defect(tmp_path: Path) -> None:
    """The instrument's control, in both directions on one planted sample.

    This gate's first run flagged the sentence in `dispatcher.py`'s docstring that EXPLAINS the
    incident — an instrument that cannot tell code from the prose describing it answers a
    neighbouring question. The other direction matters just as much: blanking string literals
    as well would have blinded it to the only shape it is looking for."""
    sample = tmp_path / "sample.py"
    sample.write_text(
        '"""A docstring naming the shapes: startswith("task-") and len("task-").\n'
        '\n'
        'Prose, not code.\n'
        '"""\n'
        '# A comment naming them too: startswith("task-")\n'
        'def reads_a_name(name: str) -> bool:\n'
        '    return name.startswith("task-")\n',
    )

    flagged = [number for number, line in _code_lines(sample) if _PARSE_SHAPES.search(line)]

    assert flagged == [7], (
        "expected only the `return` line — prose must be blanked and code must not be",
        [(number, line) for number, line in _code_lines(sample)],
    )


def test_no_other_module_parses_a_task_directory_name() -> None:
    offenders: list[str] = []
    for path in _sources():
        for number, line in _code_lines(path):
            if _PARSE_SHAPES.search(line):
                offenders.append(f"{path.relative_to(_AGENT_SRC)}:{number}: {line.strip()}")

    assert not offenders, (
        "these read a directory name into a task id outside work_dir_layout — a task's HOME is "
        "a sibling whose name starts with the stand's, so a prefix test yields an id Council "
        "cannot answer about:\n" + "\n".join(offenders)
    )
