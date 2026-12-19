"""scripts/quickstart.sh: the first run writes the first values and deploys; a later run deploys again
and changes nothing it already wrote.

The script is RUN, in a temporary repository root holding what it reads: itself, the real
env_reconcile.py (the one writer of .env), the real scripts/lib/stack-steps.sh and a recording
stand-in for scripts/deploy-stack.sh — the deploy road has its own tests; what is asserted here is
what quickstart hands it. docker is a fake on PATH: it answers `info` and `compose version`, and
records the readiness probe `compose ... exec` asks of the gateway.

What is asserted is what a person and the next run see:
* the first run writes the administrator, a generated password, the projects directory, the UI
  address and the image coordinates into infrastructure/.env, lists docker-compose.images.yml in
  stack-compose-files, calls the deploy, and prints the address and the sign-in;
* a second run asks nothing, keeps the password and every first value, takes a new --tag, does
  not list an overlay twice, and calls the same deploy;
* without image coordinates, or on a compose too old to read `!reset`, nothing is deployed;
* a deploy that stops makes quickstart stop with its code, without "AI Council is up";
* readiness is asked of this stack's own gateway, through compose with the stack's files — not of
  whatever answers a port on the host; "up" waits for every service behind the gateway to listen,
  and one that never does is named when quickstart stops;
* --from-source lists no images overlay (taking out the line an install on images wrote), needs no
  registry, hands the deploy --build and names `git pull` as the update; it is refused with image
  options, and where there is no service source to build.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]

_FAKE_DOCKER = r"""#!/usr/bin/env bash
case "$*" in
  info) exit 0 ;;
  "compose version --short") echo "${FAKE_COMPOSE_VERSION:-2.32.4}" ;;
  # Every service the stack's files define, then the ones this stack runs (FAKE_SWITCHED_OFF left out).
  "compose "*" --profile * config --services") printf '%s\n' api-gateway orchestrator ${FAKE_SWITCHED_OFF:-} ;;
  "compose "*" config --services") printf '%s\n' api-gateway orchestrator ;;
  "compose "*" exec -T api-gateway "*)
    args="$*"; echo "${args//$'\n'/ }" >> "$PROBE_LOG"
    sleep "${FAKE_PROBE_SECONDS:-0}"
    # The first FAKE_NOT_READY_ROUNDS probes answer as a stack whose orchestrator does not listen yet.
    if (( $(wc -l < "$PROBE_LOG") <= ${FAKE_NOT_READY_ROUNDS:-0} )); then echo orchestrator; exit 1; fi
    exit "${FAKE_GATEWAY_RC:-0}" ;;
  *) echo "fake docker: unexpected: $*" >&2; exit 1 ;;
