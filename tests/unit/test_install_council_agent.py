"""Conformance tests for T3.7 council-agent install artefacts.

Covers what Python unit tests can meaningfully assert about shell /
systemd deliverables:

* The install script parses under ``bash -n`` (syntax check — the
  closest drop-in for shellcheck, which is not guaranteed in CI).
* The systemd unit the installer writes carries the hardening directives the
  deployment runbook promises, and runs the agent from the runtime Council
  serves (RN-D25).
* ``council-agent.env.example`` mentions every ``AI_COUNCIL_AGENT_`` setting that
  ``council_agent.config.Settings`` requires the operator to set OR
  explicitly surfaces as an overridable knob.
* The api-gateway ``_install_command`` URL ends with the exact
  filename of the install script — a rename on one side must not
  silently break the UI-to-VM bootstrap flow.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.council_hooks_program import program as council_hooks_program

_REPO_ROOT = Path(__file__).resolve().parents[2]
_SCRIPT = _REPO_ROOT / "infrastructure" / "scripts" / "install-council-agent.sh"
_ENV_EXAMPLE = _REPO_ROOT / "infrastructure" / "scripts" / "council-agent.env.example"
_VMS_ROUTE = (
    _REPO_ROOT
    / "services"
    / "api-gateway"
    / "src"
    / "api_gateway"
    / "routes"
    / "vms.py"
)



def _unit_text() -> str:
    """The unit the installer writes — its heredoc is the only copy a VM ever gets."""
    body = _SCRIPT.read_text()
    start = body.index("cat > \"${unit_file}\" <<'EOF'\n") + len("cat > \"${unit_file}\" <<'EOF'\n")
    return body[start:body.index("\nEOF\n", start)]


# ---------------------------------------------------------------------------
# Install script
# ---------------------------------------------------------------------------


class TestInstallScript:
    def test_script_exists_and_is_executable(self) -> None:
        assert _SCRIPT.is_file()
        # Permissions: +x bit (mode masks out file-type bits above
        # the mask, so this is safe for any Unix file).
        assert _SCRIPT.stat().st_mode & 0o111, (
            "install script must be executable"
        )

    def test_bash_syntax_clean(self) -> None:
        """``bash -n`` — drop-in for shellcheck when shellcheck is absent."""
        result = subprocess.run(
            ["bash", "-n", str(_SCRIPT)],
            capture_output=True, text=True, check=False,
        )
        assert result.returncode == 0, (
            f"bash -n failed: stderr={result.stderr!r}"
        )

    def test_the_install_leaves_the_operators_directory_first(self, tmp_path: Path) -> None:
        """The installer runs ``git`` as the service user, and git refuses to start
        in a directory it cannot read (``fatal: failed to stat '<cwd>'``). The
        one-liner runs from wherever the operator stands — a directory under a home
        the service user cannot search (Ubuntu 24.04 homes are 0750, /root is
        0700) stopped the install after the hooks (live multipass run from
        /root/rn7, 2026-10-31). Driven here: the preamble, everything before the
        first helper, must leave the caller's directory."""
        body = _SCRIPT.read_text()
        preamble = body.split("\n# ---- Helpers", 1)[0]
        result = subprocess.run(
            ["bash", "-c", preamble + "\npwd"],
            capture_output=True, text=True, check=False, cwd=tmp_path,
        )
        assert result.returncode == 0, result.stderr
        assert result.stdout.strip() == "/", (
            "the installer still runs from the operator's directory, which the "
            f"service user may not read: {result.stdout.strip()!r}"
        )
        first_as_agent = body.index('sudo -u "${SERVICE_USER}"')
        assert len(preamble) < first_as_agent

    def test_strict_mode_enabled(self) -> None:
        """No silent failures on unset vars or pipeline errors."""
        body = _SCRIPT.read_text()
        assert "set -euo pipefail" in body

    def test_requires_api_token_and_council_host(self) -> None:
        """Script must fail loud when the caller forgot to provide the
        two mandatory env vars — matches the runbook's documented exit
        code 20.
        """
        body = _SCRIPT.read_text()
        assert "AI_COUNCIL_API_TOKEN" in body
        assert "COUNCIL_HOST" in body
        # Fail-fast exit code for missing env documented in the header.
        assert 'fail "AI_COUNCIL_API_TOKEN env var is required' in body
        assert 'fail "COUNCIL_HOST env var is required' in body

    def test_translates_api_token_to_agent_env_var(self) -> None:
        """The UI mints ``AI_COUNCIL_API_TOKEN``; the agent reads
        ``AI_COUNCIL_AGENT_JWT_TOKEN``.  The script owns the rename.
        """
        body = _SCRIPT.read_text()
        # The rendered config.env line carries the translated name.
        assert "AI_COUNCIL_AGENT_JWT_TOKEN=${AI_COUNCIL_API_TOKEN}" in body

    def test_writes_auto_detected_vm_host_env_var(self) -> None:
        """T10.4.followup-b.2 — the script must (a) auto-detect the
        outbound IP via ``ip route get`` and (b) write the result as
        ``AI_COUNCIL_AGENT_VM_HOST=...`` to config.env.  Pinning both
        steps so a future refactor of Phase 5 doesn't accidentally
        drop the heartbeat-propagation hand-off the agent depends on.
        """
        body = _SCRIPT.read_text()
        # IP detection: kernel-route src extraction.  Tolerate awk
        # whitespace variations but require the literal anchors.
        assert "ip route get 1.1.1.1" in body
        # The detected value lands in config.env under the agent's
        # env-var prefix so pydantic-settings picks it up at boot.
        assert "AI_COUNCIL_AGENT_VM_HOST=${detected_vm_host}" in body

    def test_the_runtime_is_installed_blue_green(self) -> None:
        """T-VMU, RN-D25, OC-7.3: the install stages the runtime Council's manifest names
        — downloaded and verified, unpacked or built beside whatever runs, smoke-tested
        with its own Python — then swaps ``current`` atomically. Staging is the lib's
        one routine, the one the updater uses, so a failed download, unpack or build
        never touches the live agent; the lib's own tests drive it."""
        body = _SCRIPT.read_text()
        order = [body.index("cav_stage_runtime "), body.index("cav_make_current ")]
        assert order == sorted(order), "stage → swap, in that order"
        for step in ("cav_fetch_piece ", "cav_unpack_runtime ", "cav_smoke_runtime "):
            assert step not in body, f"{step.strip()} belongs to the lib's staging, not a second copy here"
        assert "rm -rf \"${venv}\"" not in body

    def test_tasks_run_on_the_vm_by_default(self) -> None:
        """RN-D26: the default needs nothing but Council. Model B pulls docker,
        sysbox and the workspace image's bases from the internet, so it runs only
        when asked for."""
        body = _SCRIPT.read_text()
        assert 'WORKSPACE_CONTAINER_MODE="${WORKSPACE_CONTAINER_MODE:-host}"' in body
        assert "WORKSPACE_CONTAINER_MODE:-sysbox" not in body

    def test_restarts_service_at_the_end(self) -> None:
        """``systemctl enable --now`` is a no-op on an already-active
        unit; an explicit restart guarantees the new runtime is loaded.
        """
        body = _SCRIPT.read_text()
        assert "systemctl restart council-agent" in body

    def test_work_tree_under_var_lib_not_home(self) -> None:
        """Regression for the ProtectHome=yes gotcha: the work tree
        must live under /var/lib/council-agent so ``ReadWritePaths``
        can expose it.  A directory create under /home/council-agent/
        would silently break on first task clone.
        """
        body = _SCRIPT.read_text()
        assert "/var/lib/council-agent/dev" in body
        # Exact negative match — no install -d ... /home/...
        assert "install -d" in body
        assert "/home/${SERVICE_USER}/dev" not in body
        assert "/home/council-agent/dev" not in body


