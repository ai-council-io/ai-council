"""A raw-data entry is read back as the files it records — the subject the duplicate check needs.

An entry assembled from files (`store_knowledge_files`) lists every file with its sha256 in its
header. Two such entries that share no file are two records, however alike their titles and bodies
read: that is what defect 7a99f9e4 met on the keycloak raw data (title cosines 0.92–0.97, bodies
0.60–0.97 alike, every file different). The reader is tested against the ASSEMBLER's own output, so
a change to the header format fails here instead of silently reading "no header".
"""

from __future__ import annotations

import re

from mcp_server.knowledge_files import (
    EntryHead,
    FilePart,
    ReadFile,
    listed_file_digests,
    render_entry,
    short,
)

CYRILLIC = re.compile(r"[Ѐ-ӿ]")
_A = ReadFile(shown="~/bench/run-a.json", text='{"task": 5, "cost": 12.5}\n', sha256="a" * 64)
_B = ReadFile(shown="~/bench/run-b.json", text='{"task": 5, "cost": 13.1}\n', sha256="b" * 56 + "c" * 8)


def _body(*files: ReadFile) -> str:
    head = EntryHead(lead="Raw data of the run, moved from disk unedited.", about="Two records.",
                     refs="`knowledge/note/x`")
    parts = [FilePart(path=f.shown) for f in files]
    return render_entry(head, parts, {f.shown: f for f in files})


def test_the_files_an_assembled_entry_records_are_read_back() -> None:
    assert listed_file_digests(_body(_A, _B)) == frozenset({short(_A.sha256), short(_B.sha256)})


def test_one_file_is_one_digest() -> None:
    assert listed_file_digests(_body(_A)) == frozenset({short(_A.sha256)})


def test_the_hand_typed_header_of_one_file_is_read_too() -> None:
    """The entries typed by hand before the tool existed — the format the assembler copies —
    say «Файл:» for one file. Measured on the live raw-data entries: 22 of 107 carry that form."""
    body = (
        "> **Сырые данные замера keycloak, перенесены с диска без правок 2026-11-09.** Правила.\n"
        ">\n"
        "> Файл: `~/projects/bench/hidden/rules.md` (sha256 03ab9817…01e890bd).\n"
        ">\n"
        "> Разбор: `knowledge/note/599170a821a4488687b1ed0c78476985`.\n\n---\n\n# Правила\n"
    )
    assert listed_file_digests(body) == frozenset({"03ab9817…01e890bd"})


def test_an_entry_the_module_wrote_in_russian_is_read_too() -> None:
    """Every entry this module wrote before 2026-11-30 says «Файлы:»; they stay in the base as written."""
    body = (
        "> **Raw data.** Two records.\n>\n"
        "> Файлы: `~/a.json` (sha256 aaaaaaaa…aaaaaaaa); `~/b.json` (sha256 bbbbbbbb…cccccccc).\n"
        ">\n> Разбор: `knowledge/note/x`.\n\n---\n\n"
    )
    assert listed_file_digests(body) == frozenset({"aaaaaaaa…aaaaaaaa", "bbbbbbbb…cccccccc"})


def test_an_assembled_entry_is_written_in_english() -> None:
    """The product writes this header into anybody's knowledge base, so its own words are English.
    The files here are English, so any Cyrillic letter in the body is the module's own."""
    cut = FilePart(path=_A.shown, lines=(1, 1), what="the first line")
    body = render_entry(
        EntryHead(lead="Raw data.", about="Two records.", refs="`knowledge/note/x`", also="A remark."),
        [cut, FilePart(path=_B.shown, mode="diff", against=_A.shown), FilePart(path="~/empty.txt")],
        {_A.shown: _A, _B.shown: _B, "~/empty.txt": ReadFile(shown="~/empty.txt", text="", sha256="e" * 64)},
    )

    assert not CYRILLIC.search(body), body
    assert "> Files: " in body and "> Analysis: " in body


def test_an_entry_without_the_header_records_no_files() -> None:
    """None, not an empty set: "names no files" is not "names files, none of them yours"."""
    assert listed_file_digests("# A note\n\nProse about a design, no files at all.") is None


def test_a_files_line_quoted_further_down_is_not_the_header() -> None:
    """Only the quoted block the entry OPENS with is its header; an entry that quotes another
    entry's header in its body records nothing by it."""
    body = (
        "# Notes on the raw-data format\n\nA header looks like this:\n\n"
        "> Файлы: `~/x.json` (sha256 aaaaaaaa…bbbbbbbb).\n"
    )
    assert listed_file_digests(body) is None
