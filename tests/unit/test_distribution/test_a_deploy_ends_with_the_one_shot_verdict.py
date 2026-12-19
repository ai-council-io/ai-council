"""deploy-stack.sh ends with the verdict of each one-shot the stack declares, and its exit code
carries them (ADR-094).

A service of the stack that connects AI Council to something after `up` says so itself, with
the compose label `ai.council.after-up` (who it connects, for a person) and optionally
`ai.council.after-up.wait-seconds`. The open deploy road names none of them: it runs every
service the composed files label, reads each one's last `<WORD> verdict=… reason=… remedy=…`
line, and prints the verdicts last. The modes and services here are made up — widget, gadget,
widget-connect — because the mechanism must not know any real one.

The script is RUN here, not read: a copy in a temporary repository root, with a fake
`docker` on PATH that plays the one-shot's outcome. What is asserted is what an
operator sees and what a calling automation gets back:

* the stack status and the host-worker banner are still printed — the stack is up;
* the verdict and its reason are the LAST lines;
* the exit code is 4 when a one-shot did not connect, 0 otherwise;
* a stack whose files label no one-shot says nothing about one and exits 0, even when a
  service of the same name is there;
* a .env the reconcile refuses stops the deploy before any container is touched.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

_FAKE_DOCKER = r"""#!/usr/bin/env python3
# Plays the docker CLI for deploy-stack.sh: the one-shot's container, its state over time,
# its start time and its verdict line. Every call is logged; nothing else is simulated.
import json, os, sys, time
from datetime import datetime, timezone

argv = sys.argv[1:]
line = " " + " ".join(argv) + " "
state_dir = os.environ["FAKE_DOCKER_STATE"]
with open(os.environ["FAKE_DOCKER_LOG"], "a") as fh:
    fh.write(" ".join(argv) + "\n")

def read(name, default=""):
    path = os.path.join(state_dir, name)
    return open(path).read() if os.path.exists(path) else default

def write(name, value):
    with open(os.path.join(state_dir, name), "w") as fh:
        fh.write(value)

# "<service>=<who it connects>[|<wait seconds>]" separated by ";" — the services the stack's
# compose files label `ai.council.after-up`, as `compose config --format json` would show them.
one_shots = {}
for item in filter(None, os.environ.get("FAKE_ONE_SHOTS", "").split(";")):
    name, _, spec = item.partition("=")
    one_shots[name] = spec.partition("|")

# FAKE_PROVISION_<name> for widget-connect, FAKE_<SERVICE>_<name> for any other one-shot.
def knob(svc, name, default=""):
    key = "FAKE_PROVISION_" if svc == "widget-connect" else "FAKE_" + svc.upper().replace("-", "_") + "_"
    return os.environ.get(key + name, default)

svc = argv[-1] if argv else ""
if svc.startswith("fake-"):
    svc = svc[len("fake-"):]                       # `docker inspect fake-<service>`
recreated = bool(read(svc + ".recreated"))
exists = recreated or knob(svc, "EXISTS") == "1"

def current_state():
    states = knob(svc, "STATES", "exited").split(",")
    index = int(read(svc + ".ps_calls", "0"))
    return states[min(index, len(states) - 1)]

if "com.docker.compose.project.config_files" in line:
    # The compose files each running container of the stack was created with.
    print("\n".join(os.environ.get("FAKE_CONFIG_FILES", "").split(";")))
elif " config --format json " in line:
    services = {}
    for name in os.environ["FAKE_SERVICES"].split():
        services[name] = {}
        if name in one_shots:
            subject, _, wait = one_shots[name]
            labels = {"ai.council.after-up": subject}
            if wait:
                labels["ai.council.after-up.wait-seconds"] = wait
            services[name]["labels"] = labels
    # "<service>=<image>": a service compose builds under a name of its own (`build:` and `image:`).
    for item in os.environ.get("FAKE_NAMED_BUILDS", "").split():
        name, _, image = item.partition("=")
        services[name] = {"build": {"context": "."}, "image": image}
    print(json.dumps({"name": "ai-council", "services": services}))
elif " config --services " in line:
    print("\n".join(os.environ["FAKE_SERVICES"].split()))
elif " config --images " in line:
    # What this release's compose files name — its release tag lives here.
    print("\n".join(os.environ.get("FAKE_INCOMING_IMAGES", "").split()))
elif " ps --format {{.Image}} " in line:
    # What the stack runs before the deploy touches it.
    print("\n".join(os.environ.get("FAKE_RUNNING_IMAGES", "").split()))
elif argv[:1] == ["images"]:
    for ref in os.environ.get("FAKE_LOCAL_IMAGES", "").split():
        print(ref.rsplit(":", 1)[1] + "\t" + ref if "Repository" in line else ref.rsplit(":", 1)[1])
elif argv[:1] == ["rmi"]:
    sys.exit(0)
elif argv[:1] == ["info"]:
    root = os.environ.get("FAKE_DOCKER_ROOT", "")
    if not root:
        sys.exit(1)
    print(root)
elif " ps -a --format json qdrant-restore " in line:
    print(json.dumps({"Service": "qdrant-restore", "State": os.environ.get("FAKE_RESTORE_STATE", "exited"),
                      "ExitCode": int(os.environ.get("FAKE_RESTORE_RC", "0"))}))
elif " up -d --remove-orphans " in line:
    # `FAKE_STACK_UP_FAILS` times: what compose does when a dependency's healthcheck window runs out.
    done = int(read("stack_ups", "0"))
    write("stack_ups", str(done + 1))
    sys.exit(1 if done < int(os.environ.get("FAKE_STACK_UP_FAILS", "0")) else 0)
elif "{{.Health}}" in line:
    rounds = os.environ.get("FAKE_STACK_ROWS", "").split(";")
    index = int(read("stack_ps", "0"))
    write("stack_ps", str(index + 1))
    print(rounds[min(index, len(rounds) - 1)])