esac
"""

# Answers like a host port held by ANOTHER stack: always ready.
_FAKE_CURL = "#!/usr/bin/env bash\nexit 0\n"

# Records each call: its arguments, then the .env and stack-compose-files as the deploy found them.
_RECORDING_DEPLOY = r"""#!/usr/bin/env bash
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
{
  echo "ARGS:$*"
  echo "STACK:$(grep -v '^#' "$root/infrastructure/stack-compose-files" | tr '\n' ' ')"
} >> "$DEPLOY_LOG"
exit "${FAKE_DEPLOY_RC:-0}"
"""


@pytest.fixture
def checkout(tmp_path: Path) -> dict:
    root = tmp_path / "repo"
    (root / "scripts").mkdir(parents=True)
    (root / "infrastructure").mkdir()
    (root / "scripts" / "lib").mkdir()
    for name in ("docker-compose.yml", "docker-compose.images.yml", "docker-compose.tls.yml"):
        (root / "infrastructure" / name).write_text("services: {}\n", encoding="utf-8")
    shutil.copy(_REPO / "scripts" / "quickstart.sh", root / "scripts" / "quickstart.sh")
    shutil.copy(_REPO / "scripts" / "env_reconcile.py", root / "scripts" / "env_reconcile.py")
    for lib in ("stack-steps.sh", "host-workers.sh"):
        shutil.copy(_REPO / "scripts" / "lib" / lib, root / "scripts" / "lib" / lib)
    deploy = root / "scripts" / "deploy-stack.sh"
    deploy.write_text(_RECORDING_DEPLOY, encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in (("docker", _FAKE_DOCKER), ("curl", _FAKE_CURL)):
        (bin_dir / name).write_text(body, encoding="utf-8")
        (bin_dir / name).chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    env = {key: value for key, value in os.environ.items() if not key.startswith(("AIC_", "AI_COUNCIL_"))}
    env.update(
        PATH=f"{bin_dir}:{os.environ['PATH']}",
        HOME=str(home),
        DEPLOY_LOG=str(tmp_path / "deploy.log"),
        PROBE_LOG=str(tmp_path / "probe.log"),
    )
    return {
        "root": root,
        "env": env,
        "deploy_log": tmp_path / "deploy.log",
        "probe_log": tmp_path / "probe.log",
        "home": home,
    }


def _run(checkout: dict, *args: str, **env: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        # The host processes have tests of their own; here they would reach this machine's claude.
        ["bash", str(checkout["root"] / "scripts" / "quickstart.sh"), *args, "--no-host-workers"],
        env={**checkout["env"], **env},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def _env_file(checkout: dict) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in (checkout["root"] / "infrastructure" / ".env").read_text().splitlines():
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            values[key] = value
    return values


def _deploys(checkout: dict) -> list[str]:
    log = checkout["deploy_log"]
    return log.read_text().splitlines() if log.exists() else []


def test_the_first_run_writes_the_first_values_and_deploys(checkout: dict) -> None:
    result = _run(checkout, "--registry", "registry.example/ai-council", "--tag", "r1")
    assert result.returncode == 0, result.stdout + result.stderr

    values = _env_file(checkout)
    assert values["AI_COUNCIL_SEED_ADMIN_EMAIL"] == "admin@ai-council.local"
    password = values["AI_COUNCIL_SEED_ADMIN_PASSWORD"]
    assert len(password) >= 16 and password != "admin"
    assert values["AI_COUNCIL_PROJECTS_DIR"] == f"{checkout['home']}/ai-council/projects"
    assert Path(values["AI_COUNCIL_PROJECTS_DIR"]).is_dir()
    assert values["AI_COUNCIL_UI_BASE_URL"] == "http://localhost"
    assert values["AI_COUNCIL_IMAGE_REGISTRY"] == "registry.example/ai-council"
    assert values["AI_COUNCIL_IMAGE_TAG"] == "r1"
    assert oct((checkout["root"] / "infrastructure" / ".env").stat().st_mode & 0o777) == "0o600"

    assert _deploys(checkout) == ["ARGS:", "STACK:docker-compose.images.yml "]
    assert "AI Council is up." in result.stdout
    assert f"admin@ai-council.local / {password}" in result.stdout


def test_a_second_run_keeps_what_the_first_wrote_and_takes_a_new_tag(checkout: dict) -> None:
    first = _run(checkout, "--registry", "registry.example/ai-council", "--tag", "r1")
    assert first.returncode == 0, first.stdout + first.stderr
    before = _env_file(checkout)

    second = _run(checkout, "--tag", "r2", AIC_ADMIN_EMAIL="someone@else.example")
    assert second.returncode == 0, second.stdout + second.stderr

    after = _env_file(checkout)
    assert after == {**before, "AI_COUNCIL_IMAGE_TAG": "r2"}
    assert "existing install" in second.stdout
    assert _deploys(checkout) == ["ARGS:", "STACK:docker-compose.images.yml "] * 2


def test_answers_come_from_the_environment(checkout: dict, tmp_path: Path) -> None:
    projects = tmp_path / "code"
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        AIC_ADMIN_EMAIL="owner@example.com",
        AIC_PROJECTS_DIR=str(projects),
        AIC_UI_BASE_URL="http://council.example:8080/",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert values["AI_COUNCIL_SEED_ADMIN_EMAIL"] == "owner@example.com"
    assert values["AI_COUNCIL_PROJECTS_DIR"] == str(projects)
    assert values["AI_COUNCIL_UI_BASE_URL"] == "http://council.example:8080"


def test_a_remote_address_derives_the_preview_domain_and_names_the_dns_record(checkout: dict) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        AIC_UI_BASE_URL="http://council.example.com",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert values["AI_COUNCIL_PREVIEW_DOMAIN"] == "preview.council.example.com"
    said = result.stdout + result.stderr
    assert "*.preview.council.example.com" in said
    assert "http://<task>.preview.council.example.com:8081/" in said


def test_the_preview_domain_can_be_answered_like_the_first_three_values(checkout: dict) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        AIC_UI_BASE_URL="http://council.example.com",
        AIC_PREVIEW_DOMAIN="preview.tasks.example.net",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert values["AI_COUNCIL_PREVIEW_DOMAIN"] == "preview.tasks.example.net"
    assert "*.preview.tasks.example.net" in (result.stdout + result.stderr)


def test_a_remote_https_address_derives_the_domain_without_inventing_preview_tls(checkout: dict) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        AIC_UI_BASE_URL="https://council.example.com",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert values["AI_COUNCIL_PREVIEW_DOMAIN"] == "preview.council.example.com"
    # acme needs a DNS provider token the address cannot carry; internal is blocked in an iframe.
    assert "AI_COUNCIL_PREVIEW_TLS_MODE" not in values
    said = result.stdout + result.stderr
    assert "*.preview.council.example.com" in said
    assert "acme" in said, "an HTTPS page needs preview TLS for the embedded frame, and the person is told"


def test_an_ip_address_keeps_previews_local_and_says_how_to_enable_them(checkout: dict) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        AIC_UI_BASE_URL="http://192.0.2.10",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert "AI_COUNCIL_PREVIEW_DOMAIN" not in values
    said = result.stdout + result.stderr
    assert "AI_COUNCIL_PREVIEW_DOMAIN" in said
    assert "IP address" in said


def test_an_ip_address_takes_a_named_preview_domain_and_names_its_dns_record(checkout: dict) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        AIC_UI_BASE_URL="http://192.0.2.10",
        AIC_PREVIEW_DOMAIN="preview.example.com",
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert values["AI_COUNCIL_PREVIEW_DOMAIN"] == "preview.example.com"
    assert "*.preview.example.com" in (result.stdout + result.stderr)


def test_a_local_address_leaves_previews_as_they_were(checkout: dict) -> None:
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1")
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert "AI_COUNCIL_PREVIEW_DOMAIN" not in values
    assert "preview." not in result.stdout + result.stderr


@pytest.mark.parametrize(
    "answered",
    ["http://preview.example.com", "*.preview.example.com", "preview example", "preview..example"],
)
def test_a_preview_domain_that_is_not_a_dns_name_stops_before_deploying(checkout: dict, answered: str) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        AIC_UI_BASE_URL="http://council.example.com",
        AIC_PREVIEW_DOMAIN=answered,
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "preview domain" in result.stderr
    assert _deploys(checkout) == []
    env_file = checkout["root"] / "infrastructure" / ".env"
    assert not env_file.exists() or "=" not in env_file.read_text()


def test_https_lists_its_overlay_and_absolute_paths(checkout: dict, tmp_path: Path) -> None:
    (tmp_path / "cert.pem").write_text("cert")
    (tmp_path / "key.pem").write_text("key")
    result = subprocess.run(
        [
            "bash",
            str(checkout["root"] / "scripts" / "quickstart.sh"),
            "--registry",
            "r.example/x",
            "--tag",
            "r1",
            "--no-pull",
            "--tls-cert",
            "cert.pem",
            "--tls-key",
            "key.pem",
            "--no-host-workers",
        ],
        env=checkout["env"],
        cwd=tmp_path,
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    values = _env_file(checkout)
    assert values["AI_COUNCIL_UI_TLS_CERT"] == str(tmp_path / "cert.pem")
    assert values["AI_COUNCIL_UI_TLS_KEY"] == str(tmp_path / "key.pem")
    assert values["AI_COUNCIL_UI_BASE_URL"] == "https://localhost"
    assert _deploys(checkout) == ["ARGS:--no-pull", "STACK:docker-compose.images.yml docker-compose.tls.yml "]


def test_without_image_coordinates_nothing_is_deployed(checkout: dict) -> None:
    result = _run(checkout, "--tag", "r1")
    assert result.returncode == 1
    assert "no image registry" in result.stderr
    assert _deploys(checkout) == []


def test_a_compose_too_old_for_reset_is_refused_before_anything_is_written(checkout: dict) -> None:
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1", FAKE_COMPOSE_VERSION="v2.20.2")
    assert result.returncode == 1
    assert "older than 2.24.0" in result.stderr
    assert not (checkout["root"] / "infrastructure" / ".env").exists()
    assert _deploys(checkout) == []


def test_a_deploy_that_stops_stops_quickstart(checkout: dict) -> None:
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1", FAKE_DEPLOY_RC="1")
    assert result.returncode == 1
    assert "the deploy stopped" in result.stderr
    assert "AI Council is up." not in result.stdout


def test_readiness_is_asked_of_this_stack_s_own_gateway(checkout: dict) -> None:
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1")
    assert result.returncode == 0, result.stdout + result.stderr

    stack = checkout["root"] / "infrastructure"
    probes = checkout["probe_log"].read_text().splitlines() if checkout["probe_log"].exists() else []
    assert probes, "readiness was not asked of the stack's gateway (a host port answers for any stack on it)"
    assert probes[0].startswith(
        f"compose --project-directory {stack} -f {stack}/docker-compose.yml "
        f"-f {stack}/docker-compose.images.yml exec -T api-gateway "
    ), probes[0]
    assert "/health/ready" in probes[0]
    # What runs in the gateway is the stack's own probe: every pooled service must accept a connection.
    assert "socket.create_connection" in probes[0], probes[0]


def test_up_is_said_only_once_the_services_behind_the_gateway_listen(checkout: dict) -> None:
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1", FAKE_NOT_READY_ROUNDS="1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "AI Council is up." in result.stdout
    assert len(checkout["probe_log"].read_text().splitlines()) == 2


def test_a_service_that_never_listens_is_named_and_stops_quickstart(checkout: dict) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        FAKE_NOT_READY_ROUNDS="99",
        AI_COUNCIL_QUICKSTART_READY_SECONDS="0",
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "Not accepting connections yet:\n  orchestrator" in result.stderr
    assert "AI Council is up." not in result.stdout


def test_services_this_stack_does_not_run_are_handed_to_the_probe_and_named(checkout: dict) -> None:
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1", FAKE_SWITCHED_OFF="forge-service rag-service")
    assert result.returncode == 0, result.stdout + result.stderr

    probes = checkout["probe_log"].read_text().splitlines()
    assert probes[0].endswith("/health/ready forge-service rag-service"), probes[0]
    assert "forge-service, rag-service" in result.stdout


def test_a_stack_that_runs_every_service_hands_the_probe_none(checkout: dict) -> None:
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1")
    assert result.returncode == 0, result.stdout + result.stderr
    assert checkout["probe_log"].read_text().splitlines()[0].endswith("/health/ready")
    assert "does not run" not in result.stdout


def test_the_wait_is_measured_by_the_clock_not_by_the_pauses(checkout: dict) -> None:
    """A probe slower than the whole window: the window is spent after the first one.

    Counting only the pauses, a probe that takes tens of seconds (names that resolve nowhere)
    stretched "300 s" to about 23 minutes on the open-tree leg's stack (2026-12-02).
    """
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        FAKE_NOT_READY_ROUNDS="99",
        FAKE_PROBE_SECONDS="3",
        AI_COUNCIL_QUICKSTART_READY_SECONDS="2",
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert len(checkout["probe_log"].read_text().splitlines()) == 1


def test_a_gateway_that_never_answers_stops_quickstart(checkout: dict) -> None:
    result = _run(
        checkout,
        "--registry",
        "r.example/x",
        "--tag",
        "r1",
        FAKE_GATEWAY_RC="1",
        AI_COUNCIL_QUICKSTART_READY_SECONDS="0",
    )
    assert result.returncode == 1, result.stdout + result.stderr
    assert "api-gateway (its container did not answer)" in result.stderr
    assert "AI Council is up." not in result.stdout


# MemTotal as the kernel reports it: an 8 GB virtual machine (multipass, 2026-12-01) shows
# 7935 MiB, because the kernel keeps part of the memory for itself; a 4 GB one shows 3.8 GiB.
_MEMTOTAL_8_GB_MACHINE_KB = 8_125_440
_MEMTOTAL_4_GB_MACHINE_KB = 3_984_588


@pytest.mark.parametrize(
    ("memtotal_kb", "warned"),
    [(_MEMTOTAL_8_GB_MACHINE_KB, False), (_MEMTOTAL_4_GB_MACHINE_KB, True)],
    ids=["8-GB-machine", "4-GB-machine"],
)
def test_the_memory_warning_reads_the_machine_as_it_was_sold(
    checkout: dict, tmp_path: Path, memtotal_kb: int, warned: bool
) -> None:
    meminfo = tmp_path / "meminfo"
    meminfo.write_text(f"MemTotal:       {memtotal_kb} kB\nMemFree:        1000 kB\n", encoding="utf-8")
    result = _run(checkout, "--registry", "r.example/x", "--tag", "r1", AI_COUNCIL_QUICKSTART_MEMINFO=str(meminfo))
    assert result.returncode == 0, result.stdout + result.stderr
    said = [line for line in result.stdout.splitlines() if "of memory" in line]
    assert bool(said) is warned, said or result.stdout


def _with_source(checkout: dict) -> None:
    """A clone of the repository: it holds the services' source, which the unpacked set does not."""
    (checkout["root"] / "services").mkdir()
    (checkout["root"] / ".git").mkdir()


