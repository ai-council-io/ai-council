"""The body `store_knowledge_files` writes is the body the raw-data entries of 2026-11-12 were typed as.

Eight entries were moved by hand that day with a throwaway assembler, and their hashes matched what was
typed (knowledge/note/75d0195a2980492e8a8da414fde8c949). That assembler is kept below as the oracle,
verbatim except that its words are in English, as the product now writes them (2026-11-30): the server's
renderer is run on the same files on disk and must produce the same text, character for character —
two independent writings of one format, so a drift in either shows.

Three departures are deliberate, and each has its own test rather than an exception inside the oracle
comparison:
- a path that appears in two parts (whole and as a diff) is listed once in the header line, where the
  oracle listed it twice (the owner asked for this);
- a range of lines is cut at "\\n" only. The oracle used `str.splitlines`, which also cuts at a form
  feed, a vertical tab and the Unicode separators — not what an editor or `sed -n` calls a line;
- a diff of two identical files says so, where the oracle printed an empty block and nothing else.

WHAT TURNS THESE RED, each seen on a copy: the fence blind to a run of three backticks; a fence no
longer than the longest run; the newline note checked on the whole file instead of the cut; the
control-byte note in order of appearance; the duplicate path kept; a form feed treated as a line break.
"""
from __future__ import annotations

import difflib
import hashlib
import os
import re
from pathlib import Path
from typing import Any

import pytest
from mcp_server.knowledge_files import EntryHead, FilePart, ReadFile, RenderRefusedError, render_entry

# ---------------------------------------------------------------------------------------------------
# The oracle: the assembler of 2026-11-12 from the task note, unchanged except that `full` and `sha`,
# which it took from its surroundings, are defined here the way it used them, and that the words it
# printed in Russian are printed in English.
# ---------------------------------------------------------------------------------------------------

LANG = {".json": "json", ".jsonl": "json", ".md": "markdown", ".py": "python", ".sh": "bash", ".java": "java",
        ".patch": "diff", ".diff": "diff", ".log": "text", ".txt": "text", ".out": "text", ".err": "text",
        ".env": "text", ".rc": "text", ".started": "text"}
CTRL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def full(path):  # noqa: ANN001, ANN201
    return os.path.abspath(os.path.expanduser(path))


def sha(path):  # noqa: ANN001, ANN201
    return hashlib.sha256(open(full(path), "rb").read()).hexdigest()  # noqa: PTH123, SIM115


def shown(path):  # noqa: ANN001, ANN201
    p = full(path); home = os.path.expanduser("~/")  # noqa: E702
    return "~/" + p[len(home):] if p.startswith(home) else p


def short(h):  # noqa: ANN001, ANN201
    return f"{h[:8]}…{h[-8:]}"


def fence_for(text):  # noqa: ANN001, ANN201
    runs = [len(m.group(0)) for m in re.finditer(r"`{3,}", text)]
    return "`" * max(3, (max(runs) + 1) if runs else 3)


def block(lang, text):  # noqa: ANN001, ANN201
    f = fence_for(text)
    body = text if text.endswith("\n") or text == "" else text + "\n"
    return f"{f}{lang}\n{body}{f}\n"


def render_file(item):  # noqa: ANN001, ANN201, C901
    mode = item.get("mode", "raw"); path = item["path"]  # noqa: E702
    raw = open(full(path), "rb").read(); text = raw.decode("utf-8"); notes = []  # noqa: E702, PTH123, SIM115
    if item.get("lines"):
        first, last = item["lines"]; all_lines = text.splitlines(keepends=True)  # noqa: E702
        last = last or len(all_lines); text = "".join(all_lines[first - 1:last]); raw = text.encode()  # noqa: E702
        notes.append(f"lines {first}–{last} of {len(all_lines)}" + (f", {item['what']}" if item.get("what") else "")
                     + f"; sha256 of the whole file {short(sha(path))}")
    if mode == "diff":
        base = item["against"]; old = open(full(base), "rb").read().decode("utf-8")  # noqa: E702, PTH123, SIM115
        lines = list(difflib.unified_diff(old.splitlines(keepends=True), text.splitlines(keepends=True),
                                          fromfile=shown(base), tofile=shown(path), n=3))
        diff_text = "".join(ln if ln.endswith("\n") else ln + "\n\\ No newline at end of file\n" for ln in lines)
        head = (f"File `{shown(path)}` — as a diff against `{shown(base)}` (unified diff; `patch` restores the file "
                f"from it; sha256 of the file {short(sha(path))}):\n\n")
        return head + block("diff", diff_text)
    if raw and not raw.endswith(b"\n"):
        notes.append("no newline at end of file")
    if mode == "escaped" or CTRL.search(text):
        found = sorted({f"\\x{ord(c):02x}" for c in CTRL.findall(text)})
        text = CTRL.sub(lambda m: f"\\x{ord(m.group(0)):02x}", text)
        notes.append("control bytes written as " + ", ".join(f"`{x}`" for x in found))
    if raw == b"":
        notes.append("the file is empty")
    lang = item.get("lang") or LANG.get(os.path.splitext(path)[1], "text")  # noqa: PTH122
    note = f" ({'; '.join(notes)})" if notes else ""
    return f"File `{shown(path)}`{note}:\n\n" + block(lang, text)