def _preamble_setting(name: str, config_dir: Path, **env: str) -> str:
    """The value the installer's real preamble settles on for ``name``."""
    preamble = _SCRIPT.read_text().split("\n# ---- Helpers", 1)[0]
    result = subprocess.run(
        ["bash", "-c", f'{preamble}\nprintf "%s" "${{{name}}}"'],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "CONFIG_DIR": str(config_dir), **env},
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


def _render_config(config_dir: Path, **env: str) -> dict[str, str]:
    """Run the installer's real ``config.env`` step and return what it left on disk.

    The block is lifted from the script rather than restated, so a change to how the
    file is written is what these tests judge. Everything around it (root, the service
    group) is a stand-in: only the file's content is the question.
    """
    body = _SCRIPT.read_text()
    block = body[body.index('config_file="${CONFIG_DIR}/config.env"') : body.index('log "wrote ${config_file}"')]
    preamble = body.split("\n# ---- Helpers", 1)[0]
    script = "\n".join(
        [
            preamble,
            'log() { :; }',
            'chown() { :; }',
            'SERVICE_GROUP=council-agent',
            'AGENT_GRPC_PORT=50100',
            'detected_vm_host=10.0.0.5',
            'AI_COUNCIL_API_TOKEN=token-new',
            'COUNCIL_HOST=council.example',
            block,
        ]
    )
    result = subprocess.run(
        ["bash", "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={"PATH": "/usr/bin:/bin", "CONFIG_DIR": str(config_dir), **env},
    )
    assert result.returncode == 0, result.stderr
    rendered = (config_dir / "config.env").read_text()
    pairs = [line.split("=", 1) for line in rendered.splitlines() if line and not line.startswith("#")]
    assert len({key for key, _ in pairs}) == len(pairs), f"a setting is written twice:\n{rendered}"
    return dict(pairs)


class TestAReinstallKeepsWhatTheVmHas:
    """Re-running the installer is the documented way onto the runtime archive for a VM
    installed from wheels, so it must not cost that VM its setup. INSTALL §11 told the
    operator to write the model gateway into ``config.env``, and this script used to
    regenerate the file whole: the agent silently lost its model. The default mode moved
    from sysbox to host (RN-D26), so a re-run also moved an existing VM's tasks out of
    their containers without anyone asking."""

    def test_a_setting_the_operator_added_survives(self, tmp_path: Path) -> None:
        (tmp_path / "config.env").write_text(
            "# Generated by install-council-agent.sh\n"
            "AI_COUNCIL_AGENT_JWT_TOKEN=token-old\n"
            "ANTHROPIC_BASE_URL=http://gateway.internal:4000\n"
            "ANTHROPIC_AUTH_TOKEN=gateway-secret\n"
        )
        config = _render_config(tmp_path)
        assert config["ANTHROPIC_BASE_URL"] == "http://gateway.internal:4000"
        assert config["ANTHROPIC_AUTH_TOKEN"] == "gateway-secret"

    def test_what_the_installer_writes_is_replaced_not_duplicated(self, tmp_path: Path) -> None:
        """The control: carrying everything over would keep a revoked token and an old
        Council address, and systemd would read whichever came last."""
        (tmp_path / "config.env").write_text(
            "AI_COUNCIL_AGENT_JWT_TOKEN=token-old\n"
            "AI_COUNCIL_AGENT_COUNCIL_HOST=old.example:50100\n"
            "AI_COUNCIL_AGENT_VM_HOST=10.0.0.1\n"
        )
        config = _render_config(tmp_path)
        assert config["AI_COUNCIL_AGENT_JWT_TOKEN"] == "token-new"
        assert config["AI_COUNCIL_AGENT_COUNCIL_HOST"] == "council.example:50100"
        assert config["AI_COUNCIL_AGENT_VM_HOST"] == "10.0.0.5"

    def test_a_first_install_writes_only_its_own_settings(self, tmp_path: Path) -> None:
        config = _render_config(tmp_path)
        assert config["AI_COUNCIL_AGENT_JWT_TOKEN"] == "token-new"
        assert config["AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE"] == "host"
        assert "ANTHROPIC_BASE_URL" not in config

    def test_a_vm_keeps_the_mode_its_tasks_run_in(self, tmp_path: Path) -> None:
        (tmp_path / "config.env").write_text("AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE=sysbox\n")
        assert _preamble_setting("WORKSPACE_CONTAINER_MODE", tmp_path) == "sysbox"
        assert _render_config(tmp_path)["AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE"] == "sysbox"

    def test_asking_for_a_mode_outranks_the_one_on_disk(self, tmp_path: Path) -> None:
        """The way out for a VM that can no longer reach the internet Model B needs."""
        (tmp_path / "config.env").write_text("AI_COUNCIL_AGENT_WORKSPACE_CONTAINER_MODE=sysbox\n")
        assert _preamble_setting("WORKSPACE_CONTAINER_MODE", tmp_path, WORKSPACE_CONTAINER_MODE="host") == "host"

    @pytest.mark.parametrize(
        "existing",
        [None, "", "ANTHROPIC_BASE_URL=http://gateway.internal:4000\n"],
        ids=["no file", "empty file", "file without a mode"],
    )
    def test_with_no_mode_on_record_the_default_holds(self, tmp_path: Path, existing: str | None) -> None:
        """Under ``set -euo pipefail`` a lookup that finds nothing must not end the install."""
        if existing is not None:
            (tmp_path / "config.env").write_text(existing)
        assert _preamble_setting("WORKSPACE_CONTAINER_MODE", tmp_path) == "host"

    def test_a_vm_keeps_its_workspace_image(self, tmp_path: Path) -> None:
        (tmp_path / "config.env").write_text("AI_COUNCIL_AGENT_WORKSPACE_IMAGE=registry.internal/stand:7\n")
        assert _preamble_setting("WORKSPACE_IMAGE", tmp_path) == "registry.internal/stand:7"

    def test_a_failed_model_b_leaves_the_running_agent_alone(self) -> None:
        """Keeping a VM on sysbox means a re-install provisions it, and provisioning is the step
        most likely to fail: it downloads from the internet. It used to run after the swap, so on a
        VM from the wheel layout it died with the old venv pruned and the old unit still pointing
        at it: agent offline, status=203/EXEC (multipass, 2026-11-02). Nothing the live agent runs
        from may change before it has passed."""
        body = _SCRIPT.read_text()
        provisioning = body.index("\nprovision_workspace_runtime\n")
        assert provisioning < body.index("_fetch_artifact council-agent-venv-lib.sh"), (
            "provisioning runs after the toolkit the live agent's unit calls has been replaced"
        )
        assert provisioning < body.index("cav_make_current "), "provisioning runs after the swap"
        assert provisioning < body.index('config_file="${CONFIG_DIR}/config.env"'), (
            "provisioning runs after the settings were rewritten"
        )

    def test_the_previous_runtime_outlives_the_restart(self) -> None:
        """The old unit runs the old venv until Phase 6 replaces it. Pruned any earlier, a failure
        on the way leaves nothing that can start."""
        body = _SCRIPT.read_text()
        assert body.index("systemctl restart council-agent ||") < body.index("\ncav_prune_runtimes\n")


def _sign_in_hint(home: Path) -> str:
    """Run the installer's real check of how claude signs in; return what it tells the operator."""
    text = _SCRIPT.read_text()
    start = text.index("\n", text.index("would trip ``set -o pipefail`` on a clean VM.)")) + 1
    end = text.index("\n    fi\n", text.index("worker can authenticate", start)) + len("\n    fi\n")
    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", 'log() { printf "%s\\n" "$*"; }\n' + text[start:end]],
        env={"PATH": "/usr/bin:/bin", "service_home": str(home), "SERVICE_USER": "council-agent",
             "CONFIG_DIR": "/etc/council-agent"},
        capture_output=True, text=True, check=True,
    )
    return result.stdout