elif " up -d --no-deps --force-recreate " in line and svc in one_shots:
    if current_state() in ("running", "created", "restarting") and exists:
        write("recreated_while_running", "1")
    rc = int(knob(svc, "START_RC", "0"))
    if rc == 0:
        write(svc + ".recreated", "1")
        write(svc + ".ps_calls", "0")
    sys.exit(rc)
elif " ps -a -q " in line and svc in one_shots:
    if exists:
        print("fake-" + svc)
elif " ps -a --format json " in line and svc in one_shots:
    if exists:
        state = current_state()
        write(svc + ".ps_calls", str(int(read(svc + ".ps_calls", "0")) + 1))
        code = knob(svc, "RC", "0") if state == "exited" else "0"
        print(json.dumps({"Service": svc, "State": state, "ExitCode": int(code)}))
elif argv[:1] == ["inspect"]:
    if recreated:
        print(datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000000000Z"))
    else:
        print(knob(svc, "STARTED_AT", "0001-01-01T00:00:00Z"))
elif " logs " in line and svc in one_shots:
    print(svc + ": waiting for what it connects")
    print(knob(svc, "LINE"))
elif " ps " in line:
    print("NAME  STATE\nai-council-api-gateway-1  running")
sys.exit(0)
"""

#: The deploy polls a running one-shot every few seconds; the tests do not wait for real.
_FAKE_SLEEP = "#!/usr/bin/env bash\nexit 0\n"

#: `df -Pk <path>`: available KiB from FAKE_DF_SEQ, one value per call, the last repeating —
#: so a test can show the disk before and after the deploy made room.
_FAKE_DF = r"""#!/usr/bin/env bash
count=$(cat "$FAKE_DF_SEQ.n" 2>/dev/null || echo 0)
mapfile -t values < "$FAKE_DF_SEQ"
index=$(( count < ${#values[@]} ? count : ${#values[@]} - 1 ))
echo $((count + 1)) > "$FAKE_DF_SEQ.n"
echo "Filesystem 1024-blocks Used Available Capacity Mounted on"
echo "/dev/fake 200000000 1 ${values[$index]} 50% /"
"""

_FUTURE = "2999-01-01T00:00:00.000000000Z"
_PAST = "2020-01-01T00:00:00.000000000Z"

_REFUSING_RECONCILE = """import sys
print("MISSING (required): AI_COUNCIL_JWT_SECRET - set the secret sessions are signed with")
sys.exit(2)
"""

_CANNOT = (
    'WIDGET_CONNECT verdict=CANNOT '
    'reason="Widget refused the admin password in WIDGET_ADMIN_PASSWORD" '
    'remedy="set WIDGET_ADMIN_PASSWORD to the current admin password and redeploy"'
)
_REPAIRED = (
    'WIDGET_CONNECT verdict=REPAIRED '
    'reason="the stored token was refused; minted a new one and verified it" remedy=""'
)


# The modes this checkout offers: a release branch names them in infrastructure/stack-modes, each
# overlay path relative to that file's directory — here outside infrastructure/, as a release's are.
_MODES_DIR = "../modes"
_STACK_MODES = (
    "# mode, compose file, what the help says it is\n"
    f"widget {_MODES_DIR}/docker-compose.widget.yml Widget and what it brings\n"
    f"gadget   {_MODES_DIR}/docker-compose.gadget.yml the endpoints a gadget reaches\n"
)


def _offer_modes(root: Path) -> None:
    (root / "infrastructure" / "stack-modes").write_text(_STACK_MODES)
    modes = (root / "infrastructure" / _MODES_DIR).resolve()
    modes.mkdir()
    for name in ("docker-compose.widget.yml", "docker-compose.gadget.yml"):
        (modes / name).write_text("services: {}\n")


@pytest.fixture
def stack(tmp_path: Path) -> dict:
    """A repository root holding just what deploy-stack.sh reads, and a fake docker."""
    root = tmp_path / "repo"
    (root / "scripts" / "lib").mkdir(parents=True)
    (root / "infrastructure").mkdir()
    contract = root / "packages" / "shared" / "src" / "ai_council_shared"
    contract.mkdir(parents=True)
    shutil.copy(_REPO / "scripts" / "deploy-stack.sh", root / "scripts" / "deploy-stack.sh")
    for lib in ("stack-steps.sh", "release-images.sh"):
        shutil.copy(_REPO / "scripts" / "lib" / lib, root / "scripts" / "lib" / lib)
    shutil.copy(
        _REPO / "packages" / "shared" / "src" / "ai_council_shared" / "agent_job_contract.py",
        contract / "agent_job_contract.py",
    )
    _offer_modes(root)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(_FAKE_DOCKER, encoding="utf-8")
    docker.chmod(0o755)
    sleep = bin_dir / "sleep"
    sleep.write_text(_FAKE_SLEEP, encoding="utf-8")
    sleep.chmod(0o755)
    df = bin_dir / "df"
    df.write_text(_FAKE_DF, encoding="utf-8")
    df.chmod(0o755)
    log = tmp_path / "docker.log"
    log.touch()
    state = tmp_path / "docker-state"
    state.mkdir()
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "FAKE_DOCKER_LOG": str(log),
        "FAKE_DOCKER_STATE": str(state),
        "FAKE_SERVICES": "api-gateway widget widget-connect",
        "FAKE_ONE_SHOTS": "widget-connect=Widget",
        "FAKE_PROVISION_RC": "0",
        "FAKE_PROVISION_LINE": _REPAIRED,
        # The layer filesystems: nothing but what the fake docker names — the host's
        # own /var/lib/containerd must not decide a test.
        "RELEASE_IMAGES_EXTRA_ROOTS": "",
    }
    return {"root": root, "env": env, "log": log, "state": state, "tmp": tmp_path}


_WITH_WIDGET = ("--modes", "widget")


def _deploy(
    stack: dict,
    extra: dict[str, str] | None = None,
    *,
    pull: bool = False,
    options: tuple[str, ...] = _WITH_WIDGET,
    **overrides: str,
) -> subprocess.CompletedProcess[str]:
    env = {**stack["env"], **(extra or {}), **overrides}
    argv = ["bash", str(stack["root"] / "scripts" / "deploy-stack.sh")]
    if not pull:
        argv.append("--no-pull")
    return subprocess.run(  # noqa: S603 — fixed argv
        [*argv, *options],
        capture_output=True, text=True, env=env, timeout=60, check=False,
    )


def _last_lines(result: subprocess.CompletedProcess[str], n: int) -> str:
    lines = [line for line in result.stdout.splitlines() if line.strip() and line.strip() != "\x1b[0m"]
    return "\n".join(lines[-n:])


def test_a_widget_that_could_not_be_connected_is_the_last_word_and_exit_4(stack: dict) -> None:
    result = _deploy(stack, FAKE_PROVISION_RC="2", FAKE_PROVISION_LINE=_CANNOT)

    assert result.returncode == 4, result.stdout + result.stderr
    out = result.stdout
    # The stack IS up, and the deploy still says everything it always said.
    assert "Deployed. Stack status:" in out
    assert "host agent-job worker is NOT part of the stack" in out
    verdict_at = out.index("Widget is NOT connected")
    assert out.index("Deployed. Stack status:") < verdict_at
    assert out.index("host agent-job worker is NOT part of the stack") < verdict_at
    tail = _last_lines(result, 5)
    assert "verdict: CANNOT" in tail
    assert "Widget refused the admin password in WIDGET_ADMIN_PASSWORD" in tail
    assert "set WIDGET_ADMIN_PASSWORD to the current admin password and redeploy" in tail


def test_a_connected_widget_exits_0_and_names_the_verdict(stack: dict) -> None:
    result = _deploy(stack)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Widget: REPAIRED" in _last_lines(result, 1)
    assert "NOT connected" not in result.stdout


def test_a_one_shot_that_cannot_even_start_is_reported_not_skipped(stack: dict) -> None:
    result = _deploy(stack, FAKE_PROVISION_START_RC="1", FAKE_PROVISION_LINE="")

    assert result.returncode == 4, result.stdout + result.stderr
    assert "could not be started" in _last_lines(result, 5)


def test_a_one_shot_that_ends_without_a_verdict_is_not_success(stack: dict) -> None:
    """A crash before the verdict line (exit 1) must not read as a connected Widget."""
    result = _deploy(stack, FAKE_PROVISION_RC="1", FAKE_PROVISION_LINE="")

    assert result.returncode == 4, result.stdout + result.stderr
    assert "without a verdict" in _last_lines(result, 5)


def test_a_stack_without_the_overlay_says_nothing_about_widget(stack: dict) -> None:
    result = _deploy(stack, FAKE_SERVICES="api-gateway state-service")

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Widget" not in result.stdout
    assert "widget-connect" not in stack["log"].read_text(encoding="utf-8")


def test_a_refused_env_reconcile_stops_before_any_container_is_touched(stack: dict) -> None:
    (stack["root"] / "infrastructure" / ".env").write_text("POSTGRES_PASSWORD=x\n", encoding="utf-8")
    (stack["root"] / "scripts" / "env_reconcile.py").write_text(_REFUSING_RECONCILE, encoding="utf-8")

    result = _deploy(stack)

    assert result.returncode == 1, result.stdout + result.stderr
    assert "MISSING (required): AI_COUNCIL_JWT_SECRET" in result.stdout
    assert "nothing\nwas deployed" in result.stderr or "nothing was deployed" in result.stderr.replace("\n", " ")
    calls = stack["log"].read_text(encoding="utf-8")
    assert " up " not in f" {calls} " and "pull" not in calls, calls


# --- the one-shot the general `up` already started ------------------------------------
#
# Measured on the dev stand 2026-09-17 (compose v2.32.4): the deploy's general `up -d` creates
# and starts `widget-connect` itself, and the explicit step then force-recreated it — a
# second run, and a first one stopped in the middle of its work. The container's PID 1 had no
# init, so the "stopped" instance kept running and wrote the connection two seconds after its
# replacement had been created. The step now waits for a run in flight and reads a run that
# belongs to this deploy; it starts one only when there is none.


def _recreated(stack: dict) -> bool:
    return any(
        "--force-recreate widget-connect" in call
        for call in stack["log"].read_text(encoding="utf-8").splitlines()
    )


def test_a_run_this_deploy_already_made_is_read_not_repeated(stack: dict) -> None:
    result = _deploy(stack, FAKE_PROVISION_EXISTS="1", FAKE_PROVISION_STARTED_AT=_FUTURE)

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Widget: REPAIRED" in _last_lines(result, 1)
    assert not _recreated(stack), "a verdict this deploy already produced was thrown away and redone"


def test_a_run_still_in_flight_is_waited_for_and_never_recreated(stack: dict) -> None:
    result = _deploy(
        stack, FAKE_PROVISION_EXISTS="1", FAKE_PROVISION_STARTED_AT=_FUTURE,
        FAKE_PROVISION_STATES="running,running,exited",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert "Widget: REPAIRED" in _last_lines(result, 1)
    assert not _recreated(stack)


def test_a_run_left_from_an_earlier_deploy_is_started_again(stack: dict) -> None:
    result = _deploy(stack, FAKE_PROVISION_EXISTS="1", FAKE_PROVISION_STARTED_AT=_PAST)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _recreated(stack), "an old verdict must not stand in for this deploy's"
    assert "Widget: REPAIRED" in _last_lines(result, 1)


def test_an_older_run_still_working_is_not_killed_to_start_a_new_one(stack: dict) -> None:
    result = _deploy(
        stack, FAKE_PROVISION_EXISTS="1", FAKE_PROVISION_STARTED_AT=_PAST,
        FAKE_PROVISION_STATES="running,exited",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert not (stack["state"] / "recreated_while_running").exists(), (
        "the step recreated a one-shot that was still running"
    )
    assert _recreated(stack)


# --- which one-shots, and how long each is waited for ------------------------------------
#
# The deploy knows no one-shot by name: the composed files say which services to run after `up`
# (the label `ai.council.after-up`) and how long to wait for each (`…wait-seconds`).


def test_a_service_no_file_labels_is_not_run_whatever_its_name(stack: dict) -> None:
    result = _deploy(stack, FAKE_ONE_SHOTS="")

    assert result.returncode == 0, result.stdout + result.stderr
    assert not _recreated(stack), "a service the stack does not label was run as a one-shot"
    assert "Widget" not in result.stdout


_GIZMO_CANNOT = 'GIZMO_CONNECT verdict=CANNOT reason="the gizmo refused the key" remedy="set GIZMO_KEY and redeploy"'


def test_every_labelled_one_shot_is_run_and_one_that_did_not_connect_is_the_last_word(stack: dict) -> None:
    result = _deploy(
        stack,
        FAKE_SERVICES="api-gateway widget widget-connect gizmo-connect",
        FAKE_ONE_SHOTS="widget-connect=Widget;gizmo-connect=Gizmo",
        FAKE_GIZMO_CONNECT_RC="2",
        FAKE_GIZMO_CONNECT_LINE=_GIZMO_CANNOT,
    )

    assert result.returncode == 4, result.stdout + result.stderr
    calls = stack["log"].read_text(encoding="utf-8")
    assert "--force-recreate widget-connect" in calls and "--force-recreate gizmo-connect" in calls, calls
    assert "Widget: REPAIRED" in result.stdout
    tail = _last_lines(result, 6)
    assert "Gizmo is NOT connected" in tail and "the gizmo refused the key" in tail, tail
    assert "set GIZMO_KEY and redeploy" in tail and "docker compose logs gizmo-connect" in tail, tail


@pytest.mark.parametrize(("label", "waited"), [("Widget|10", "10 s"), ("Widget", "900 s")])
def test_a_one_shot_is_waited_for_as_long_as_its_label_says(stack: dict, label: str, waited: str) -> None:
    result = _deploy(
        stack, FAKE_ONE_SHOTS=f"widget-connect={label}", FAKE_PROVISION_EXISTS="1",
        FAKE_PROVISION_STARTED_AT=_FUTURE, FAKE_PROVISION_STATES="running", FAKE_PROVISION_LINE="",
    )

    assert result.returncode == 4, result.stdout + result.stderr
    tail = _last_lines(result, 5)
    assert "verdict: NOT_READY" in tail and f"still running after {waited}" in tail, tail
    assert not _recreated(stack), "a one-shot still running was recreated"


# --- release images: room before the pull, retention after the deploy -------------------
#
# 2026-10-06, production: eight releases' worth of images filled the root disk and Neo4j
# stopped ("critical error, needs to be restarted"). Every deploy pulled a full new image
# set and nothing on the deploy host ever removed one. The deploy now keeps the release it
# brings and the release it replaces, and refuses to pull into a disk that cannot hold it.

_REG = "reg.example:5050/ai-council/ai-council/ai-council"
_R1, _R2, _R3, _R4 = (
    "release-2026-09-15-0948-x86-64-v2",
    "release-2026-09-22-1918-x86-64-v2",
    "release-2026-09-29-2019-x86-64-v2",
    "release-2026-10-10-1200-x86-64-v2",
)
_GIB = 1024 * 1024


def _images(*tags: str) -> str:
    return " ".join(f"{_REG}/{svc}:{tag}" for tag in tags for svc in ("api-gateway", "graph-service"))


def _release_env(stack: dict, df_kib: list[int]) -> dict[str, str]:
    seq = stack["tmp"] / "df-seq"
    seq.write_text("".join(f"{v}\n" for v in df_kib), encoding="utf-8")
    return {
        "FAKE_INCOMING_IMAGES": _images(_R4) + f" {_REG}/vector-base:models-2 prom/prometheus:v3.13.2",
        "FAKE_RUNNING_IMAGES": _images(_R3),
        "FAKE_LOCAL_IMAGES": _images(_R1, _R2, _R3, _R4) + " someone-else/tool:release-2026-01-01-0000",
        "FAKE_DOCKER_ROOT": "/var/lib/docker",
        "FAKE_DF_SEQ": str(seq),
    }


def _removed(stack: dict) -> set[str]:
    return {
        call.split()[1]
        for call in stack["log"].read_text(encoding="utf-8").splitlines()
        if call.startswith("rmi ")
    }


def _removed_tags(stack: dict) -> set[str]:
    return {ref.rsplit(":", 1)[1] for ref in _removed(stack)}


def test_a_deploy_keeps_the_release_it_brings_and_the_one_it_replaces(stack: dict) -> None:
    result = _deploy(stack, _release_env(stack, [100 * _GIB]))

    assert result.returncode == 0, result.stdout + result.stderr
    assert _removed_tags(stack) == {_R1, _R2}, _removed(stack)
    assert not [r for r in _removed(stack) if r.startswith("someone-else/")], (
        "a release-shaped tag in another product's repository was removed"
    )
    out = result.stdout
    assert out.index("Removing") < out.index("Deployed. Stack status:"), (
        "the retention must finish before the deploy's last words"
    )
    assert "Widget: REPAIRED" in _last_lines(result, 1), "the verdict is no longer the last line"


def test_a_redeploy_of_the_running_release_keeps_the_newest_other(stack: dict) -> None:
    env = _release_env(stack, [100 * _GIB])
    env["FAKE_INCOMING_IMAGES"] = _images(_R3)
    result = _deploy(stack, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _removed_tags(stack) == {_R1, _R2}, (
        "deploying the running release again must keep a way back, not just itself"
    )


def test_a_failed_restore_keeps_every_release(stack: dict) -> None:
    """A restore that did not verify may need the previous release to go back to."""
    env = _release_env(stack, [100 * _GIB])
    result = _deploy(
        stack, FAKE_SERVICES="api-gateway qdrant-restore widget widget-connect",
        FAKE_RESTORE_STATE="exited", FAKE_RESTORE_RC="1", extra=env,
    )

    assert not _removed(stack), f"removed {_removed(stack)} after a restore that did not verify"
    assert "kept every release" in result.stdout + result.stderr


def test_a_checkout_whose_images_carry_no_release_tag_removes_nothing(stack: dict) -> None:
    """A dev checkout builds its images; nothing in it names a release to keep."""
    env = _release_env(stack, [100 * _GIB])
    env["FAKE_INCOMING_IMAGES"] = "ai-council/api-gateway:latest prom/prometheus:v3.13.2"
    result = _deploy(stack, env)

    assert result.returncode == 0, result.stdout + result.stderr
    assert not _removed(stack)
    assert "no release tag" in result.stdout + result.stderr


def test_a_disk_too_full_for_the_release_is_refused_before_anything_is_pulled(stack: dict) -> None:
    result = _deploy(stack, _release_env(stack, [5 * _GIB, 6 * _GIB]), pull=True)

    assert result.returncode == 1, result.stdout + result.stderr
    calls = stack["log"].read_text(encoding="utf-8")
    assert " pull" not in f" {calls}", "the deploy pulled into a disk it had just measured as too full"
    assert " up " not in f" {calls} ", "the deploy touched the stack after refusing"
    message = result.stdout + result.stderr
    assert "AI_COUNCIL_DEPLOY_MIN_FREE_GB" in message
    assert "nothing was deployed" in message.replace("\n", " ")
    # Making room took only what neither the running stack nor this release needs.
    assert _removed_tags(stack) == {_R1, _R2}, _removed(stack)


def test_room_made_before_the_pull_lets_the_deploy_go_on(stack: dict) -> None:
    result = _deploy(stack, _release_env(stack, [5 * _GIB, 30 * _GIB]), pull=True)

    assert result.returncode == 0, result.stdout + result.stderr
    calls = stack["log"].read_text(encoding="utf-8").splitlines()
    pulled_at = next(i for i, call in enumerate(calls) if " pull" in f" {call}")
    first_rmi = next((i for i, call in enumerate(calls) if call.startswith("rmi ")), None)
    assert first_rmi is not None and first_rmi < pulled_at, (
        "the disk was short before the pull, and no room was made before pulling"
    )
    assert _R3 not in _removed_tags(stack) and _R4 not in _removed_tags(stack)


def _compose_calls(stack: dict, verb: str) -> list[int]:
    """Where in the call log a `docker compose … <verb>` stands (its index, in order)."""
    calls = stack["log"].read_text(encoding="utf-8").splitlines()
    return [i for i, call in enumerate(calls) if call.startswith("compose ") and f" {verb} " in f" {call} "]


def test_a_checkout_that_builds_its_own_images_pulls_only_what_it_cannot_build(stack: dict) -> None:
    """--build: the images of other vendors are pulled, this checkout's own are built here.

    A plain pull of a service whose image is this checkout's own asks a registry for an image no
    registry has (exit 18, measured 2026-12-01); the build comes before the first `up`, so the
    store gates and the stack start on what was just built.
    """
    result = _deploy(stack, _release_env(stack, [100 * _GIB]), pull=True, options=(*_WITH_WIDGET, "--build"))

    assert result.returncode == 0, result.stdout + result.stderr
    calls = stack["log"].read_text(encoding="utf-8").splitlines()
    pulls = [calls[i] for i in _compose_calls(stack, "pull")]
    assert pulls, "the images of other vendors were not pulled"
    assert all("--ignore-buildable" in call for call in pulls), pulls
    builds = _compose_calls(stack, "build")
    ups = _compose_calls(stack, "up")
    assert builds, "this checkout's images were not built"
    assert ups and builds[0] < ups[0], "the stack came up before its images were built"


def test_an_image_built_under_its_own_name_is_built_before_the_rest(stack: dict) -> None:
    """compose builds every image at once, so one built FROM another finds the other missing.

    Measured on a clean VM, 2026-12-09: vector-service is built FROM ai-council/vector-base, and
    a single `compose build` asked Docker Hub for it ("pull access denied") — on a host that had
    built it before, the same command passed. An image compose builds under a name of its own
    (`image:` beside `build:`) is built first, alone; everything else after it.
    """
    env = {**_release_env(stack, [100 * _GIB]), "FAKE_NAMED_BUILDS": "vector-base=ai-council/vector-base:models-3"}
    result = _deploy(stack, env, options=(*_WITH_WIDGET, "--build"))

    assert result.returncode == 0, result.stdout + result.stderr
    calls = stack["log"].read_text(encoding="utf-8").splitlines()
    builds = [calls[i] for i in _compose_calls(stack, "build")]
    assert len(builds) == 2, builds
    assert builds[0].endswith(" build vector-base"), builds
    assert builds[1].endswith(" build"), builds


def test_a_build_without_a_pull_builds_and_pulls_nothing(stack: dict) -> None:
    result = _deploy(stack, _release_env(stack, [100 * _GIB]), options=(*_WITH_WIDGET, "--build"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert not _compose_calls(stack, "pull")
    assert _compose_calls(stack, "build")


@pytest.mark.parametrize("pull", [True, False], ids=["build-and-pull", "build-only"])
def test_a_build_is_refused_on_a_disk_too_full_before_anything_is_built(stack: dict, pull: bool) -> None:
    result = _deploy(stack, _release_env(stack, [5 * _GIB]), pull=pull, options=(*_WITH_WIDGET, "--build"))

    assert result.returncode == 1, result.stdout + result.stderr
    assert not _compose_calls(stack, "build")
    assert not _compose_calls(stack, "up")


def test_a_deploy_that_does_not_build_never_builds(stack: dict) -> None:
    result = _deploy(stack, _release_env(stack, [100 * _GIB]), pull=True)

    assert result.returncode == 0, result.stdout + result.stderr
    assert not _compose_calls(stack, "build")
    assert _compose_calls(stack, "pull")


def test_the_floor_is_the_operators_to_change(stack: dict) -> None:
    result = _deploy(
        stack, _release_env(stack, [5 * _GIB]), pull=True, AI_COUNCIL_DEPLOY_MIN_FREE_GB="4",
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert " pull" in " " + stack["log"].read_text(encoding="utf-8")
    assert "floor 4 GiB" in result.stdout, "the deploy did not read the operator's floor"


class TestASlowServiceDoesNotStopTheDeploy:
    """`compose up -d` gives up on a `service_healthy` dependency when its window runs out, and Docker
    goes on checking. Measured 2026-11-03: Neo4j on a loaded host said `Started.` after 124 s against a
    window of about 80 s (`knowledge/note/f8cef2d56f37446a9390fcfbcf89d4e8`). Under `set -e` this script
    stopped there, with the restore checks, the Widget provisioning and its verdict never run."""

    _SLOW = "ai-council-neo4j-1 running unhealthy;ai-council-neo4j-1 running healthy"

    def test_it_is_waited_for_and_the_deploy_ends_as_usual(self, stack: dict) -> None:
        result = _deploy(stack, FAKE_STACK_UP_FAILS="1", FAKE_STACK_ROWS=self._SLOW)

        assert result.returncode == 0, result.stdout + result.stderr
        assert "ai-council-neo4j-1" in result.stdout, "the wait names what it waits for"
        assert "Deployed. Stack status:" in result.stdout
        assert stack["log"].read_text().count("up -d --remove-orphans") == 2
        assert "WIDGET_CONNECT" not in result.stderr
        assert "up -d --no-deps --force-recreate widget-connect" in stack["log"].read_text()

    def test_a_failure_nothing_is_waiting_for_stops_it_and_says_so(self, stack: dict) -> None:
        """A port in use, a refused gate, an exited container: no amount of waiting helps."""
        result = _deploy(stack, FAKE_STACK_UP_FAILS="1", FAKE_STACK_ROWS="ai-council-neo4j-1 exited ")

        assert result.returncode == 1
        assert "The stack did not come up" in result.stderr
        assert "no container is still starting" in result.stderr
        assert "Deployed." not in result.stdout
        assert "widget-connect" not in stack["log"].read_text().replace("config --services", "")

    def test_a_service_that_never_turns_healthy_is_named(self, stack: dict) -> None:
        result = _deploy(stack, FAKE_STACK_UP_FAILS="1", FAKE_STACK_ROWS="ai-council-neo4j-1 running unhealthy")

        assert result.returncode == 1
        assert "ai-council-neo4j-1 unhealthy" in result.stderr
        assert "Deployed." not in result.stdout

    def test_a_stack_that_comes_up_at_once_is_not_asked_about(self, stack: dict) -> None:
        """CONTROL."""
        result = _deploy(stack)

        assert result.returncode == 0, result.stdout + result.stderr
        assert "{{.Health}}" not in stack["log"].read_text()


# --- What the deploy brings up -------------------------------------------------------------------
#
# The stack is docker-compose.yml, the files infrastructure/stack-compose-files names (a release
# branch names its paid compose there) and one overlay per mode. `--modes a,b` names the whole set
# (`--modes none`: no mode), and the set is remembered in infrastructure/deploy.conf; with no
# deploy.conf yet, the modes are those the running stack was created with. A deploy that left an
# overlay out would remove its services as orphans (`up --remove-orphans`).

_EXTRA = "../extra/docker-compose.extra.yml"


def _stack_up_files(stack: dict) -> list[str]:
    """The `-f` files of the deploy's `up -d --remove-orphans`, as the fake docker was called — each
    relative to the checkout's root, so a file taken from the wrong directory does not pass by name."""
    (up,) = [line for line in stack["log"].read_text().splitlines() if " up -d --remove-orphans" in f" {line} "]
    words = up.split()
    root = stack["root"].resolve()
    return [str(Path(words[i + 1]).resolve().relative_to(root)) for i, word in enumerate(words) if word == "-f"]


def _remembered(stack: dict) -> str:
    return (stack["root"] / "infrastructure" / "deploy.conf").read_text()


def _list_extra(stack: dict) -> None:
    extra = (stack["root"] / "infrastructure" / _EXTRA).resolve()
    extra.parent.mkdir(parents=True)
    extra.write_text("services: {}\n")
    (stack["root"] / "infrastructure" / "stack-compose-files").write_text(f"# the paid stack\n{_EXTRA}\n")


_BASE = "docker-compose.yml"
_WIDGET = "docker-compose.widget.yml"
_GADGET = "docker-compose.gadget.yml"
_UP_BASE = f"infrastructure/{_BASE}"
_UP_WIDGET = f"modes/{_WIDGET}"
_UP_GADGET = f"modes/{_GADGET}"


def test_a_mode_switched_on_is_brought_up_and_remembered(stack: dict) -> None:
    result = _deploy(stack)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE, _UP_WIDGET]
    assert 'MODES="widget"' in _remembered(stack)


def test_a_remembered_mode_needs_no_option(stack: dict) -> None:
    (stack["root"] / "infrastructure" / "deploy.conf").write_text('MODES="gadget"\n')

    result = _deploy(stack, options=(), FAKE_SERVICES="api-gateway state-service")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE, _UP_GADGET]


def test_without_a_remembered_choice_the_deploy_keeps_the_modes_the_stack_runs_in(stack: dict) -> None:
    """The first deploy after deploy.conf appeared must not drop Widget from a stack running it."""
    running = f"/srv/council/infrastructure/{_BASE},/srv/council/infrastructure/{_WIDGET}"

    result = _deploy(stack, options=(), FAKE_CONFIG_FILES=f"{running};{running}")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE, _UP_WIDGET]
    assert 'MODES="widget"' in _remembered(stack)


def test_a_mode_left_out_of_the_set_is_switched_off_and_forgotten(stack: dict) -> None:
    (stack["root"] / "infrastructure" / "deploy.conf").write_text('MODES="widget gadget"\n')

    result = _deploy(stack, options=("--modes", "gadget"), FAKE_SERVICES="api-gateway state-service")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE, _UP_GADGET]
    assert 'MODES="gadget"' in _remembered(stack)