def oracle_entry(e):  # noqa: ANN001, ANN201
    listed = "; ".join(f"`{shown(f['path'])}` (sha256 {short(sha(f['path']))})" for f in e["files"])
    header = f"> **{e['lead']}** {e['about']}\n>\n> Files: {listed}.\n"
    if e.get("also"):
        header += f">\n> {e['also']}\n"
    header += f">\n> Analysis: {e['refs']}.\n\n---\n\n"
    return header + "\n---\n\n".join(render_file(f) for f in e["files"])


# ---------------------------------------------------------------------------------------------------
# The renderer under test, fed what the bridge would send for the same files.
# ---------------------------------------------------------------------------------------------------

LEAD = "Сырые данные замера keycloak, перенесены с диска без правок 2026-11-12."
ABOUT = "Замеры задач 5–7 серии `B3-20261030-r3`."
REFS = "`knowledge/note/fb3c3e2d657146efa21cdf0b5dad557e` (статья замера B-r3)"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home directory of its own, so `~/…` is printed the way it is on the agent's machine."""
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "bench").mkdir()
    return tmp_path


def _write(home: Path, name: str, data: bytes) -> str:
    path = home / "bench" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return str(path)


def _read(*paths: str) -> dict[str, ReadFile]:
    """What the bridge sends per path: the path as a person reads it, the text, the digest of the bytes."""
    return {p: ReadFile(shown=shown(p), text=Path(p).read_bytes().decode("utf-8"), sha256=sha(p)) for p in paths}


def _ours(entry: dict[str, object]) -> str:
    files = entry["files"]
    assert isinstance(files, list)
    parts = [
        FilePart(
            path=f["path"], mode=f.get("mode", "raw"), against=f.get("against", ""),
            lines=tuple(f["lines"]) if f.get("lines") else None, what=f.get("what", ""), lang=f.get("lang", ""),
        )
        for f in files
    ]
    paths = [p for f in files for p in (f["path"], f.get("against")) if p]
    head = EntryHead(lead=str(entry["lead"]), about=str(entry["about"]), refs=str(entry["refs"]),
                     also=str(entry.get("also", "")))
    return render_entry(head, parts, _read(*paths))


def _entry(*files: dict[str, Any], also: str = "") -> dict[str, object]:
    return {"lead": LEAD, "about": ABOUT, "refs": REFS, "also": also, "files": list(files)}


class TestTheBodyIsTheOneTheOracleWrites:
    def test_cyrillic_json_and_a_text_file(self, home: Path) -> None:
        a = _write(home, "B3-r3-gnap.json", '{\n "цена": 112.88,\n "задача": "gnap"\n}\n'.encode())
        b = _write(home, "B3-r3-gnap.txt", "строка 1\nстрока 2\n".encode())
        entry = _entry({"path": a}, {"path": b}, also="Пустые `.err` не перенесены.")

        assert _ours(entry) == oracle_entry(entry)

    def test_a_file_without_a_final_newline(self, home: Path) -> None:
        a = _write(home, "mech.json", b'{"files_changed": 46}')

        assert _ours(_entry({"path": a})) == oracle_entry(_entry({"path": a}))

    def test_backtick_runs_inside_the_file_lengthen_the_fence(self, home: Path) -> None:
        a = _write(home, "notes.md", b"```python\nx = 1\n```\n\n````\nfour\n````\n`` two ``\n")

        assert _ours(_entry({"path": a})) == oracle_entry(_entry({"path": a}))

    def test_a_fence_of_three_inside_needs_a_fence_of_four_outside(self, home: Path) -> None:
        a = _write(home, "answers.md", b"```\ncode\n```\n")

        rendered = _ours(_entry({"path": a}))

        assert rendered == oracle_entry(_entry({"path": a}))
        assert "````markdown\n```\ncode\n```\n````\n" in rendered

    def test_control_bytes_are_written_as_escapes_and_named(self, home: Path) -> None:
        a = _write(home, "run.log", b"\x1b[31mred\x1b[0m\x01 tail\r\nnext\n")

        assert _ours(_entry({"path": a})) == oracle_entry(_entry({"path": a}))

    def test_an_empty_file(self, home: Path) -> None:
        a = _write(home, "stage.err", b"")

        assert _ours(_entry({"path": a})) == oracle_entry(_entry({"path": a}))

    @pytest.mark.parametrize(("lines", "what"), [((2, 3), "раздел «Исправления»"), ((3, 0), ""), ((1, 1), "")])
    def test_a_range_of_lines(self, home: Path, lines: tuple[int, int], what: str) -> None:
        a = _write(home, "requirements.md", "# Заголовок\nвторая\nтретья\nчетвёртая".encode())
        item: dict[str, object] = {"path": a, "lines": list(lines)}
        if what:
            item["what"] = what

        assert _ours(_entry(item)) == oracle_entry(_entry(item))

    @pytest.mark.parametrize(
        ("old", "new"),
        [(b"a\nb\nc\n", b"a\nB\nc\nd\n"), (b"a\nb\n", b"a\nb\nc"), (b"a\nb", b"a\nc\n")],
        ids=["both-end-in-newline", "new-has-none", "old-has-none"],
    )
    def test_a_file_shown_as_its_difference_from_another(self, home: Path, old: bytes, new: bytes) -> None:
        base = _write(home, "before/Test.java", old)
        path = _write(home, "after/Test.java", new)
        item = {"path": path, "mode": "diff", "against": base}

        assert _ours(_entry(item)) == oracle_entry(_entry(item))

    def test_the_language_follows_the_extension_and_yields_to_lang(self, home: Path) -> None:
        a = _write(home, "make_breakages.py", b"print(1)\n")
        b = _write(home, "SHA256SUMS", b"4b40  T.java\n")
        c = _write(home, "phases.txt", b"x\n")
        entry = _entry({"path": a}, {"path": b}, {"path": c, "lang": "json"})

        assert _ours(entry) == oracle_entry(entry)

    def test_a_path_outside_home_is_printed_whole(self, home: Path, tmp_path_factory: pytest.TempPathFactory) -> None:
        outside = tmp_path_factory.mktemp("elsewhere") / "x.txt"
        outside.write_bytes(b"x\n")

        rendered = _ours(_entry({"path": str(outside)}))

        assert rendered == oracle_entry(_entry({"path": str(outside)}))
        assert f"File `{outside}`:" in rendered