class TestTheSignInHint:
    """The gateway belongs in ``settings.json``: the one file that reaches a task's container too.

    ``config.env`` reaches only what runs on the VM, so a sysbox task told to use it ended with
    ``Not logged in`` (measured 2026-11-02). The hint must send the operator to the file that
    works, and must not call a VM with a working gateway unauthenticated.
    """

    def _claude_home(self, tmp_path: Path) -> Path:
        (tmp_path / ".claude").mkdir()
        return tmp_path / ".claude"

    def test_a_vm_with_no_way_to_sign_in_is_told_where_the_gateway_goes(self, tmp_path: Path) -> None:
        self._claude_home(tmp_path)

        hint = _sign_in_hint(tmp_path)

        assert "ACTION REQUIRED" in hint
        assert f"{tmp_path}/.claude/settings.json" in hint
        assert "config.env" not in hint

    def test_a_subscription_sign_in_needs_no_action(self, tmp_path: Path) -> None:
        (self._claude_home(tmp_path) / ".credentials.json").write_text("{}")

        assert "ACTION REQUIRED" not in _sign_in_hint(tmp_path)

    @pytest.mark.parametrize("credential", ["ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_API_KEY"])
    def test_a_gateway_in_settings_needs_no_action(self, tmp_path: Path, credential: str) -> None:
        (self._claude_home(tmp_path) / "settings.json").write_text(
            f'{{"env": {{"ANTHROPIC_BASE_URL": "https://llm.example.com", "{credential}": "t"}}}}',
        )

        assert "ACTION REQUIRED" not in _sign_in_hint(tmp_path)

    def test_an_address_with_no_credential_still_needs_action(self, tmp_path: Path) -> None:
        """The same line ``oauth_health.static_credential`` draws: the address signs nothing."""
        (self._claude_home(tmp_path) / "settings.json").write_text(
            '{"env": {"ANTHROPIC_BASE_URL": "https://llm.example.com"}}',
        )

        assert "ACTION REQUIRED" in _sign_in_hint(tmp_path)