def test_the_whole_set_can_be_named_in_one_word(stack: dict) -> None:
    result = _deploy(stack, options=("--modes=gadget,widget",))

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE, _UP_WIDGET, _UP_GADGET], "overlays go in the table's order"
    assert 'MODES="widget gadget"' in _remembered(stack)


def test_none_switches_every_mode_off(stack: dict) -> None:
    (stack["root"] / "infrastructure" / "deploy.conf").write_text('MODES="widget gadget"\n')

    result = _deploy(stack, options=("--modes", "none"), FAKE_SERVICES="api-gateway state-service")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE]
    assert 'MODES=""' in _remembered(stack)


def test_a_mode_there_is_none_of_is_refused_by_name(stack: dict) -> None:
    result = _deploy(stack, options=("--modes", "widget,tls"))

    assert result.returncode != 0
    assert "tls" in result.stderr and "widget gadget" in result.stderr, result.stderr
    assert " up " not in f" {stack['log'].read_text()} "


def test_with_nothing_chosen_and_nothing_running_the_stack_is_the_base(stack: dict) -> None:
    """The control: no option, no deploy.conf, no running stack, no list."""
    result = _deploy(stack, options=(), FAKE_SERVICES="api-gateway state-service")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE]


def test_a_compose_file_is_not_an_option_any_more(stack: dict) -> None:
    result = _deploy(stack, options=("-f", _BASE))

    assert result.returncode != 0
    assert "--modes" in result.stderr, "the refusal does not say what to use instead"
    assert " up " not in f" {stack['log'].read_text()} "


