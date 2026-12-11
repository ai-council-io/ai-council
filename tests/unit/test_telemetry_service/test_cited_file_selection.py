"""Choosing which of a session's files a knowledge entry should cite (AM-10.1).

The policy lives in Python, not in the hook that calls it, for one reason: it decides whether
the staleness axis can ever see an entry, and bash cannot be unit tested. The hook stays a
`curl` with no opinions.

Two decisions the user made explicitly, recorded here because both have a wrong-looking
alternative:

* **Edits first, reads only as a fallback.** Edits are what the entry is usually about. But a
  session that only READ — an audit, a diagnosis, a re-verification — still produces knowledge
  worth checking later, and citing nothing would leave it permanently `unverifiable`, i.e.
  invisible to the axis for the rest of its life.
* **The window is since the previous `store_knowledge`**, which the caller supplies. Whole-session
  citations make every entry of a multi-entry session cite every other entry's files, so one
  later change marks them all suspect. That is a false-positive machine, and a signal that cries
  wolf is one nobody reads.
"""

from __future__ import annotations

from ai_council_telemetry.cited_files import MAX_CITED_FILES, select_cited_files


class TestWhichChannelWins:
    def test_edits_are_preferred_when_present(self) -> None:
        chosen, source = select_cited_files(
            edited=["b.py", "a.py"], read=["z.py", "y.py"],
        )
        assert source == "edited"
        assert chosen == ["a.py", "b.py"]

    def test_reads_are_used_when_the_session_edited_nothing(self) -> None:
        """An audit session's note must still be verifiable later."""
        chosen, source = select_cited_files(edited=[], read=["z.py", "a.py"])
        assert source == "read"
        assert chosen == ["a.py", "z.py"]

    def test_nothing_in_the_window_names_itself(self) -> None:
        """`""` rather than a guess: the caller must be able to skip the write entirely, because
        recording an empty citation list is the claim "this entry rests on nothing"."""
        assert select_cited_files(edited=[], read=[]) == ([], "")

    def test_reads_never_dilute_edits(self) -> None:
        """Merging both would spend the cap on files the session merely looked at, and in a
        typical session reads outnumber the edits that matter."""
        chosen, _ = select_cited_files(edited=["a.py"], read=[f"r{i}.py" for i in range(60)])
        assert chosen == ["a.py"]


class TestPathsGitCannotUse:
    """The hook records paths relative to the project root, so anything still absolute is a
    file OUTSIDE the project. Measured on the live stand: 6% of file events are absolute, and
    they are things like `/home/<user>/.claude/plans/…` — useless as git pathspecs and not the
    project's code.
    """

    def test_absolute_paths_are_dropped(self) -> None:
        chosen, source = select_cited_files(
            edited=["/home/someone/.claude/plans/x.md", "services/a.py"], read=[],
        )
        assert chosen == ["services/a.py"]
        assert source == "edited"

    def test_a_channel_of_only_absolute_paths_counts_as_empty(self) -> None:
        """It must fall through to reads, not report an empty edited set as the answer."""
        chosen, source = select_cited_files(
            edited=["/tmp/scratch.py"], read=["services/a.py"],
        )
        assert chosen == ["services/a.py"]
        assert source == "read"

    def test_parent_traversal_is_dropped(self) -> None:
        """`../` escapes the project root, so it is outside the tree the same way `/` is."""
        chosen, _ = select_cited_files(edited=["../elsewhere/a.py", "in/tree.py"], read=[])
        assert chosen == ["in/tree.py"]

    def test_blank_and_duplicate_entries_are_cleaned(self) -> None:
        chosen, _ = select_cited_files(edited=["a.py", "  ", "a.py", "", "b.py"], read=[])
        assert chosen == ["a.py", "b.py"]


class TestTheCap:
    def test_the_cap_matches_what_the_graph_will_store(self) -> None:
        """Derived from the writer's own ceiling, not restated.

        A cap here above the graph's would be silently trimmed one layer down, where the
        truncation is invisible to whoever asked. Reading the real constant means the two
        cannot drift apart without this failing.
        """
        from graph_service.domain.provenance import (
            MAX_CITED_FILES as GRAPH_CAP,
        )

        assert MAX_CITED_FILES == GRAPH_CAP

    def test_more_files_than_the_cap_are_truncated_deterministically(self) -> None:
        chosen, _ = select_cited_files(
            edited=[f"f{i:03d}.py" for i in range(120)], read=[],
        )
        assert len(chosen) == MAX_CITED_FILES
        assert chosen == sorted(chosen)

    def test_a_caller_may_ask_for_fewer(self) -> None:
        chosen, _ = select_cited_files(edited=["a.py", "b.py", "c.py"], read=[], limit=2)
        assert chosen == ["a.py", "b.py"]

    def test_a_nonsense_limit_falls_back_to_the_cap(self) -> None:
        """Zero and negative come from an unset proto field, which must not mean "cite nothing"."""
        assert len(select_cited_files(
            edited=[f"f{i:03d}.py" for i in range(80)], read=[], limit=0,
        )[0]) == MAX_CITED_FILES
        assert len(select_cited_files(
            edited=[f"f{i:03d}.py" for i in range(80)], read=[], limit=-5,
        )[0]) == MAX_CITED_FILES

    def test_a_limit_above_the_cap_cannot_raise_it(self) -> None:
        chosen, _ = select_cited_files(
            edited=[f"f{i:03d}.py" for i in range(400)], read=[], limit=300,
        )
        assert len(chosen) == MAX_CITED_FILES