class TestModelBProvisioning:
    """``provision_workspace_runtime``, read from the script. Sysbox's own package decides what is
    allowed around it, so these pin the order and the evidence rather than a live install."""

    @staticmethod
    def _function() -> str:
        body = _SCRIPT.read_text()
        start = body.index("provision_workspace_runtime() {")
        return body[start : body.index("\n}\n", start)]

    def test_sysbox_is_installed_before_any_container_exists(self) -> None:
        """sysbox-ce's post-install refuses while Docker holds a container ("cannot proceed due to
        existing Docker containers"). The stand cache is a container, and starting it first failed
        every fresh Model B install from 2026-07-30 (measured 2026-11-02, Ubuntu 24.04)."""
        function = self._function()
        assert function.index("/tmp/sysbox-ce.deb") < function.index("\n    run_stand_registry_cache\n")

    def test_a_cache_left_by_an_earlier_attempt_does_not_block_sysbox(self) -> None:
        """A VM where that attempt already failed still holds the cache container. It is this
        script's own and is started again afterwards; anything else in Docker is the operator's."""
        function = self._function()
        own_cache_removed = "docker rm -f \"${STAND_CACHE_CONTAINER}\""
        assert own_cache_removed in function
        assert function.index(own_cache_removed) < function.index("apt-get install -y /tmp/sysbox-ce.deb")
        assert "docker rm $(docker ps" not in function, "the installer must not remove containers it did not start"

    def test_a_failed_package_says_why(self) -> None:
        """The refusal above was sent to /dev/null: the log said only "install failed"."""
        function = self._function()
        line = next(item for item in function.splitlines() if "apt-get install -y /tmp/sysbox-ce.deb" in item)
        assert "/dev/null" not in line
        assert "sysbox_log" in function

    def test_the_agent_joins_the_docker_group_once_there_is_one(self) -> None:
        """The group comes with docker-ce. Joined before that, ``usermod`` failed behind ``|| true``
        on every VM without docker: the install said READY, and the agent, denied the socket, fell
        back to host on its own (multipass, 2026-11-02)."""
        function = self._function()
        assert function.index('"docker-ce=${dver}"') < function.index('usermod -aG docker "${SERVICE_USER}"')
        line = next(item for item in function.splitlines() if 'usermod -aG docker "${SERVICE_USER}"' in item)
        assert "|| true" not in line, "a VM whose agent cannot reach docker is not provisioned"

    def test_ready_is_decided_as_the_agent_user_by_what_the_agent_asks(self) -> None:
        """The gate ran as root, so it could not fail the way the agent does. It asks what
        ``sysbox_runtime_available`` asks, as the user that asks it."""
        function = self._function()
        as_agent = 'sudo -u "${SERVICE_USER}" docker'
        assert f"{as_agent} info" in function
        assert f'{as_agent} image inspect "${{image}}"' in function
        gate = function.index("Hard readiness gate")
        assert gate < function.index(f"{as_agent} info")

    def test_no_docker_says_what_to_do_instead_of_dying_silently(self, tmp_path: Path) -> None:
        """A VM with no internet cannot install docker. The next step's pipeline then ended the
        script under ``set -e`` with rc=1 and no message, the last line a warning about a version
        pin (multipass with egress closed, 2026-11-02). Run for real: the function, no docker on
        PATH, the package tools as stand-ins that install nothing."""
        body = _SCRIPT.read_text().replace("/etc/apt", str(tmp_path / "apt"))
        head = body[: body.index("# ---- Phase 1: environment checks")]
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (tmp_path / "apt" / "sources.list.d").mkdir(parents=True)
        (tmp_path / "apt" / "keyrings").mkdir()
        (tmp_path / "apt" / "keyrings" / "docker.asc").touch()
        for tool in ("awk", "cat", "grep", "head", "ip", "sed", "sort", "tail"):
            found = shutil.which(tool)
            if found:
                (bin_dir / tool).symlink_to(found)
        for stand_in, output in (("apt-get", ""), ("apt-cache", ""), ("systemctl", ""), ("dpkg", "amd64\n")):
            script = bin_dir / stand_in
            script.write_text(f"#!/bin/sh\nprintf '{output}'\n")
            script.chmod(0o755)
        result = subprocess.run(
            ["/bin/bash", "-c", f"{head}\nprovision_workspace_runtime"],
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": str(bin_dir), "WORKSPACE_CONTAINER_MODE": "sysbox", "SERVICE_USER": "council-agent"},
        )
        assert result.returncode == 12, f"rc={result.returncode}; stderr:\n{result.stderr}"
        assert "docker is not installed" in result.stderr
        assert "WORKSPACE_CONTAINER_MODE=host" in result.stderr


