"""The fake agent builds its two-repo stand on the LOCAL path, not only on clone.

## What this is about

`commit-timeline-leg.sh` (smoke 16h) refuses to run without a stand carrying two
repositories, and says why: on a single-repo stand the broken `get_diff` and the
fixed one answer identically, so the leg would be decorative. The smoke starts the
fake agent with `--stand-repos api,web` for exactly that reason.

It never got one. Measured 2026-09-09 on a full `run-tests.sh e2e`
(86 passed, 0 failed, 3 warned):

    WARN  no two-repo stand at /tmp/tmp.Wsu0e9i2bg/task-b2dccae4-…

The cause is structural, not environmental, and it is two hops away from the leg:

    task_lifecycle.py:2121   `if forge_specs:` gates the CloneRepo dispatch
    the smoke's project      canonical_url = `local://<uuid>`  -> local_repos
    the local road           FetchLocalBundleRequest, a DIFFERENT rpc
    fake_agent `_answer`     the `fetch_local_bundle` branch answered with a
                             hard-coded "/home/fake/dev/task-smoke" and built
                             nothing, while `clone_repo` right above it built
                             the real stand whenever `stands_dir` was set

So the leg's declared skip fires on every run of the default gate, reads as a fact
about the environment, and is a fact about the fixture. That is the biased-skip
class the base already records (`knowledge/note/86c979755e144bc3b660f7a0a36eea0b`):
a skip is honest only while its probability does not depend on what the leg checks,
and here it fires precisely where the defect is expressible.

## What this does NOT claim

That the defect was unguarded. `test_commit_timeline_leg_reads_a_real_handler.py`
drives the same leg against the REAL `get_diff` on a real two-repo git stand, so
the handler's logic is covered. What the skip costs is the second layer — the live
road through the workspace service and the gateway, which is where a handler error
became a circuit-breaker cascade that 500'd healthy reads too.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
AGENT = REPO / "scripts" / "internal" / "fake-agent" / "fake_agent.py"


def _load_agent_module():  # noqa: ANN202 — a module object, not worth naming
    """Import the fixture BY PATH, so the test cannot drift from the file the smoke runs."""
    spec = importlib.util.spec_from_file_location("_smoke_fake_agent", AGENT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules["_smoke_fake_agent"] = module
    spec.loader.exec_module(module)
    return module


def _local_bundle_request(module, task_id: str):  # noqa: ANN001, ANN202
    from ai_council_proto.ai_council.agent.v1 import (  # noqa: PLC0415
        FetchLocalBundleRequest,
        RpcRequest,
    )

    return RpcRequest(
        request_id="r-1",
        fetch_local_bundle=FetchLocalBundleRequest(
            task_id=task_id, branch="main", project_name="smoke",
        ),
    )


@pytest.fixture(scope="module")
def agent_module():  # noqa: ANN201
    return _load_agent_module()


def test_the_local_road_builds_the_two_repo_stand(
    agent_module, tmp_path: Path,  # noqa: ANN001
) -> None:
    """The road the smoke's own project shape actually takes.

    A `local://` project never produces a CloneRepo, so a stand built only there is
    a stand the gate never sees.
    """
    agent = agent_module.FakeAgent(
        vm_name="vm", stands_dir=tmp_path, stand_repos=("api", "web"),
    )

    response = agent._answer(_local_bundle_request(agent_module, "t-1"))  # noqa: SLF001

    stand = tmp_path / "task-t-1"
    assert (stand / "api" / ".git").is_dir(), (
        "the leg refuses without two repos, so a local-road stand with none makes "
        "its skip permanent and its coverage imaginary"
    )
    assert (stand / "web" / ".git").is_dir()
    assert response.fetch_local_bundle.stand_path == str(stand), (
        "the product records the path the agent reports; a hard-coded one points "
        "every later read at a directory that does not exist"
    )
    assert len(response.fetch_local_bundle.head_sha) == 40


def test_the_clone_road_still_builds_it(agent_module, tmp_path: Path) -> None:  # noqa: ANN001
    """The control: the road that already worked must keep working.

    Without it, a fix that moved the build instead of adding it would pass.
    """
    from ai_council_proto.ai_council.agent.v1 import (  # noqa: PLC0415
        CloneRepoRequest,
        RpcRequest,
    )

    agent = agent_module.FakeAgent(
        vm_name="vm", stands_dir=tmp_path, stand_repos=("api", "web"),
    )
    request = RpcRequest(
        request_id="r-2",
        clone_repo=CloneRepoRequest(task_id="t-2", branch="main", project_name="smoke"),
    )

    response = agent._answer(request)  # noqa: SLF001

    stand = tmp_path / "task-t-2"
    assert (stand / "api" / ".git").is_dir()
    assert response.clone_repo.stand_path == str(stand)


def test_without_a_stands_dir_neither_road_touches_disk(
    agent_module, tmp_path: Path,  # noqa: ANN001
) -> None:
    """The second control, and it guards a real behaviour rather than a preference.

    `stands_dir` unset is the disk-free mode the workspace-answer leg relies on —
    the fixture's own docstring says so. A build that ignored the flag would slow
    every other leg and, worse, invent a stand where the leg under test expects none.
    """
    agent = agent_module.FakeAgent(vm_name="vm", stand_repos=("api", "web"))

    response = agent._answer(_local_bundle_request(agent_module, "t-3"))

    assert list(tmp_path.iterdir()) == []
    assert response.fetch_local_bundle.stand_path == "/home/fake/dev/task-smoke"
