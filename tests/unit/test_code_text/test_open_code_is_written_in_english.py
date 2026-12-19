"""Open code is written in English: a Cyrillic letter stands in it only where it is data.

The rule `code-text-is-english-only-comments-docstrings-logs-errors-identifiers` and the owner's
decision that everything published is in English (OC-D11). Comments, docstrings, log and error
messages, a script's output — all English. Russian stays where it is the subject of the code: text
the product must recognise in a Russian document, a benchmark that quotes the knowledge base, a
fixture copied from it, a non-Latin input a test feeds on purpose. Each such place is a class below
with its reason; a line with a Cyrillic letter that no class holds is red, and so is a class that
holds no line.

Population: every file git lists in this tree (tracked and untracked, ignored left out), except
Markdown documents — operations documents and component READMEs answer to their own rules — binary
files, and the paid directory, whose text is judged with it rather than here.

In a Python test the line between data and text is read off the parsed source, not off the look of a
line: Cyrillic in a string the test passes to code is an input; in a docstring, a comment, an
`assert` message, a parameter's id or reason, or what the test prints, it is prose.

What this gate does NOT see: Russian written in Latin letters, and English that says the wrong thing.
A Russian input whose language plays no part in its test passes as data. A label of a
knowledge-base entry is translated with one key, letter by letter into Latin (phase, I, B, V, D, S,
M), and nothing checks that a translated label still names the entry it named.
"""

from __future__ import annotations

import ast
import io
import re
import subprocess
import tokenize
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest
from ai_council_shared.testness import is_test_path

ROOT = Path(__file__).resolve().parents[3]
CYRILLIC = re.compile(r"[Ѐ-ӿ]")
#: The directory the paid build adds beside the open tree. Its files are not open code.
PAID_DIRECTORY = "ee"


@dataclass(frozen=True)
class Line:
    path: str
    number: int
    text: str


@dataclass(frozen=True)
class DataClass:
    """Lines whose Cyrillic is data: a file pattern, an optional line pattern, and why.

    `python_input` asks the parsed source instead of a line pattern: the line must carry its Cyrillic
    only inside strings the code passes on (`python_input_lines`).
    """

    name: str
    reason: str
    file: re.Pattern[str]
    line: re.Pattern[str] | None = None
    test_code_only: bool = False
    python_input: bool = False

    def holds(self, line: Line) -> bool:
        if self.test_code_only and not is_test_path(line.path):
            return False
        if not self.file.search(line.path) or (self.line is not None and not self.line.search(line.text)):
            return False
        return not self.python_input or line.number in _python_inputs(line.path)


#: Keyword arguments whose string is a message for a person, not a value the code works on.
_PROSE_KEYWORDS = frozenset({"id", "ids", "reason"})
#: Calls whose arguments are what a test says rather than what it feeds.
_PROSE_CALLS = frozenset({"print", "fail", "skip", "xfail"})


def _cyrillic_in(node: ast.AST) -> bool:
    return any(
        isinstance(inner, ast.Constant) and isinstance(inner.value, str) and CYRILLIC.search(inner.value)
        for inner in ast.walk(node)
    )


def _lines_of(node: ast.AST) -> range:
    first = getattr(node, "lineno", 0)
    return range(first, (getattr(node, "end_lineno", None) or first) + 1)


def _call_name(call: ast.Call) -> str:
    func = call.func
    return func.id if isinstance(func, ast.Name) else func.attr if isinstance(func, ast.Attribute) else ""


def _prose_nodes(tree: ast.AST) -> list[ast.AST]:
    """Docstrings and other bare strings, `assert` messages, message keywords, printed arguments."""
    prose: list[ast.AST] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant | ast.JoinedStr):
            prose.append(node)
        elif isinstance(node, ast.Assert) and node.msg is not None:
            prose.append(node.msg)
        elif isinstance(node, ast.keyword) and node.arg in _PROSE_KEYWORDS:
            prose.append(node.value)
        elif isinstance(node, ast.Call) and _call_name(node) in _PROSE_CALLS:
            prose.extend([*node.args, *(keyword.value for keyword in node.keywords)])
    return prose