class TestTheHooksThisInstallDoesNotUnpack:
    """The agent takes the convention hooks from Council when it starts, so the installer reports what
    it sees instead of unpacking a copy of its own. Run for real: the function, with `curl` and `getent`
    as stand-ins and a `sleep` that does not wait."""

    SERVED = "a" * 64

    def _report(
        self, tmp_path: Path, served: str | None, *, held: str | None, program: Path | str | None = None,
    ) -> str:
        head = _SCRIPT.read_text()
        head = head[: head.index("# ---- Phase 1: environment checks")]
        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        for tool in ("cat", "cut", "seq"):
            (bin_dir / tool).symlink_to(shutil.which(tool) or tool)
        answer = f"printf '{served}'" if served else "exit 22"
        for name, body in (
            ("curl", answer),
            ("getent", f"echo 'council-agent:x:1:1::{tmp_path}:/bin/bash'"),
            ("sleep", "exit 0"),
        ):
            stand_in = bin_dir / name
            stand_in.write_text(f"#!/bin/sh\n{body}\n")
            stand_in.chmod(0o755)
        hooks = tmp_path / ".claude" / "hooks"
        if held is not None:
            (hooks / "ai-council-conventions").mkdir(parents=True)
            (hooks / "ai-council-conventions" / "context.sh").touch()
            (hooks / ".ai-council-hooks-package").write_text(held + "\n")
        if program is not None:
            placed = hooks / "ai-council-bin" / "council-hooks"
            placed.parent.mkdir(parents=True)
            if isinstance(program, Path):
                shutil.copy2(program, placed)
            else:
                placed.write_text(program)
            placed.chmod(0o755)
        result = subprocess.run(
            ["/bin/bash", "-c", f"set -euo pipefail\n{head}\nreport_agent_hooks\necho finished"],
            capture_output=True,
            text=True,
            check=False,
            env={"PATH": str(bin_dir), "SERVICE_USER": "council-agent", "COUNCIL_BASE_URL": "http://c.example"},
        )
        assert result.stdout.strip() == "finished", f"rc={result.returncode}; stderr:\n{result.stderr}"
        return result.stderr

    def test_the_package_council_serves_is_reported_in_place(self, tmp_path: Path) -> None:
        said = self._report(tmp_path, self.SERVED, held=self.SERVED, program=council_hooks_program())
        assert "convention hooks in place" in said
        assert "hook program in place: council-hooks " in said
        assert "WARNING" not in said

    @pytest.mark.parametrize(
        ("program", "named"),
        [(None, "No such file"), ("#!/bin/sh\necho broken\nexit 3\n", "broken")],
        ids=["absent", "answers-an-error"],
    )
    def test_a_hook_program_that_does_not_answer_is_a_warning_and_the_install_goes_on(
        self, tmp_path: Path, program: str | None, named: str,
    ) -> None:
        said = self._report(tmp_path, self.SERVED, held=self.SERVED, program=program)
        assert "convention hooks in place" in said
        assert "WARNING: the hook program at" in said and named in said
        assert "journalctl -u council-agent | grep 'hook program'" in said

    def test_an_earlier_install_s_package_does_not_read_as_this_one_working(self, tmp_path: Path) -> None:
        said = self._report(tmp_path, self.SERVED, held="b" * 64)
        assert "WARNING" in said
        assert "journalctl -u council-agent" in said

    def test_no_package_is_a_warning_and_the_install_goes_on(self, tmp_path: Path) -> None:
        assert "WARNING" in self._report(tmp_path, self.SERVED, held=None)

    def test_a_council_that_does_not_answer_is_not_a_clean_bill(self, tmp_path: Path) -> None:
        assert "WARNING" in self._report(tmp_path, None, held=self.SERVED)

    def test_the_script_no_longer_unpacks_them(self) -> None:
        text = _SCRIPT.read_text()
        assert "ai-council-hooks.tar.gz\"" not in text, "the agent owns the package now"
        assert "report_agent_hooks" in text[text.index("# ---- Phase 7"):]