def test_a_file_the_checkout_lists_is_brought_up_beside_the_modes(stack: dict) -> None:
    _list_extra(stack)

    result = _deploy(stack)

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE, "extra/docker-compose.extra.yml", _UP_WIDGET]


def test_a_listed_file_that_is_not_there_stops_the_deploy_before_anything_is_touched(stack: dict) -> None:
    (stack["root"] / "infrastructure" / "stack-compose-files").write_text(f"{_EXTRA}\n")

    result = _deploy(stack)

    assert result.returncode != 0
    assert "docker-compose.extra.yml" in result.stderr
    assert " up " not in f" {stack['log'].read_text()} "


# --- Where the modes come from ----------------------------------------------------------------------
#
# The deploy script names no mode of its own: the table is the checkout's infrastructure/stack-modes.
# A source tree has none, so it offers no optional part; a release branch writes the paid ones.


def test_the_modes_and_what_they_are_come_from_the_checkout(stack: dict) -> None:
    (stack["root"] / "infrastructure" / "stack-modes").write_text(
        f"extra {_MODES_DIR}/docker-compose.extra.yml a part only this checkout has\n"
    )
    (stack["root"] / "modes" / "docker-compose.extra.yml").write_text("services: {}\n")

    result = _deploy(stack, options=("--modes", "extra"), FAKE_SERVICES="api-gateway state-service")

    assert result.returncode == 0, result.stdout + result.stderr
    assert _stack_up_files(stack) == [_UP_BASE, "modes/docker-compose.extra.yml"]
    assert 'MODES="extra"' in _remembered(stack)
    help_lines = _help(stack).stdout.splitlines()
    assert any(line.strip().startswith("extra") and "only this checkout has" in line for line in help_lines), help_lines