def _comment_lines(source: str) -> set[int]:
    try:
        tokens = list(tokenize.generate_tokens(io.StringIO(source).readline))
    except (tokenize.TokenError, SyntaxError):
        return set()
    return {token.start[0] for token in tokens if token.type == tokenize.COMMENT and CYRILLIC.search(token.string)}


def python_input_lines(source: str) -> frozenset[int]:
    """Lines whose Cyrillic stands only in strings the code passes on — inputs, not prose.

    A line is left out when a docstring, a bare string, an `assert` message, a message keyword
    (`_PROSE_KEYWORDS`), an argument of a printing or failing call (`_PROSE_CALLS`) or a comment on it
    carries Cyrillic, even when an input on the same line does too. Source that does not parse holds
    no input line.
    """
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return frozenset()
    strings = [node for node in ast.walk(tree) if isinstance(node, ast.Constant | ast.JoinedStr) and _cyrillic_in(node)]
    inputs = {number for node in strings for number in _lines_of(node)}
    prose = {number for node in _prose_nodes(tree) if _cyrillic_in(node) for number in _lines_of(node)}
    return frozenset(inputs - prose - _comment_lines(source))


@cache
def _python_inputs(path: str) -> frozenset[int]:
    text = _text(path)
    return python_input_lines(text) if text is not None else frozenset()


#: A Cyrillic letter inside a quoted literal on a line that is not a comment.
_QUOTED = re.compile(r"""^(?!\s*(?:#|//|/?\*)).*["'][^"']*[Ѐ-ӿ]""")
#: The same in a UI test — a quoted string or a regular expression literal — except a test's own
#: name: `describe(…)`, `it(…)` and `test(…)` say what is tested.
_UI_INPUT = re.compile(r"""^(?!\s*(?:#|//|/?\*|(?:describe|it|test)(?:\.\w+)?\()).*["'`/][^"'`/]*[Ѐ-ӿ]""")
#: Cyrillic standing inside quotes, guillemets or backticks — cited, in a comment or in code — or a
#: quote that opened on the line above and closes here. A doubled or tripled quote is no citation: the
#: opening of a docstring cites nothing.
_CITED = re.compile(
    r"""(?<!["'])["'«`](?!["'])[^"'«»`]*[Ѐ-ӿ]|[Ѐ-ӿ][^"'«»`]*(?<!["'])["'»`](?!["'])"""
)

