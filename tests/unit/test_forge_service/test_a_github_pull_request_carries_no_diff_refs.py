"""A GitHub pull request carries no diff_refs triplet, and says why (ADR-162).

The triplet (base, start, head) is how a forge that places a line comment by three commits
anchors it; GitHub anchors one by ``commit_id`` + ``path`` + ``line``. Its absence on a pull
request is a different model, not a missing implementation, and the reason says so.
"""
from __future__ import annotations

from forge_service.github.adapter import GitHubAdapter


def test_a_github_pull_request_names_why_it_carries_no_triplet() -> None:
    """GitHub is not a missing implementation here — it is a different model.

    GitHub anchors a review comment with ``commit_id`` + ``path`` + ``line``;
    there is no three-commit triplet to fetch. Leaving the field at a bare
    default would read as "GitHub support is unfinished" and invite somebody to
    "fix" it by filling ``base.sha``/``head.sha`` into two of three slots — which
    would make ``usable`` false anyway, after the work.
    """
    refs = GitHubAdapter._parse_pr({  # noqa: SLF001
        "number": 4,
        "state": "closed",
        "merged": True,
        "title": "t",
        "body": "b",
        "head": {"ref": "feat/x", "sha": "aaa"},
        "base": {"ref": "main", "sha": "bbb"},
        "html_url": "https://github.com/o/r/pull/4",
        "created_at": "2026-09-01T10:00:00+00:00",
        "updated_at": "2026-09-01T11:00:00+00:00",
    }).diff_refs

    assert not refs.usable
    assert "github" in refs.absent_because.lower()