class TestWhereTheBodyDepartsFromTheOracle:
    def test_a_path_in_two_parts_is_listed_once(self, home: Path) -> None:
        """4ecdb395 listed TokenManagementAcceptanceTest.java twice: whole, then as a diff."""
        base = _write(home, "before/T.java", b"a\nb\n")
        path = _write(home, "hidden/T.java", b"a\nc\n")
        entry = _entry({"path": path}, {"path": path, "mode": "diff", "against": base})
        twice = f"`{shown(path)}` (sha256 {short(sha(path))})"

        ours = _ours(entry)
        theirs = oracle_entry(entry)

        assert theirs.count(twice) == 2
        assert ours.count(twice) == 1
        assert ours == theirs.replace(f"{twice}; {twice}", twice), "nothing but the header line may differ"

    def test_a_form_feed_inside_a_range_does_not_start_a_line(self, home: Path) -> None:
        a = _write(home, "page.txt", b"one\x0cstill one\ntwo\nthree\n")

        ours = _ours(_entry({"path": a, "lines": [2, 2]}))

        assert "lines 2–2 of 3" in ours
        assert "```text\ntwo\n```" in ours


class TestWhatTheRendererRefuses:
    def test_a_diff_of_a_range_is_refused_in_words(self, home: Path) -> None:
        base = _write(home, "a.txt", b"x\n")
        path = _write(home, "b.txt", b"y\n")

        with pytest.raises(RenderRefusedError, match="lines"):
            _ours(_entry({"path": path, "mode": "diff", "against": base, "lines": [1, 1]}))

    @pytest.mark.parametrize("lines", [(0, 1), (3, 2), (1, 9)])
    def test_a_range_outside_the_file_is_refused(self, home: Path, lines: tuple[int, int]) -> None:
        a = _write(home, "a.txt", b"1\n2\n3\n")

        with pytest.raises(RenderRefusedError, match="lines"):
            _ours(_entry({"path": a, "lines": list(lines)}))

    def test_a_diff_with_no_file_to_compare_with_is_refused(self, home: Path) -> None:
        a = _write(home, "a.txt", b"x\n")

        with pytest.raises(RenderRefusedError, match="against"):
            _ours(_entry({"path": a, "mode": "diff"}))

    def test_a_diff_of_a_file_with_control_bytes_is_refused(self, home: Path) -> None:
        """An escaped byte would not survive `patch`, and the head promises that the file does."""
        base = _write(home, "a.log", b"x\n")
        path = _write(home, "b.log", b"\x1bx\n")

        with pytest.raises(RenderRefusedError, match="control"):
            _ours(_entry({"path": path, "mode": "diff", "against": base}))

    def test_identical_files_say_there_is_no_difference(self, home: Path) -> None:
        base = _write(home, "a.txt", b"same\n")
        path = _write(home, "b.txt", b"same\n")

        rendered = _ours(_entry({"path": path, "mode": "diff", "against": base}))

        assert "the files are the same" in rendered