DATA_CLASSES: tuple[DataClass, ...] = (
    DataClass(
        "benchmarks quote the knowledge base",
        "each case is an entry's text, or the question and answer markers of a session, as recorded; "
        "the knowledge base is written in Russian, and translating a case changes what it measures",
        file=re.compile(r"^packages/eval-harness/src/ai_council_eval/currency_bench/\w+\.json$"),
    ),
    DataClass(
        "the recall benchmark's cases quote a session",
        "markers and expected answers are taken from recorded sessions held in Russian; the benchmark "
        "matches them against the same sessions",
        file=re.compile(r"^scripts/recall_trigger_bench\.py$"),
        line=_QUOTED,
    ),
    DataClass(
        "fixtures copied from the knowledge base",
        "a fixture is entries and diagrams as the base stores them, so a reader is tested on real text",
        file=re.compile(r"/__fixtures__/"),
    ),
    DataClass(
        "a non-Latin input a test of the hook program feeds",
        "a multibyte character is the case under test — sizes in bytes, keys over UTF-8, names a person "
        "types",
        file=re.compile(r"^council-hooks/(?:src|tests)/"),
        line=_QUOTED,
    ),
    DataClass(
        "a smoke leg feeds Russian text on purpose",
        "the leg proves a promise about non-Latin text: a tag stored and matched as written, a question "
        "asked across languages, a file whose context must arrive whole, a name a rule's key derives from",
        file=re.compile(
            r"^scripts/internal/(?:convention-identity-leg\.sh|crosslingual-leg\.sh|knowledge-read-leg\.sh"
            r"|codex_leg\.py|qwen_leg\.py|junie_leg\.py|copilot_leg\.py|knowledge_files_leg\.py|schema-entry-leg\.sh)$"
        ),
        line=_QUOTED,
    ),
    DataClass(
        "a PII audit's Cyrillic probe",
        "the audit asks whether a fingerprint keeps Cyrillic text out; the probe is a Russian query",
        file=re.compile(r"^scripts/dev/pii_audit\.py$"),
        line=_QUOTED,
    ),
    DataClass(
        "a requirement line read in either language",
        "a tracker item closes a requirement on a «Requirements:» or «Требования:» line; the reader and "
        "its description name both spellings",
        file=re.compile(r"\.(?:py|ts|tsx)$"),
        line=re.compile(r"Требования"),
    ),
    DataClass(
        "a language named in its own language",
        "the language picker shows each language by its own name",
        file=re.compile(r"^ui/src/stores/ui-store\.ts$"),
        line=re.compile(r"'Русский'"),
    ),
    DataClass(
        "a regular expression's character class",
        "the code reads words in Russian as well as in English; the range is the alphabet, not text",
        file=re.compile(r"\.(?:py|ts|tsx|rs)$"),
        line=re.compile(r"\[[^\]]*(?:а-я|А-Я|Ѐ-ӿ)[^\]]*\]"),
    ),
    DataClass(
        "words that mark a correction in a Russian entry",
        "the detector finds a correction in entries written in Russian; the words and the headings it is "
        "measured on are cited as the base holds them",
        file=re.compile(r"^packages/shared/src/ai_council_shared/correction_placement\.py$"),
        line=_CITED,
    ),
    DataClass(
        "words that say a defect's status in a Russian title or tag",
        "the defect register refuses a status written into a title or an old status tag; the knowledge base "
        "writes them in Russian, so the words it is checked against are cited as the base holds them",
        file=re.compile(r"^services/graph-service/src/graph_service/domain/knowledge/defect_tags\.py$"),
        line=_CITED,
    ),
    DataClass(
        "the Russian spelling of a defect title's prefix",
        "defect entries in the knowledge base are titled in Russian as often as in English; the list strips "
        "the prefix in either spelling, so the Russian word is matched as the base holds it",
        file=re.compile(r"^ui/src/features/defects/lib/board\.ts$"),
        line=re.compile(r"^const DEFECT_PREFIX = /\^\(\?:Дефект\|Defect\)"),
    ),
    DataClass(
        "a refusal a model was seen to give in Russian",
        "a refusal pattern is added only from an observed refusal, and the observed text is cited beside it",
        file=re.compile(r"^services/claude-bridge/src/claude_bridge/llm_output\.py$"),
        line=_CITED,
    ),
    DataClass(
        "an entry header in the spelling older entries carry",
        "entries written before the header was English say it in Russian and stay in the base as written; "
        "the reader must still find their files",
        file=re.compile(r"^services/mcp-server/src/mcp_server/knowledge_files\.py$"),
        line=re.compile(r"Файлы\?"),
    ),
    DataClass(
        "a tracker status named in the installation's own language",
        "status names belong to whoever configured the tracker, and the case is that they are not English",
        file=re.compile(
            r"^(?:packages/shared/src/ai_council_shared/ticket_lifecycle\.py"
            r"|services/mcp-server/src/mcp_server/tools/tickets\.py"
            r"|services/ticketing-service/src/ticketing_service/adapter\.py"
            r"|services/state-service/src/state_service/migrations/versions/064_ticket_source_status_mapping\.py)$"
        ),
        line=_CITED,
    ),
    DataClass(
        "a name or question in Cyrillic the code is measured on",
        "the code transliterates, slugs, tells apart by script or carries a non-Latin name, and the "
        "Cyrillic example is the case it was measured on",
        file=re.compile(
            r"^(?:services/graph-service/src/graph_service/domain/conventions\.py"
            r"|packages/shared/src/ai_council_shared/text_script\.py"
            r"|services/council-agent/src/council_agent/mentor_supervisor\.py"
            r"|services/api-gateway/src/api_gateway/content_disposition\.py)$"
        ),
        line=_CITED,
    ),
    DataClass(
        "a test's input string",
        "tests feed the code Russian text on purpose — entries as the knowledge base holds them, file "
        "names, a model's reply, a tracker's ticket — because the people who write them write in Russian",
        file=re.compile(r"\.py$"),
        test_code_only=True,
        python_input=True,
    ),
    DataClass(
        "a test's prose cites the input it is about",
        "the test is about a Russian word, title, tag, status or reply, and its docstring or comment names that "
        "input as the code receives it",
        file=re.compile(
            r"^tests/(?:"
            r"integration/test_a_refuted_claim_is_findable_by_one_token\.py"
            r"|scale_profile\.py"
            r"|unit/api_gateway/test_a_downloaded_file_keeps_its_name_in_any_alphabet\.py"
            r"|unit/model_output_corpus\.py"
            r"|unit/test_claude_bridge/test_commit_message\.py"
            r"|unit/test_claude_bridge/test_llm_output\.py"
            r"|unit/test_claude_bridge/test_narration_between_tools_reaches_the_chat\.py"
            r"|unit/test_council_agent/test_mentor_supervisor\.py"
            r"|unit/test_council_agent/test_run_prompt\.py"
            r"|unit/test_docs/test_audit_tracker_closure_files\.py"
            r"|unit/test_graph_service/test_an_appended_correction_reports_where_it_landed\.py"
            r"|unit/test_graph_service/test_tags_are_stored_as_they_are_searched\.py"
            r"|unit/test_hooks/test_written_paths\.py"
            r"|unit/test_mcp_server/test_a_files_entry_names_its_files_by_digest\.py"
            r"|unit/test_mcp_server/test_a_long_ticket_arrives_as_a_declared_window\.py"
            r"|unit/test_mcp_server/test_a_refused_field_names_its_limit\.py"
            r"|unit/test_mcp_server/test_an_unmatched_tag_says_so\.py"
            r"|unit/test_mcp_server/test_out_of_script_titles_reach_the_reader\.py"
            r"|unit/test_orchestrator/test_session_recovery_brief\.py"
            r"|unit/test_release_gate/test_the_smoke_fails_when_the_product_is_broken\.py"
            r"|unit/test_shared/test_a_closed_ticket_is_not_automatically_a_done_one\.py"
            r"|unit/test_shared/test_a_foreign_patch_names_a_non_ascii_file\.py"
            r"|unit/test_shared/test_correction_placement\.py"
            r"|unit/test_shared/test_text_script\.py"
            r"|unit/test_shared/test_the_requirement_notation\.py"
            r")$"
        ),
        test_code_only=True,
        line=_CITED,
    ),
    DataClass(
        "a UI test's input string",
        "a component test renders the text a person sees, and that text is in the language they wrote it",
        file=re.compile(r"^ui/src/.+\.test\.tsx?$"),
        line=_UI_INPUT,
    ),
    DataClass(
        "an end-to-end test feeds the screen the text a person wrote",
        "the owner writes roadmap questions and programs in Russian, and the leg judges the screen on "
        "that text as the base stores it; translating the fixture would test a page nobody uses",
        file=re.compile(r"^ui/e2e/(?:[\w.-]+\.spec\.ts|lib/knowledge-(?:geometry-fixture|visual-fixtures)\.ts)$"),
        line=_UI_INPUT,
    ),
    DataClass(
        "a recording or corpus a test reads",
        "a recorded stream, a retrieval corpus or a fixture is data as it was captured or measured",
        file=re.compile(r"^tests/.+\.(?:json|jsonl)$"),
    ),
)