def test_from_source_builds_every_image_here_and_needs_no_registry(checkout: dict) -> None:
    _with_source(checkout)
    result = _run(checkout, "--from-source")
    assert result.returncode == 0, result.stdout + result.stderr

    # No images overlay: compose builds what docker-compose.yml builds, and the deploy is told to.
    assert _deploys(checkout) == ["ARGS:--build", "STACK:"]
    values = _env_file(checkout)
    assert "AI_COUNCIL_IMAGE_REGISTRY" not in values
    assert "AI_COUNCIL_IMAGE_TAG" not in values
    assert values["AI_COUNCIL_SEED_ADMIN_PASSWORD"]
    assert "AI Council is up." in result.stdout
    assert "Update:        git pull, then scripts/quickstart.sh --from-source" in result.stdout


def test_an_install_on_images_moves_to_source_and_keeps_its_settings(checkout: dict) -> None:
    _with_source(checkout)
    first = _run(checkout, "--registry", "r.example/x", "--tag", "r1")
    assert first.returncode == 0, first.stdout + first.stderr
    before = _env_file(checkout)

    second = _run(checkout, "--from-source")
    assert second.returncode == 0, second.stdout + second.stderr
    assert _deploys(checkout)[2:] == ["ARGS:--build", "STACK:"]
    assert _env_file(checkout) == before


