"""The text a person reads calls the product "AI Council", never a bare "Council".

The owner's decision OC-D9: the product is called AI Council everywhere. Identifiers, service,
package, image and variable names are not renamed (`AI_COUNCIL_*`, `council-agent`, `COUNCIL_HOST`
stay as they are) — only what a person reads: the UI's own strings and JSX text, and the operations
documents under `docs/`. A bare "Council" that is not the product's name in prose — words another
program writes that the UI matches — is a class below with its reason; a bare "Council" no class
holds is red, and so is a class that holds no line.

Population: every file git lists in this tree (tracked and untracked, ignored left out) that is
either a TypeScript source of `ui/src` outside its tests or a Markdown document under `docs/`.

In a TypeScript source the comments are taken out before the words are judged, by a small lexer
that keeps strings, template literals and JSX text in place: a comment is read by a developer, not
shown to a person. In a Markdown document everything is judged except inline code spans, which
quote identifiers and commands.

What this gate does NOT see: text the UI shows from a server's answer (an error body a service
wrote), the output of the hook program and the install scripts, and the paid UI and documents,
which are judged with the paid directory. The lexer does not parse regular expressions or JSX: an
apostrophe in JSX text opens a "string" that ends at the line's end, and `//` in JSX text (a bare
URL) is read as a comment, so the rest of that line goes unjudged — a miss, never a false alarm.
"""

from __future__ import annotations

import re
import subprocess
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest
from ai_council_shared.testness import is_test_path

ROOT = Path(__file__).resolve().parents[3]

# "Council" as a word in any of its three cases (a lowercase caption is shown in capitals by CSS),
# not a part of `CouncilAgentService`, `COUNCIL_HOST`, `council-agent`, `X-AI-Council-Run-Kind`,
# `council.example.com` or a path.
_BARE_WORD = re.compile(r"(?<![\w\-./@])(?:Council|council|COUNCIL)(?![\w-]|[./]\w)")
# What may stand between "AI" and "Council": spaces, a line break, a JSX `{' '}`, a no-break space.
_NAMED_IN_FULL = re.compile(r"(?:AI|ai)(?:\s|&nbsp;|\\u00a0|\{\s*['\"] ['\"]\s*\})*$")
_INLINE_CODE = re.compile(r"`[^`\n]*`")


@dataclass(frozen=True)
class Line:
    path: str
    number: int
    text: str


@dataclass(frozen=True)
class DataClass:
    """Bare "Council" that is data, not the product's name in a sentence a person reads."""

    name: str
    reason: str
    file: re.Pattern[str]
    line: re.Pattern[str]

    def holds(self, line: Line) -> bool:
        return bool(self.file.search(line.path) and self.line.search(line.text))


DATA_CLASSES: tuple[DataClass, ...] = (
    DataClass(
        "words the hook program's install report writes",
        "the UI matches the reason line a computer's hook program sent (council-hooks "
        "src/install/run/report.rs); installs already out in the field keep sending these words",
        file=re.compile(r"^ui/src/features/machines/lib/standing\.ts$"),
        line=re.compile(r"said === 'Council leaves it out'"),
    ),
    DataClass(
        "a database user a command names",
        "`council` is the PostgreSQL role the stack creates (infrastructure/postgres); renaming it is "
        "a migration of every installation, not a change of text",
        file=re.compile(r"^docs/setup-guide\.md$"),
        line=re.compile(r"psql -U council .*ALTER USER council "),
    ),
    DataClass(
        "a document quotes a message the orchestrator writes",
        "an operator searches the journal and the UI for these exact words; the orchestrator writes "
        "them (orchestrator_service/workflows/out_of_band.py), so the quote keeps its spelling",
        file=re.compile(r"^docs/agent-job-worker-deploy\.md$"),
        line=re.compile(r"start it on the Council host|^\s*on the Council host\"\."),
    ),
)


def code_without_comments(source: str) -> str:
    """The source with every comment blanked to spaces; strings, JSX text and line breaks kept.

    Template literals are followed into their `${...}` expressions, so a comment inside one is
    blanked and a string inside one is kept.
    """
    out = list(source)
    i, n = 0, len(source)
    # Each entry is the brace depth at which a template literal's `${` was opened.
    templates: list[int] = []
    depth = 0

    def blank(start: int, end: int) -> None:
        for k in range(start, end):
            if out[k] != "\n":
                out[k] = " "

    def skip_template(start: int) -> int:
        """From inside a template literal's text, return where its text ends (`` ` `` or `${`)."""
        k = start
        while k < n:
            if source[k] == "\\":
                k += 2
            elif source[k] == "`" or source.startswith("${", k):
                return k
            else:
                k += 1
        return n

    def resume_template(start: int) -> int:
        k = skip_template(start)
        if k < n and source[k] == "`":
            return k + 1
        if k < n:
            templates.append(depth)
            return k + 2
        return n

    while i < n:
        c = source[i]
        if source.startswith("//", i):
            end = source.find("\n", i)
            end = n if end == -1 else end
            blank(i, end)
            i = end
        elif source.startswith("/*", i):
            end = source.find("*/", i + 2)
            end = n if end == -1 else end + 2
            blank(i, end)
            i = end
        elif c in "'\"":
            k = i + 1
            while k < n and source[k] not in (c, "\n"):
                k += 2 if source[k] == "\\" else 1
            i = k + 1
        elif c == "`":
            i = resume_template(i + 1)
        elif c == "{":
            depth += 1
            i += 1
        elif c == "}":
            if templates and templates[-1] == depth:
                templates.pop()
                i = resume_template(i + 1)
            else:
                depth -= 1
                i += 1
        else:
            i += 1
    return "".join(out)