def test_a_checkout_without_a_mode_table_offers_no_optional_part(stack: dict) -> None:
    (stack["root"] / "infrastructure" / "stack-modes").unlink()

    refused = _deploy(stack, options=("--modes", "widget"))
    assert refused.returncode != 0
    assert "no optional" in refused.stderr, refused.stderr
    assert " up " not in f" {stack['log'].read_text()} "

    plain = _deploy(stack, options=("--modes", "none"), FAKE_SERVICES="api-gateway state-service")
    assert plain.returncode == 0, plain.stdout + plain.stderr
    assert _stack_up_files(stack) == [_UP_BASE]
    assert "no optional" in _help(stack).stdout


def test_a_chosen_mode_whose_file_is_not_there_stops_the_deploy_before_anything_is_touched(stack: dict) -> None:
    (stack["root"] / "modes" / _WIDGET).unlink()

    result = _deploy(stack)

    assert result.returncode != 0
    assert _WIDGET in result.stderr, result.stderr
    assert " up " not in f" {stack['log'].read_text()} "


@pytest.mark.parametrize(
    "line",
    [
        "lonely",
        "widget ../modes/docker-compose.widget.yml one\nwidget ../modes/docker-compose.widget.yml two",
    ],
    ids=["no-file", "named-twice"],
)
def test_a_mode_table_that_cannot_be_read_stops_the_deploy(stack: dict, line: str) -> None:
    (stack["root"] / "infrastructure" / "stack-modes").write_text(f"{line}\n")

    result = _deploy(stack)

    assert result.returncode != 0
    assert "stack-modes" in result.stderr, result.stderr
    assert " up " not in f" {stack['log'].read_text()} "