def test_from_source_with_image_coordinates_is_refused_before_anything_is_written(checkout: dict) -> None:
    _with_source(checkout)
    for extra in (("--tag", "r1"), ("--registry", "r.example/x"), ("--no-pull",)):
        result = _run(checkout, "--from-source", *extra)
        assert result.returncode == 1, (extra, result.stdout + result.stderr)
        assert "--from-source builds the images here" in result.stderr, result.stderr
    assert not (checkout["root"] / "infrastructure" / ".env").exists()
    assert _deploys(checkout) == []


def test_from_source_needs_the_source(checkout: dict) -> None:
    """The set scripts/install.sh unpacks carries no service source: nothing there to build."""
    result = _run(checkout, "--from-source")
    assert result.returncode == 1, result.stdout + result.stderr
    assert "clone of the repository" in result.stderr
    assert not (checkout["root"] / "infrastructure" / ".env").exists()
    assert _deploys(checkout) == []


def test_without_image_coordinates_the_refusal_names_the_source_road(checkout: dict) -> None:
    _with_source(checkout)
    result = _run(checkout)
    assert result.returncode == 1
    assert "--from-source" in result.stderr
    assert _deploys(checkout) == []


def test_the_update_it_names_is_the_road_this_install_came_by(checkout: dict) -> None:
    unpacked = _run(checkout, "--registry", "registry.example/ai-council", "--tag", "r1")
    assert unpacked.returncode == 0, unpacked.stdout + unpacked.stderr
    # Unpacked by scripts/install.sh, there is no checkout to pull: the update unpacks the next release.
    assert f"Update:        {checkout['root']}/scripts/install.sh --tag <new release>" in unpacked.stdout
    # Its host processes are built from what the stack serves (OC-7.11): asked of the same install.sh.
    hint = f"{checkout['root']}/scripts/install.sh --host-workers"
    assert f"  Chat, workspace tasks, knowledge review: {hint}" in unpacked.stdout

    (checkout["root"] / ".git").mkdir()
    cloned = _run(checkout)
    assert cloned.returncode == 0, cloned.stdout + cloned.stderr
    assert "Update:        scripts/quickstart.sh --tag <new release>" in cloned.stdout
    assert "  Chat, workspace tasks, knowledge review: scripts/quickstart.sh --host-workers" in cloned.stdout