# ---------------------------------------------------------------------------
# Systemd unit
# ---------------------------------------------------------------------------


class TestSystemdUnit:
    _REQUIRED_DIRECTIVES = (
        "Description=AI Council VM agent",
        "User=council-agent",
        "Group=council-agent",
        "EnvironmentFile=/etc/council-agent/config.env",
        # The runtime from Council (RN-D25), through the blue/green link chain.
        "ExecStart=/opt/ai-council/venv/bin/council-agent",
        "ExecStartPre=+/usr/local/sbin/council-agent-boot-guard.sh",
        "Restart=on-failure",
        "WantedBy=multi-user.target",
        # Hardening
        "NoNewPrivileges=yes",
        "ProtectSystem=strict",
        # read-only, NOT =yes: =yes masks /home entirely (an empty
        # tmpfs) and ReadWritePaths cannot un-hide it; read-only mounts
        # /home read-only so the agent's own home CAN be re-exposed RW.
        "ProtectHome=read-only",
        "PrivateTmp=yes",
        "LockPersonality=yes",
        # Writable paths — the work tree under /var/lib AND the agent's
        # OWN home (the vendor CLIs refresh OAuth tokens in place + create
        # the refresh lock ~/.claude.lock at the HOME root).
        "ReadWritePaths=/var/lib/council-agent /home/council-agent",
    )

    def test_agent_home_is_writable_for_oauth_refresh(self) -> None:
        """The agent's OWN home must be writable: the vendor CLIs (Claude
        Code et al.) refresh OAuth tokens in place and serialise that with
        a lock dir at the HOME root (``~/.claude.lock``, a sibling of
        ~/.claude).  A granular per-subdir ReadWritePaths list — or
        ProtectHome=yes — leaves the $HOME-root lock unwritable, so
        ``mkdir ~/.claude.lock`` hits EROFS and Claude Code SILENTLY skips
        the refresh: the workspace 401-after-idle root cause.  ``ProtectHome
        =read-only`` (not =yes) still keeps every OTHER user's home
        read-only while the agent's home is re-exposed read-write.
        """
        body = _unit_text()
        assert "ProtectHome=read-only" in body
        assert "ProtectHome=yes" not in body
        assert "ReadWritePaths=/var/lib/council-agent /home/council-agent" in body

    @pytest.mark.parametrize("directive", _REQUIRED_DIRECTIVES)
    def test_required_directive_present(self, directive: str) -> None:
        assert directive in _unit_text(), (
            f"systemd unit missing required directive: {directive}"
        )

    def test_the_shipped_tools_come_first_on_path(self) -> None:
        """The agent calls claude, codex and gemini by name, and the convention hooks
        need jq: all ship in /opt/ai-council/bin, so it must lead PATH — as in the
        Council host's own unit."""
        path = next(
            line for line in _unit_text().splitlines() if line.startswith("Environment=PATH=")
        )
        assert path.split("=", 2)[2].split(":")[0] == "/opt/ai-council/bin"