def _plain_lines(result: subprocess.CompletedProcess[str]) -> list[str]:
    return [re.sub(r"\x1b\[[0-9;]*m", "", line) for line in result.stdout.splitlines()]


def test_the_deploy_tells_a_person_its_modes_and_how_to_change_them_at_the_start_and_at_the_end(
    stack: dict,
) -> None:
    """The first lines scroll away under a long deploy; the summary after `Deployed.` is what stays
    on screen. Both name the modes in force, every mode there is, and the command that changes them."""
    (stack["root"] / "infrastructure" / "deploy.conf").write_text('MODES="widget"\n')

    result = _deploy(stack, options=())

    assert result.returncode == 0, result.stdout + result.stderr
    lines = _plain_lines(result)
    hints = [i for i, line in enumerate(lines) if "Modes: widget" in line]
    deployed = next(i for i, line in enumerate(lines) if "Deployed. Stack status:" in line)
    assert len(hints) == 2 and hints[0] < deployed < hints[1], lines
    for i in hints:
        hint = " ".join(lines[i : i + 2])
        assert "widget,gadget" in hint, hint
        assert "--modes none" in hint and "deploy-stack.sh --modes" in hint, hint
    assert "Widget:" in lines[-1], "the Widget verdict is no longer the last line"


# --- The help a person reads -----------------------------------------------------------------------


