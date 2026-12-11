"""Two roads, one behaviour: an install from a checkout and an install from Council's archive must
leave the same verdict about this machine (HK-7.50, the owner's correction of 2026-12-11).

The developer almost always takes the link road and everyone else the download road, so a defect of
one road does not reach the other's reader and is met on a stranger's machine. This is the one place
both roads run on the same tree and are compared: the same sandbox shape, the same agent, the same
program (the archive carries the build of this tree), and then the two reports are read side by side.

What MAY differ is named here, and only this:

* the source of the program and where the package lies — "this checkout (link)" against "the
  archive Council served (download)", said by the install itself;
* self-update: off on the link road, on for the archive — said in the same line;
* the version in the record: the archive's digest against nothing, with the build time and the
  checkout beside it so that "nothing" stops meaning "unknown what" (HK-7.50, part 2);
* a broken tree against a broken archive — each road refuses in its own words, and this test does
  not reach either: a refusal is held by the installer's own tests.

Everything else is the report: the agents, the levels each one got, what is missing and why, and
what the functions do. Those must be the same, and the comparison below fails with a readable diff
when they are not.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.test_hooks.test_install_hooks import (  # noqa: F401 — fixtures pytest collects here
    _download_install,
    _hooks_tarball,
    _install_against,
    fake_mcp,
    served_council,
)

ROOT = Path(__file__).resolve().parents[3]
STATE = ".ai-council-hooks-state.json"
REPORT = ".ai-council-install-report.json"


def _read(home: Path, name: str) -> dict:
    return json.loads((home / ".claude" / "hooks" / name).read_text(encoding="utf-8"))


def _levels(report: dict, home: Path) -> dict[str, dict[str, object]]:
    """What each agent got: the levels installed, what is missing and why, what was never seen live.

    ``home`` is normalised out of the sentences: the report names the absolute path it could not
    write, which is the sandbox's own, and two sandboxes always differ there.
    """
    return {
        agent["id"]: {
            "installed": sorted(agent.get("installed", [])),
            "missing": sorted(said.replace(str(home), "<HOME>") for said in agent.get("missing", [])),
            "not_checked_live": sorted(agent.get("not_checked_live", [])),
        }
        for agent in report["agents"]
    }


def _functions(report: dict) -> dict[str, list[tuple[str, str]]]:
    """How much of each of Council's functions works in each agent, as its own program judged."""
    return {
        agent["id"]: [(function["id"], function["state"]) for function in agent.get("functions", [])]
        for agent in report["agents"]
    }


def test_the_two_roads_leave_the_same_verdict_about_this_machine(
    tmp_path: Path, request: pytest.FixtureRequest,
) -> None:
    base_url, agent_dir = request.getfixturevalue("served_council")
    mcp_url = request.getfixturevalue("fake_mcp")
    _hooks_tarball(ROOT / "scripts", agent_dir / "ai-council-hooks.tar.gz")

    # The two sandboxes hold the same thing: nothing but HOME. The same tree builds the program both
    # roads run — the archive carries this tree's build (see _hooks_tarball).
    link_home, link_run = _install_against(tmp_path, mcp_url)
    # The report names the paths of the HOME it ran in, so keep that one to normalise by: the
    # directory is moved aside afterwards only so the archive road gets a HOME of its own.
    link_ran_in = link_home
    link_home = link_home.rename(tmp_path / "home-link")
    archive_home = tmp_path / "home-archive"
    archive_home.mkdir()
    archive_run = _download_install(tmp_path, archive_home, base_url, mcp_url)

    link_state, archive_state = _read(link_home, STATE), _read(archive_home, STATE)
    link_report, archive_report = _read(link_home, REPORT), _read(archive_home, REPORT)

    # --- the road is said, by the install, in words that carry what follows from it ---
    assert "[ok] Installed from this checkout (link)" in link_run.stdout, link_run.stdout
    assert "does not update itself" in link_run.stdout, "the link road's update behaviour is not said"
    assert "[ok] Installed from the archive Council served (download)" in archive_run.stdout, archive_run.stdout
    assert "updates itself at the next session start" in archive_run.stdout, archive_run.stdout
    assert (link_state["mode"], archive_state["mode"]) == ("link", "download")

    # --- and the build that computed the numbers is named on both, with the checkout if there is one
    # --- (HK-7.50, part 2: an empty version stops meaning "unknown what it was") ---
    for state in (link_state, archive_state):
        assert state["built_at"].endswith("Z") and len(state["built_at"]) == 20, state
        assert "built " in (link_run.stdout + archive_run.stdout)
    assert not link_state.get("version"), "the link road names no digest; the build time stands in"
    assert archive_state["version"], "the archive road names the digest it installed"

    # --- everything a person acts on is identical ---
    assert _levels(link_report, link_ran_in) == _levels(archive_report, archive_home), (
        "the two roads disagree about what this machine has:\n"
        f"link:    {json.dumps(_levels(link_report, link_ran_in), indent=2, sort_keys=True)}\n"
        f"archive: {json.dumps(_levels(archive_report, archive_home), indent=2, sort_keys=True)}"
    )
    assert _functions(link_report) == _functions(archive_report), (
        "the two roads disagree about how much of Council works here:\n"
        f"link:    {json.dumps(_functions(link_report), sort_keys=True)}\n"
        f"archive: {json.dumps(_functions(archive_report), sort_keys=True)}"
    )
    assert _levels(link_report, link_ran_in), "no agent was found on either road: the comparison measured nothing"
    assert any(levels["installed"] for levels in _levels(link_report, link_ran_in).values()), (
        "no level was installed on either road: the comparison has nothing to compare"
    )
    # The one difference a reader of the record sees is the source of the program, and each road
    # names its own: the archive's platform, or the machine it was built on here.
    assert "(built from the checkout)" in link_state["program"], link_state["program"]
    assert "(built from the checkout)" not in archive_state["program"], archive_state["program"]
    assert archive_state["program"], "the archive road did not name the build it installed"


def test_the_archive_road_at_least_once_moves_the_package_a_person_can_edit(
    tmp_path: Path, request: pytest.FixtureRequest,
) -> None:
    """Positive control for the comparison above: the archive road really is a different road.

    A report that matches because both roads did nothing would pass the test above. The archive
    road puts a REAL directory in the hooks root (the link road puts a symlink into a checkout);
    that is the one difference a test can read on disk without asserting a mode word.
    """
    base_url, agent_dir = request.getfixturevalue("served_council")
    mcp_url = request.getfixturevalue("fake_mcp")
    _hooks_tarball(ROOT / "scripts", agent_dir / "ai-council-hooks.tar.gz")
    link_home, _ = _install_against(tmp_path, mcp_url)
    link_home = link_home.rename(tmp_path / "home-link")
    archive_home = tmp_path / "home-archive"
    archive_home.mkdir()
    _download_install(tmp_path, archive_home, base_url, mcp_url)

    package = Path("ai-council-conventions")
    assert (link_home / ".claude/hooks" / package).is_symlink()
    assert not (archive_home / ".claude/hooks" / package).is_symlink()
    assert (archive_home / ".claude/hooks" / package).is_dir()