# ---------------------------------------------------------------------------
# The browser tool comes in the runtime (RN-5.4, RN-D25)
# ---------------------------------------------------------------------------


class TestTheShippedBrowser:
    """The VM gets the browser tool the Council host's local agent gets: the
    Playwright MCP launcher and chromium in the runtime. The agent writes their MCP
    entry itself from the unit's settings (``reconcile_shipped_browser``); the
    installer neither downloads a browser nor writes an entry of its own, which
    would point at an npm install that no longer exists."""

    _BODY = _SCRIPT.read_text()

    def test_the_unit_names_the_shipped_launcher_and_chromium(self) -> None:
        unit = _unit_text()
        assert "Environment=AI_COUNCIL_AGENT_BROWSER_MCP_COMMAND=/opt/ai-council/bin/playwright-mcp" in unit
        assert "Environment=AI_COUNCIL_AGENT_BROWSER_EXECUTABLE=/opt/ai-council/bin/chromium" in unit

    def test_the_installer_writes_no_browser_entry_and_installs_no_browser(self) -> None:
        assert '"playwright"' not in self._BODY
        assert "install-browser" not in self._BODY
        assert "PLAYWRIGHT_MCP_VERSION" not in self._BODY

    def test_the_browser_output_stays_outside_the_worktree(self) -> None:
        assert "/var/lib/council-agent/browser-output" in self._BODY

    def test_mcp_json_forwards_agent_jwt_authorization(self) -> None:
        # The mcp-server forwards the caller's credential to api-gateway (per-user
        # auth — no shared server token), so the worker's mcp.json MUST embed the
        # VM-agent JWT as an Authorization header. Inlined (the heredoc is
        # unquoted) because ``claude --mcp-config`` does not expand ``${VAR}``.
        assert '"Authorization": "Bearer ${AI_COUNCIL_API_TOKEN}"' in self._BODY
        # The file now holds a secret → must not be world-readable.
        assert "chmod 0640 /var/lib/council-agent/mcp.json" in self._BODY
        # The stale "auth-open / no token embedded" claim must be gone.
        assert "no token is embedded here" not in self._BODY


# ---------------------------------------------------------------------------
# council-agent.env.example conformance
# ---------------------------------------------------------------------------


class TestEnvExample:
    _REQUIRED_SETTINGS = (
        # Secrets / required
        "AI_COUNCIL_AGENT_JWT_TOKEN",
        "AI_COUNCIL_AGENT_COUNCIL_HOST",
        # Optional knobs surfaced in the runbook — keep the example in
        # sync with Settings so copy-paste deployments see every lever.
        "AI_COUNCIL_AGENT_VM_NAME",
        "AI_COUNCIL_AGENT_AGENT_VERSION",
        "AI_COUNCIL_AGENT_LOG_LEVEL",
        "AI_COUNCIL_AGENT_HEARTBEAT_INTERVAL_SECONDS",
        "AI_COUNCIL_AGENT_RECONNECT_INITIAL_BACKOFF_SECONDS",
        "AI_COUNCIL_AGENT_RECONNECT_MAX_BACKOFF_SECONDS",
    )

    def test_file_exists(self) -> None:
        assert _ENV_EXAMPLE.is_file()

    @pytest.mark.parametrize("key", _REQUIRED_SETTINGS)
    def test_setting_present(self, key: str) -> None:
        body = _ENV_EXAMPLE.read_text()
        # Accept both "KEY=value" and "#KEY=value" (commented default).
        assert re.search(rf"^#?{re.escape(key)}=", body, re.MULTILINE), (
            f"env.example missing setting {key}"
        )

    def test_settings_class_has_no_unlisted_fields(self) -> None:
        """Catch new Settings fields that were added without updating
        the example.  Skips fields that start with ``_`` (private) or
        are properties (``council_address``).
        """
        from council_agent.config import Settings

        body = _ENV_EXAMPLE.read_text()
        # Pydantic 2 API: model_fields dict.
        for field_name in Settings.model_fields:
            key = f"AI_COUNCIL_AGENT_{field_name.upper()}"
            assert re.search(
                rf"^#?{re.escape(key)}=", body, re.MULTILINE,
            ), (
                f"Settings has field {field_name!r} but env.example has no "
                f"line for {key}"
            )


# ---------------------------------------------------------------------------
# api-gateway install_command ↔ script filename alignment
# ---------------------------------------------------------------------------