def _is_judged(path: str) -> bool:
    return not (path.endswith(".md") or path.split("/", 1)[0] == PAID_DIRECTORY)


@cache
def judged_files() -> tuple[str, ...]:
    listed = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT, capture_output=True, text=True, timeout=60, check=True,
    ).stdout.splitlines()
    return tuple(path for path in listed if _is_judged(path) and (ROOT / path).is_file())


def _text(path: str) -> str | None:
    try:
        raw = (ROOT / path).read_bytes()
    except OSError:
        return None
    if b"\0" in raw:
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def cyrillic_lines(paths: tuple[str, ...]) -> list[Line]:
    found = []
    for path in paths:
        text = _text(path)
        if text is None or not CYRILLIC.search(text):
            continue
        found.extend(
            Line(path, number, line) for number, line in enumerate(text.splitlines(), 1) if CYRILLIC.search(line)
        )
    return found


def class_of(line: Line, classes: tuple[DataClass, ...]) -> DataClass | None:
    return next((candidate for candidate in classes if candidate.holds(line)), None)


@cache
def _found() -> tuple[Line, ...]:
    return tuple(cyrillic_lines(judged_files()))


def test_every_cyrillic_line_of_open_code_is_data_with_a_reason() -> None:
    unexplained = [line for line in _found() if class_of(line, DATA_CLASSES) is None]

    assert not unexplained, (
        f"{len(unexplained)} line(s) of open code carry Cyrillic text that no data class holds. Text in "
        "code is written in English; if the Russian is data, add a class with its reason:\n"
        + "\n".join(f"  {line.path}:{line.number}: {line.text.strip()[:160]}" for line in unexplained[:200])
    )