def _judged_text(path: str, source: str) -> str:
    if path.endswith(".md"):
        return _INLINE_CODE.sub(lambda m: " " * len(m.group()), source)
    return code_without_comments(source)


def _judged_before(judged: str, end: int) -> str:
    """What stands before a match, near enough to hold the "AI" that names the product in full."""
    return judged[max(0, end - 40) : end]


def bare_names(path: str, source: str) -> list[Line]:
    """Every line where the product is named "Council" without "AI" before it."""
    judged = _judged_text(path, source)
    lines = source.splitlines()
    found: dict[int, Line] = {}
    for match in _BARE_WORD.finditer(judged):
        if _NAMED_IN_FULL.search(_judged_before(judged, match.start())):
            continue
        number = judged.count("\n", 0, match.start()) + 1
        found.setdefault(number, Line(path, number, lines[number - 1]))
    return list(found.values())


def _is_judged(path: str) -> bool:
    if path.startswith("docs/") and path.endswith(".md"):
        return True
    return path.startswith("ui/src/") and path.endswith((".ts", ".tsx")) and not is_test_path(path)


@cache
def judged_files() -> tuple[str, ...]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    ).stdout.splitlines()
    return tuple(path for path in listed if _is_judged(path) and (ROOT / path).is_file())


def class_of(line: Line) -> DataClass | None:
    return next((candidate for candidate in DATA_CLASSES if candidate.holds(line)), None)


@cache
def _found() -> tuple[Line, ...]:
    return tuple(
        line for path in judged_files() for line in bare_names(path, (ROOT / path).read_text(encoding="utf-8"))
    )


def test_every_text_a_person_reads_names_the_product_ai_council() -> None:
    unexplained = [line for line in _found() if class_of(line) is None]

    assert not unexplained, (
        f"{len(unexplained)} line(s) a person reads name the product a bare 'Council'. The product is "
        "'AI Council' (OC-D9); if the word is data another program wrote, add a class with its reason:\n"
        + "\n".join(f"  {line.path}:{line.number}: {line.text.strip()[:160]}" for line in unexplained[:300])
    )


def test_every_class_still_holds_a_line() -> None:
    used = {class_of(line) for line in _found()}

    idle = [c.name for c in DATA_CLASSES if c not in used]
    assert not idle, f"these classes hold no line any more — drop them: {idle}"


def test_the_walk_reaches_the_ui_and_the_documents_and_leaves_tests_alone() -> None:
    """The control: a walk that missed the sources, or read the tests, would judge the wrong set."""
    judged = set(judged_files())

    assert "ui/src/features/profile/components/ProfilePage.tsx" in judged
    assert "docs/setup-guide.md" in judged
    assert not any(is_test_path(path) for path in judged)
    assert not any(path.startswith("ee/") for path in judged)


@pytest.mark.parametrize(
    "source",
    [
        '<p className="font-medium">Council has no record of this run any more</p>',
        "  return 'Council did not start a review'",
        "const label = `Lost track: ${reason}. The pass goes on in Council`",
        '<span title="Comes with the Council release">x</span>',
        # Apostrophe JSX text must not hide what follows it on the next line.
        "<p>It doesn't fit</p>\n<p>Council answered</p>",
        "x = `${a /* note */} Council's tools`",
        # A caption written in lower case and shown in capitals.
        '<p className="uppercase">council · developer · vms</p>',
        "<span>none through council</span>",
        "{recorded ? 'recorded' : 'not recorded in council'}",
    ],
)
def test_a_planted_bare_name_is_refused(source: str) -> None:
    assert bare_names("ui/src/features/example/Example.tsx", source)


@pytest.mark.parametrize(
    "source",
    [
        "// Council's hooks were installed here",
        "/** The computers Council's hooks were installed on. */",
        "{/* Council records the installation */}",
        "<p>Ask AI Council</p>",
        "<p>installs into the agents and connects them to this AI\n          Council under this key</p>",
        "<p>Ask AI{' '}\nCouncil</p>",
        "headers['X-AI-Council-Run-Kind']",
        "const COUNCIL_NOTICE = 'x'; type CouncilAgent = string",
        "const url = `${origin}/x` // Council allocates the port",
        "<p>ai council · git · forges</p>",
        "const unit = 'council-agent'; const pkg = 'ai-council'; const host = 'council.example.com'",
        "fetch('/agent/council/manifest.json')",
    ],
)
def test_a_comment_an_identifier_and_the_full_name_are_left_alone(source: str) -> None:
    assert bare_names("ui/src/features/example/Example.tsx", source) == []


def test_a_document_is_judged_outside_its_inline_code() -> None:
    text = "Run `Council` here.\nCouncil connects to the forge.\nAI Council is up.\n"

    assert [line.number for line in bare_names("docs/example.md", text)] == [2]


def test_the_data_class_holds_the_hook_program_s_words_and_nothing_beside_them() -> None:
    held = Line("ui/src/features/machines/lib/standing.ts", 1, "  if (said === 'Council leaves it out') return x")
    prose = Line("ui/src/features/machines/lib/standing.ts", 1, "  return `Only Council's tools work in ${name}.`")

    assert class_of(held) is not None
    assert class_of(prose) is None