class TestInstallCommandAlignment:
    def test_install_command_references_script_filename(self) -> None:
        """If the script is renamed, the UI-to-VM snippet must be
        updated — otherwise developers copy-paste a 404 into their
        terminals.
        """
        body = _VMS_ROUTE.read_text()
        assert "install-council-agent.sh" in body, (
            "api-gateway _install_command must reference the actual "
            "script filename (infrastructure/scripts/install-council-"
            "agent.sh)"
        )

    def test_install_command_passes_api_token_and_council_host(self) -> None:
        """The script rejects runs without either — the snippet must
        forward both env vars.
        """
        body = _VMS_ROUTE.read_text()
        assert "AI_COUNCIL_API_TOKEN=" in body
        assert "COUNCIL_HOST=" in body


# ---------------------------------------------------------------------------
# ADR-025: the installer removes the insteadOf mine from the service user
# ---------------------------------------------------------------------------


class TestInsteadOfScrub:
    """The rewrite that caused both host-key incidents is removed, not warned about.

    2026-06-22 the clone died on it and the fix left it in place, on the
    reasoning that it was the operator's own git config. 2026-08-21 the push
    died on the same rewrite, because immunity had been granted one operation
    at a time. Every remote git operation is immune now; this scrub removes the
    mine as well, and the earlier reasoning does not survive contact with the
    fact that ``council-agent`` is a system account that exists only to run
    this agent.

    Executed, not grepped: the risky part is the REGEX, and a regex asserted
    against itself proves nothing. These tests pull the pattern out of the
    script and run real ``git config`` against a real file.
    """

    @staticmethod
    def _pattern_from_script() -> str:
        """The ``--get-regexp`` pattern the installer actually uses."""
        match = re.search(
            r"--name-only --get-regexp '([^']+)'", _SCRIPT.read_text(),
        )
        assert match, (
            "the installer no longer scrubs url.*.insteadOf from the service "
            "user's gitconfig — the mine from the 2026-06/2026-08 host-key "
            "incidents is back on every VM it installs"
        )
        return match.group(1)

    def _write_config(self, path: Path) -> None:
        entries = [
            # The exact shape the legacy install "option B" planted.
            ("url.git@gitlab.example.com:.insteadOf", "https://gitlab.example.com/"),
            # Its push-only sibling: a separate rewrite table, same outcome.
            ("url.git@gitlab.example.com:.pushInsteadOf", "https://gitlab.example.com/"),
            # Settings an HTTPS-only path still NEEDS — a self-hosted forge's
            # private CA above all. The scrub must not be a blanket wipe.
            ("http.sslCAInfo", "/etc/ssl/certs/internal-ca.pem"),
            ("user.email", "council-agent@vm.local"),
        ]
        for key, value in entries:
            subprocess.run(
                ["git", "config", "--file", str(path), key, value],
                check=True, capture_output=True,
            )

    def test_pattern_finds_both_rewrite_tables(self, tmp_path: Path) -> None:
        cfg = tmp_path / "gitconfig"
        self._write_config(cfg)
        found = subprocess.run(
            [
                "git", "config", "--file", str(cfg), "--name-only",
                "--get-regexp", self._pattern_from_script(),
            ],
            check=False, capture_output=True, text=True,
        ).stdout.split()
        assert sorted(found) == [
            "url.git@gitlab.example.com:.insteadof",
            "url.git@gitlab.example.com:.pushinsteadof",
        ], (
            "git lowercases variable names in --name-only output; a pattern "
            "written with the camelCase spelling silently matches nothing"
        )

    def test_scrub_leaves_every_other_setting_alone(self, tmp_path: Path) -> None:
        cfg = tmp_path / "gitconfig"
        self._write_config(cfg)
        keys = subprocess.run(
            [
                "git", "config", "--file", str(cfg), "--name-only",
                "--get-regexp", self._pattern_from_script(),
            ],
            check=False, capture_output=True, text=True,
        ).stdout.split()
        for key in keys:
            subprocess.run(
                ["git", "config", "--file", str(cfg), "--unset-all", key],
                check=True, capture_output=True,
            )

        def value_of(key: str) -> str:
            return subprocess.run(
                ["git", "config", "--file", str(cfg), "--get", key],
                check=False, capture_output=True, text=True,
            ).stdout.strip()

        assert value_of("http.sslCAInfo") == "/etc/ssl/certs/internal-ca.pem", (
            "dropping the forge's private CA would break the very clone the "
            "scrub exists to protect — this is why it is not "
            "GIT_CONFIG_GLOBAL=/dev/null"
        )
        assert value_of("user.email") == "council-agent@vm.local"
        assert value_of("url.git@gitlab.example.com:.insteadOf") == ""

    def test_scrub_is_scoped_to_the_service_user_config_file(self) -> None:
        """``--file "${gitconfig_file}"``, never ``--global`` on whoever is
        running the installer (root, via sudo)."""
        body = _SCRIPT.read_text()
        scrub = body[body.index("--name-only --get-regexp"):]
        scrub = scrub[: scrub.index("# ---- Phase 3")]
        assert '--file "${gitconfig_file}"' in scrub
        assert "--global" not in scrub