def test_every_class_still_holds_a_line() -> None:
    used = {class_of(line, DATA_CLASSES) for line in _found()}

    idle = [c.name for c in DATA_CLASSES if c not in used]
    assert not idle, f"these classes hold no line any more — drop them: {idle}"


def test_the_walk_reaches_open_code_and_leaves_documents_alone() -> None:
    """The control: a walk that missed the sources, or read the documents, would judge the wrong set."""
    judged = set(judged_files())

    assert "services/api-gateway/src/api_gateway/main.py" in judged
    assert "proto/ai_council/authz/v1/authz.proto" in judged
    assert not any(path.endswith(".md") for path in judged)
    assert not any(path.startswith(f"{PAID_DIRECTORY}/") for path in judged)


@pytest.mark.parametrize(
    ("path", "text"),
    [
        ("services/example/src/example/module.py", "# проверяем, что запись дошла"),
        ("ui/src/components/Example.tsx", "  // ADR-041 Ф5.2: switcher"),
        ("scripts/internal/example-leg.sh", '# шаг ноги: "ждём ответа"'),
        ("council-hooks/src/example.rs", "/// Пишет строку в журнал"),
        # A file that holds data elsewhere is no licence for prose: each class reads the line too.
        ("packages/shared/src/ai_council_shared/correction_placement.py", "# проверяем маркер поправки"),
        ("services/mcp-server/src/mcp_server/knowledge_files.py", '        notes.append("файл пуст")'),
        ("services/claude-bridge/src/claude_bridge/llm_output.py", "# отказ модели распознаётся здесь"),
        ("services/graph-service/src/graph_service/domain/knowledge/defect_tags.py", "# слова статуса в заголовке"),
        ("ui/src/features/defects/lib/board.ts", "// убираем префикс Дефект"),
        # A test whose prose may cite its input still may not open a docstring in Russian.
        ("tests/unit/test_shared/test_correction_placement.py", '    """Проверяем маркер поправки."""'),
        ("ui/src/features/example/Example.test.tsx", "describe('Проверка страницы', () => {"),
        ("ui/src/features/example/Example.test.tsx", "  // проверяем фильтр"),
        # An e2e leg's fixture may hold the text it feeds; its prose may not be Russian either.
        ("ui/e2e/roadmap-decisions.spec.ts", "// проверяем, что вопрос открылся"),
    ],
)
def test_a_planted_russian_comment_is_refused(path: str, text: str) -> None:
    assert class_of(Line(path, 1, text), DATA_CLASSES) is None