def _help(stack: dict) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 — fixed argv
        ["bash", str(stack["root"] / "scripts" / "deploy-stack.sh"), "--help"],
        capture_output=True, text=True, env=stack["env"], timeout=30, check=False,
    )


def test_the_help_says_what_the_deploy_does_and_how_to_choose_its_modes(stack: dict) -> None:
    result = _help(stack)

    assert result.returncode == 0, result.stderr
    text = result.stdout
    assert text.startswith("Usage: scripts/deploy-stack.sh [--modes LIST] [--no-pull]"), text[:200]
    for words in ("--modes LIST", "--no-pull", "--help", '"none"', "infrastructure/deploy.conf", "Examples:"):
        assert words in text, f"the help does not say {words!r}:\n{text}"
    for mode, meaning in (("widget", "Widget"), ("gadget", "endpoints")):
        line = next((line for line in text.splitlines() if line.strip().startswith(mode)), "")
        assert meaning in line, f"the help does not say what the {mode} mode is:\n{text}"
    assert "WHY THIS EXISTS" not in text, "the help prints the developers' notes, not a help"
    assert stack["log"].read_text() == "", "--help ran docker"


def test_the_help_names_the_modes_a_plain_deploy_would_use(stack: dict) -> None:
    (stack["root"] / "infrastructure" / "deploy.conf").write_text('MODES="widget gadget"\n')

    text = _help(stack).stdout

    assert "Now: widget,gadget" in text, text


