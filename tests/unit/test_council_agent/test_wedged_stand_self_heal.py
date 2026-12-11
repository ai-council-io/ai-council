"""A container that is "running" but cannot build anything must be recreated.

2026-08-10, task 55ece313: the stand's inner image store was deleted from under
it, so `/var/lib/docker` became a mount whose source no longer existed. Every
`docker pull` failed with `open /var/lib/docker/tmp/GetImageBlob…: no such file or
directory`, the task reported itself blocked, and it stayed blocked — because
`ensure_task_container` returns early on `state == "running"` and a container with
a dead store is, to docker, running perfectly well.

Why the OBVIOUS probe would not have caught it — this is the point of the file:

    docker exec <stand> docker info     →  succeeded, reported "Images: 14"
    docker exec <stand> docker images -q → 0 lines
    ls -la /var/lib/docker               → "total 0", not even . and ..

The daemon was alive and lying: its metadata claimed images that its store no
longer held. So `wait_inner_dockerd_ready`, which polls `docker info`, reports READY
for exactly this failure.

Checking the DATA ROOT does not save it either — that was this file's first answer,
and reproducing the wedge live on 2026-08-11 (deleting the sysbox store under a
running container) disproved it:

    docker info             → OK, "Images: 3"
    docker images -q        → 0 lines
    touch /var/lib/docker/  → worked
    docker pull hello-world → hung until killed

The directory existed and was writable while the stand could not pull a byte. What
separates the two states is the INCONSISTENCY: a daemon claiming images it cannot
list has lost its store.

Recreating costs the inner image cache (the sysbox store dies with the container)
and nothing else: the worktree is a bind mount from the VM and survives, which is
why this is the right trade — a cold rebuild beats a task that can never build.
"""
from __future__ import annotations

import pytest
from council_agent import workspace_container as wc


class _Docker:
    """Records every ``docker`` invocation and lets a test script the replies."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.replies: dict[str, tuple[int, str, str]] = {}

    async def __call__(
        self, *args: str, timeout: float = 0.0,
    ) -> tuple[int, str, str]:
        del timeout
        joined = " ".join(args)
        self.calls.append(joined)
        for needle, reply in self.replies.items():
            if needle in joined:
                return reply
        return 0, "", ""


@pytest.fixture
def docker(monkeypatch: pytest.MonkeyPatch) -> _Docker:
    fake = _Docker()
    monkeypatch.setattr(wc, "_docker", fake)
    return fake


@pytest.mark.asyncio
class TestHealthIsTheStoreAgreeingWithTheDaemon:
    async def test_a_daemon_claiming_images_it_cannot_list_is_unhealthy(
        self, docker: _Docker,
    ) -> None:
        """The measured wedge: info says 3, the listing is empty."""
        docker.replies["docker info"] = (0, " Images: 3\n Server Version: 26.1.4\n", "")
        docker.replies["docker images -q"] = (0, "", "")

        assert await wc.inner_docker_healthy("task-x") is False

    async def test_a_daemon_whose_claim_matches_is_healthy(
        self, docker: _Docker,
    ) -> None:
        docker.replies["docker info"] = (0, " Images: 3\n", "")
        docker.replies["docker images -q"] = (0, "abc123\ndef456\n", "")

        assert await wc.inner_docker_healthy("task-x") is True

    async def test_a_fresh_stand_claiming_nothing_is_healthy(
        self, docker: _Docker,
    ) -> None:
        """A brand-new stand reports 0 and lists 0. An empty inventory cannot
        prove a store broken, and recreating on it would wipe every new stand."""
        docker.replies["docker info"] = (0, " Images: 0\n", "")
        docker.replies["docker images -q"] = (0, "", "")

        assert await wc.inner_docker_healthy("task-x") is True

    async def test_more_claimed_than_listed_is_still_healthy(
        self, docker: _Docker,
    ) -> None:
        """`info` counts intermediate layers, so it may legitimately exceed the
        listing. Only an EMPTY listing beside a non-zero claim is a contradiction —
        a false positive here costs the whole image cache."""
        docker.replies["docker info"] = (0, " Images: 14\n", "")
        docker.replies["docker images -q"] = (0, "abc123\n", "")

        assert await wc.inner_docker_healthy("task-x") is True

    async def test_a_dead_daemon_is_unhealthy(self, docker: _Docker) -> None:
        docker.replies["docker info"] = (1, "", "cannot connect")

        assert await wc.inner_docker_healthy("task-x") is False

    async def test_unparsable_info_is_not_treated_as_broken(
        self, docker: _Docker,
    ) -> None:
        """An output shape this code has never seen must not cost a stand its cache."""
        docker.replies["docker info"] = (0, "something entirely unexpected\n", "")

        assert await wc.inner_docker_healthy("task-x") is True


@pytest.mark.asyncio
class TestARunningButWedgedContainerIsRecreated:
    async def test_a_wedged_container_is_removed_and_recreated(
        self, docker: _Docker, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(wc, "_container_state", lambda _n: _running())
        docker.replies["docker info"] = (0, " Images: 3\n", "")
        docker.replies["docker images -q"] = (0, "", "")

        name = await wc.ensure_task_container(
            "abc123", image="img", mounts=[("/h", "/c", False)],
        )

        joined = docker.calls
        assert any(c.startswith("rm -f") for c in joined), joined
        assert any(c.startswith("run -d") for c in joined), joined
        assert name == wc.container_name_for("abc123")

    async def test_a_healthy_running_container_is_left_alone(
        self, docker: _Docker, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """The common case, and it must stay one probe cheap — never a recreate."""
        monkeypatch.setattr(wc, "_container_state", lambda _n: _running())

        await wc.ensure_task_container(
            "abc123", image="img", mounts=[("/h", "/c", False)],
        )

        joined = docker.calls
        assert not any(c.startswith("rm -f") for c in joined), joined
        assert not any(c.startswith("run -d") for c in joined), joined

    async def test_an_absent_container_is_created_without_probing(
        self, docker: _Docker, monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(wc, "_container_state", lambda _n: _absent())

        await wc.ensure_task_container(
            "abc123", image="img", mounts=[("/h", "/c", False)],
        )

        joined = docker.calls
        assert any(c.startswith("run -d") for c in joined)
        assert not any("docker info" in c for c in joined), (
            "a container that does not exist yet has nothing to probe"
        )


async def _running() -> str:
    return "running"


async def _absent() -> None:
    return None