@pytest.mark.parametrize(
    ("path", "text", "expected"),
    [
        ("packages/shared/src/ai_council_shared/requirements.py", 'r"(?:Требования|Requirements)"',
         "a requirement line read in either language"),
        ("ui/src/stores/ui-store.ts", "  ru: 'Русский',", "a language named in its own language"),
        ("council-hooks/src/channel.rs", '        let text = "жж";',
         "a non-Latin input a test of the hook program feeds"),
        ("scripts/internal/knowledge-read-leg.sh", '  local carried_tag="смок-тег"',
         "a smoke leg feeds Russian text on purpose"),
        ("packages/shared/src/ai_council_shared/correction_placement.py", '    "снимаю",',
         "words that mark a correction in a Russian entry"),
        ("services/graph-service/src/graph_service/domain/knowledge/defect_tags.py", '    "открыт", "в работе",',
         "words that say a defect's status in a Russian title or tag"),
        ("ui/src/features/defects/lib/board.ts", "const DEFECT_PREFIX = /^(?:Дефект|Defect)\\s*:\\s*/i",
         "the Russian spelling of a defect title's prefix"),
        ("services/mcp-server/src/mcp_server/knowledge_files.py",
         '_FILES_LINE = re.compile(r"^> (?:Files?|Файлы?): (.+)$")',
         "an entry header in the spelling older entries carry"),
        ("packages/shared/src/ai_council_shared/text_script.py", '_CYRILLIC_RE: Final = re.compile(r"[Ѐ-ӿ]")',
         "a regular expression's character class"),
        ("ui/src/features/example/Example.test.tsx", "  expect(card).toHaveTextContent('by Дмитрий')",
         "a UI test's input string"),
        ("ui/src/features/example/Example.test.tsx", "  expect(card.getByTitle(/Николай/)).toBeVisible()",
         "a UI test's input string"),
        ("ui/e2e/roadmap-decisions.spec.ts", "  '**Вопрос.** Куда положить привычки владельца?',",
         "an end-to-end test feeds the screen the text a person wrote"),
        ("tests/unit/test_shared/test_correction_placement.py", "    The heading already said «Поправка».",
         "a test's prose cites the input it is about"),
    ],
)
def test_a_line_of_data_is_held_by_its_class(path: str, text: str, expected: str) -> None:
    held = class_of(Line(path, 1, text), DATA_CLASSES)

    assert held is not None and held.name == expected


_TEST_SOURCE = '''"""Модуль."""
def test_x():
    """Докстринг теста."""
    value = f("вход")  # комментарий
    other = g("вход")
    assert value == "ответ", "сообщение"
    assert other == "ответ"
    print("вывод")
    pytest.param("вход", id="имя")
    call(message="вход", text="""
        многострочный вход
    """)
    plain = "english only"
'''


def test_a_python_test_s_inputs_are_told_from_its_prose() -> None:
    """Docstrings, comments, assert messages, ids and printed text are prose; what is passed on is input."""
    assert python_input_lines(_TEST_SOURCE) == frozenset({5, 7, 10, 11, 12})


def test_source_that_does_not_parse_holds_no_input() -> None:
    assert python_input_lines('x = "вход"\ndef (:\n') == frozenset()


def test_a_real_test_s_input_is_held_and_its_prose_is_not() -> None:
    """The control on a file of the tree: the same reader, on disk, holds an input and refuses a planted docstring."""
    path = "tests/unit/test_forge_service/test_crypto.py"
    source = (ROOT / path).read_text(encoding="utf-8")
    number = next(n for n, text in enumerate(source.splitlines(), 1) if '"пароль-Ω-emoji-🔑"' in text)
    held = class_of(Line(path, number, source.splitlines()[number - 1]), DATA_CLASSES)

    assert held is not None and held.name == "a test's input string"
    assert class_of(Line(path, 1, '"""Проверяем письмо."""'), DATA_CLASSES) is None
