"""A `Content-Disposition` header is built by one helper, and a Cyrillic filename survives it.

## What it used to do instead

Each route built the header itself with an f-string: `f'inline; filename="{name}"'`. HTTP
header values are latin-1, so a filename in any other alphabet raises
`UnicodeEncodeError` inside the ASGI server — after the route has returned, which means the
caller sees a dead connection rather than an error with a cause.

Measured in production: the ticket attachment proxy served a PDF named `спека.pdf`. The
download failed, the distillation worker skipped the attachment, and the prompt it built
never said an attachment had been left out — so the model answered about a ticket whose
specification it had never seen, with nothing anywhere saying so.

## What RFC 6266 asks for, and why both halves are needed

* `filename="..."` — the ASCII fallback, for clients that do not read the extended form. It
  must be representable in latin-1, so a non-ASCII name is transliterated or replaced.
* `filename*=UTF-8''...` — the extended form (RFC 5987), percent-encoded. Modern browsers
  prefer it, which is what makes the original name reach the disk.

One without the other is a header that either breaks old clients or loses the name.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from api_gateway.content_disposition import content_disposition


class TestTheHeaderIsAlwaysSendable:
    @pytest.mark.parametrize(
        "name",
        ["спека.pdf", "план работ.docx", "Übersicht.txt", "日本語.md"],
    )
    def test_a_non_ascii_name_produces_a_latin_1_header(self, name: str) -> None:
        """The property that makes the difference between a download and a dead connection:
        a header value that cannot be encoded raises inside the server, after the route
        returned, so the caller gets no cause at all."""
        header = content_disposition(name)

        header.encode("latin-1")  # must not raise

    def test_the_original_name_is_carried_in_the_extended_form(self) -> None:
        header = content_disposition("спека.pdf")

        assert "filename*=UTF-8''" in header
        # Percent-encoded UTF-8: `с` is D1 81.
        assert "%D1%81" in header

    def test_an_ascii_fallback_is_always_present(self) -> None:
        """For a client that does not read the extended form. Without it the name is lost
        entirely on those clients rather than degraded."""
        header = content_disposition("спека.pdf")

        assert 'filename="' in header

    def test_an_ascii_name_is_left_alone(self) -> None:
        """The control. A change that encoded everything would satisfy the tests above and
        make every ordinary download's header unreadable."""
        header = content_disposition("report.pdf")

        assert 'filename="report.pdf"' in header

    def test_the_disposition_type_is_the_caller_s(self) -> None:
        assert content_disposition("a.pdf", disposition="inline").startswith("inline;")
        assert content_disposition("a.pdf").startswith("attachment;")


class TestWhatCannotBeSmuggledIn:
    @pytest.mark.parametrize(
        "name", ['a";x="b', "a\r\nX-Evil: 1", "../../etc/passwd", "a\x00b"],
    )
    def test_a_name_cannot_break_out_of_the_header(self, name: str) -> None:
        """A filename reaches this from a ticket in someone else's tracker. A quote ends the
        parameter early and a newline ends the HEADER — one appends a field of the
        attacker's choosing to the response."""
        header = content_disposition(name)

        assert "\r" not in header
        assert "\n" not in header
        # Exactly two quotes: the ones this helper opened and closed itself.
        assert header.count('"') == 2
        assert "/" not in header.split('filename="')[1].split('"')[0]

    def test_a_name_that_is_all_punctuation_still_yields_a_usable_fallback(self) -> None:
        """An empty `filename=""` makes a browser save the URL's last segment, which for the
        attachment proxy is a numeric id."""
        header = content_disposition("«»…")

        fallback = header.split('filename="')[1].split('"')[0]
        assert fallback, header


#: Every api-gateway source file, derived from the tree rather than listed.
_SOURCES = sorted(
    (Path(__file__).resolve().parents[3] / "services/api-gateway/src/api_gateway").rglob(
        "*.py",
    ),
)

#: The header being BUILT rather than mentioned: a disposition, the `filename` parameter, and
#: an interpolation. All three together, because each alone has honest uses — `filename=` is an
#: ordinary keyword argument, and the header's name appears in prose. The defect always
#: interpolates: it is the caller's value that cannot be encoded.
_HAND_BUILT = re.compile(r"(attachment|inline)\s*;\s*filename\s*=[^\n]*\{")


class TestNobodyBuildsThisHeaderByHand:
    """The population comes from the tree, so a route added next month is covered without
    anyone remembering this file exists.

    Three routes each had their own f-string, and each was correct for ASCII and broken for
    everything else. The failure is invisible in review — the string reads fine — and lands
    in the ASGI server after the route has returned, so the caller sees a dead connection
    rather than a cause.
    """

    def test_the_population_is_not_empty(self) -> None:
        """A walk that finds nothing is indistinguishable from a clean tree."""
        assert len(_SOURCES) > 20, f"only {len(_SOURCES)} sources found — the walk is broken"

    def test_only_the_helper_builds_the_parameter(self) -> None:
        offenders: list[str] = []
        for path in _SOURCES:
            if path.name == "content_disposition.py":
                continue
            for n, line in enumerate(path.read_text().splitlines(), 1):
                if line.lstrip().startswith("#"):
                    continue
                if _HAND_BUILT.search(line):
                    offenders.append(f"{path.name}:{n}: {line.strip()}")

        assert not offenders, (
            "a Content-Disposition filename parameter built by hand — use "
            "`content_disposition(name)`, which carries the name in both RFC 6266 forms:\n"
            + "\n".join(offenders)
        )

    def test_the_gate_can_see_a_hand_built_header(self) -> None:
        """The control, in BOTH directions: without the positive half a broken regex reports a
        clean tree for ever, and without the negative half a greedy one makes the gate a
        nuisance that the next person deletes.

        The three negatives are lines a wider pattern DID flag on the first attempt, taken from
        this tree at the time: a keyword argument, a docstring, and the fixed call itself.
        """
        assert _HAND_BUILT.search(
            """headers={"Content-Disposition": f'attachment; filename="{x}"'}""",
        )
        assert _HAND_BUILT.search("""f'inline; filename="{got.filename or filename}"'""")

        assert not _HAND_BUILT.search('override_filename="rag_prompts.yml",')
        assert not _HAND_BUILT.search(
            "  * ``Content-Disposition: attachment; filename=\"...\"`` so the browser",
        )
        assert not _HAND_BUILT.search('content_disposition(name, disposition="inline")')