def test_the_help_says_when_no_modes_were_chosen_yet(stack: dict) -> None:
    """The control for the line above: with no deploy.conf there is no choice to name."""
    text = _help(stack).stdout

    assert "Now: not chosen yet" in text, text


_DEPLOY_RELEASE = "release-2026-12-14-1200"
_DEPLOY_OLD = "release-2026-11-13-2015-x86-64-v2"
_DEPLOY_REGISTRY = "registry.example/ai-council"


def _release_ref(tag: str) -> str:
    return f"{_DEPLOY_REGISTRY}/api-gateway:{tag}"


def _running_both_modes(root: Path) -> str:
    return ";".join(
        [str(root / "infrastructure" / "docker-compose.yml"), str(root / "modes" / "docker-compose.widget.yml")]
    )


def test_a_repeat_on_the_release_already_running_deploys_nothing(stack: dict) -> None:
    running = _release_ref(_DEPLOY_RELEASE)
    result = _deploy(
        stack,
        pull=True,
        FAKE_INCOMING_IMAGES=running,
        FAKE_RUNNING_IMAGES=running,
        FAKE_CONFIG_FILES=_running_both_modes(stack["root"]),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert f"already runs {_DEPLOY_RELEASE}" in result.stdout
    log = stack["log"].read_text(encoding="utf-8").splitlines()
    assert not any(line.endswith(" up -d --remove-orphans") for line in log), "a repeat redeployed the stack"
    assert not any(line.rstrip().endswith(" pull") for line in log), "a repeat pulled images"


def test_another_release_still_deploys(stack: dict) -> None:
    result = _deploy(
        stack,
        pull=True,
        FAKE_INCOMING_IMAGES=_release_ref(_DEPLOY_RELEASE),
        FAKE_RUNNING_IMAGES=_release_ref(_DEPLOY_OLD),
        FAKE_CONFIG_FILES=_running_both_modes(stack["root"]),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    log = stack["log"].read_text(encoding="utf-8").splitlines()
    assert any(line.endswith(" up -d --remove-orphans") for line in log)
    assert any(line.rstrip().endswith(" pull") for line in log)


def test_a_changed_mode_set_still_deploys_the_same_release(stack: dict) -> None:
    running = _release_ref(_DEPLOY_RELEASE)
    result = _deploy(
        stack,
        options=("--modes", "widget,gadget"),
        FAKE_INCOMING_IMAGES=running,
        FAKE_RUNNING_IMAGES=running,
        FAKE_CONFIG_FILES=_running_both_modes(stack["root"]),
    )

    assert result.returncode == 0, result.stdout + result.stderr
    assert any(
        line.endswith(" up -d --remove-orphans") for line in stack["log"].read_text(encoding="utf-8").splitlines()
    )
