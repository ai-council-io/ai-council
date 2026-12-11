"""Startup reconciliation of the agent-owned MCP config.

Regression cover for the 2026-07-27 workspace outage: a VM provisioned before
mcp-server required ``Authorization`` kept a credential-less ``ai-council``
entry, so every worker/mentor turn lost the knowledge base with
"the MCP request carried no Authorization header" and silently fell back to
grep. Nothing re-ran the installer, so the breakage was permanent.
"""
from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from council_agent.mcp_config import (
    PLAYWRIGHT_OUTPUT_DIR,
    default_mcp_url,
    reconcile_hooks_config,
    reconcile_mcp_config,
)

COUNCIL_HOST = "10.0.3.1:50100"
JWT = "jwt-token-value"
EXPECTED_AUTH = f"Bearer {JWT}"


def _install_script() -> str:
    return (
        Path(__file__).resolve().parents[3]
        / "infrastructure" / "scripts" / "install-council-agent.sh"
    ).read_text(encoding="utf-8")


def _reconcile(path: Path, jwt: str = JWT) -> str:
    return reconcile_mcp_config(path, council_host=COUNCIL_HOST, jwt_token=jwt)


def _write(tmp_path: Path, payload: dict) -> Path:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps(payload))
    return path


def _read(path: Path) -> dict:
    return json.loads(path.read_text())


def _ai_council(path: Path) -> dict:
    return _read(path)["mcpServers"]["ai-council"]


def test_derives_mcp_url_from_the_grpc_council_host() -> None:
    # A REMOTE Council is addressed at its ORIGIN: that is the address this VM is
    # KNOWN to reach (it downloaded the agent from it), while mcp-server's own
    # :8090 is a second assumption a release keeps open only for laptop clients.
    assert default_mcp_url("10.0.3.1:50100") == "http://10.0.3.1/mcp"


def test_a_co_located_council_keeps_the_direct_port() -> None:
    # Dogfood stand: :8090 is exactly right there and does not depend on the ui
    # container being up.
    assert default_mcp_url("localhost:50100") == "http://localhost:8090/mcp"


def test_adds_authorization_to_a_pre_auth_config(tmp_path: Path) -> None:
    """THE regression: the shape install-council-agent.sh wrote before the
    Authorization requirement landed."""
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({
        "mcpServers": {
            "ai-council": {"type": "http", "url": "http://10.0.3.1:8090/mcp"},
            "playwright": {"command": "npx", "args": ["@playwright/mcp@0.0.76"]},
        },
    }))

    change = _reconcile(path)

    # Both repairs are reported: reconciliation owns more than the credential.
    assert "added the missing Authorization header" in change
    assert _ai_council(path)["headers"]["Authorization"] == EXPECTED_AUTH
    # Other servers survive — the worker keeps its browser, pointed somewhere safe.
    # The COMMAND is migrated off `npx` (which resolves through the registry even
    # for a globally installed package) to the binary the image links; see
    # TestPlaywrightRunsFromTheImageNotTheRegistry.
    assert _read(path)["mcpServers"]["playwright"]["command"] == "playwright-mcp"


def test_preserves_an_operator_pinned_url(tmp_path: Path) -> None:
    """A deployment behind an ingress pins COUNCIL_MCP_URL once; reconciliation
    owns the credential, not the endpoint."""
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({
        "mcpServers": {"ai-council": {"type": "http", "url": "https://council.example/mcp"}},
    }))

    _reconcile(path)

    assert _ai_council(path)["url"] == "https://council.example/mcp"


def test_refreshes_a_rotated_token(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    path.write_text(json.dumps({
        "mcpServers": {
            "ai-council": {
                "type": "http",
                "url": "http://10.0.3.1/mcp",
                "headers": {"Authorization": "Bearer stale-token", "X-Trace": "keep"},
            },
        },
    }))

    change = _reconcile(path)

    assert change == "refreshed a stale Authorization header"
    headers = _ai_council(path)["headers"]
    assert headers["Authorization"] == EXPECTED_AUTH
    assert headers["X-Trace"] == "keep"


def test_is_a_noop_when_already_correct(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"
    doc = {
        "mcpServers": {
            "ai-council": {
                "type": "http",
                "url": "http://10.0.3.1/mcp",
                "headers": {"Authorization": EXPECTED_AUTH},
            },
        },
    }
    path.write_text(json.dumps(doc))
    before = path.stat().st_mtime_ns

    assert _reconcile(path) == ""
    assert path.stat().st_mtime_ns == before


def test_creates_the_whole_file_when_absent(tmp_path: Path) -> None:
    path = tmp_path / "nested" / "mcp.json"

    change = _reconcile(path)

    assert change == "added the ai-council server entry"
    entry = _ai_council(path)
    assert entry == {
        "type": "http",
        "url": "http://10.0.3.1/mcp",
        "headers": {"Authorization": EXPECTED_AUTH},
    }


def test_written_file_is_not_world_readable(tmp_path: Path) -> None:
    """It embeds the VM-agent JWT."""
    path = tmp_path / "mcp.json"

    _reconcile(path)

    assert stat.S_IMODE(path.stat().st_mode) == 0o640


@pytest.mark.parametrize(
    "raw",
    [
        "{not json at all",
        json.dumps([1, 2, 3]),
        json.dumps({"mcpServers": "not-a-dict"}),
        json.dumps({"mcpServers": {"ai-council": "not-a-dict"}}),
        json.dumps({"mcpServers": {"ai-council": {"headers": "not-a-dict"}}}),
    ],
)
def test_rebuilds_a_malformed_config_instead_of_refusing_to_start(
    tmp_path: Path, raw: str,
) -> None:
    """A config the vendor CLI cannot load is a reason to replace it, never a
    reason to keep the agent from booting."""
    path = tmp_path / "mcp.json"
    path.write_text(raw)

    change = _reconcile(path)

    assert change
    assert _ai_council(path)["headers"]["Authorization"] == EXPECTED_AUTH
    assert _ai_council(path)["url"] == "http://10.0.3.1/mcp"


def test_blank_token_leaves_the_file_alone(tmp_path: Path) -> None:
    """Never stamp ``Bearer `` over a working credential."""
    path = tmp_path / "mcp.json"
    original = json.dumps({
        "mcpServers": {
            "ai-council": {"type": "http", "url": "u", "headers": {"Authorization": "Bearer real"}},
        },
    })
    path.write_text(original)

    assert _reconcile(path, jwt="") == ""
    assert path.read_text() == original


def test_unwritable_path_does_not_raise(tmp_path: Path) -> None:
    """The agent must still boot; the turn surfaces the MCP error itself."""
    blocker = tmp_path / "blocker"
    blocker.write_text("i am a file, not a directory")

    assert _reconcile(blocker / "mcp.json") == ""


def test_leaves_no_temp_file_behind(tmp_path: Path) -> None:
    path = tmp_path / "mcp.json"

    _reconcile(path)

    assert [p.name for p in tmp_path.iterdir()] == ["mcp.json"]


class TestEndpointMovesOffTheInternalPort:
    """``:8090`` is mcp-server's own published port, kept in a release only as a
    backward-compat door for laptop clients. The VM has exactly one address it is
    KNOWN to reach — the origin it downloaded the agent, the workspace image and
    the hook package from — and ui nginx serves ``/mcp`` there.

    Migrated here and not only in the install script for this module's standing
    reason: the script writes ``mcp.json`` once per VM, this runs on every start.
    """

    def _entry(self, tmp_path: Path, url: str) -> Path:
        return _write(tmp_path, {"mcpServers": {"ai-council": {
            "type": "http", "url": url, "headers": {"Authorization": EXPECTED_AUTH},
        }}})

    def test_https_on_8090_is_repaired_whatever_the_host(self, tmp_path: Path) -> None:
        """Self-contradictory anywhere: that port speaks plain HTTP, so the TLS
        handshake can never complete — and it is what the UI's own install
        one-liner produced, since it passes COUNCIL_SCHEME=https."""
        path = self._entry(tmp_path, "https://elsewhere.example:8090/mcp")

        assert "off :8090" in _reconcile(path)
        assert _ai_council(path)["url"] == "https://elsewhere.example/mcp"

    def test_the_installer_default_shape_is_migrated(self, tmp_path: Path) -> None:
        # Same host the agent reverse-connects to + :8090 = the installer default,
        # not a deliberate pin.
        path = self._entry(tmp_path, "http://10.0.3.1:8090/mcp")

        assert "off :8090" in _reconcile(path)
        assert _ai_council(path)["url"] == "http://10.0.3.1/mcp"

    def test_a_third_party_host_on_8090_is_someone_elses_ingress(
        self, tmp_path: Path,
    ) -> None:
        path = self._entry(tmp_path, "http://mcp.internal:8090/mcp")

        assert _reconcile(path) == ""
        assert _ai_council(path)["url"] == "http://mcp.internal:8090/mcp"

    def test_a_co_located_council_keeps_its_port(self, tmp_path: Path) -> None:
        # Dogfood stand — :8090 is right there, and the ui container may not run.
        path = self._entry(tmp_path, "http://localhost:8090/mcp")

        assert _reconcile(path) == ""
        assert _ai_council(path)["url"] == "http://localhost:8090/mcp"

    def test_another_port_is_never_touched(self, tmp_path: Path) -> None:
        path = self._entry(tmp_path, "https://council.example:8443/mcp")

        assert _reconcile(path) == ""

    def test_credentials_and_path_survive_the_rewrite(self, tmp_path: Path) -> None:
        path = self._entry(tmp_path, "https://u:pw@council.example:8090/deep/mcp")

        _reconcile(path)

        assert _ai_council(path)["url"] == "https://u:pw@council.example/deep/mcp"

    def test_migration_is_idempotent(self, tmp_path: Path) -> None:
        """Reconciliation runs on every boot; a repaired file must look repaired."""
        path = self._entry(tmp_path, "https://council.example:8090/mcp")

        assert _reconcile(path)
        assert _reconcile(path) == ""

    def test_a_shapeless_url_is_survivable(self, tmp_path: Path) -> None:
        path = self._entry(tmp_path, "http://[oops:8090/mcp")

        assert _reconcile(path) == ""


class TestPlaywrightOutputStaysOutOfTheWorktree:
    """Evidence of a check is not a change to the project.

    @playwright/mcp writes screenshots relative to its cwd — the task's repository.
    Measured 2026-07-31: twelve PNGs (01-homepage.png … 12-branch-suggested.png)
    sat in the task diff beside the two files the worker had actually changed,
    staged for commit.

    The flag was added to install-council-agent.sh and never arrived: the installer
    writes mcp.json ONCE, and the toolkit self-update ships wheels, not config —
    the live file was still the one stamped at install time four days earlier. So
    the agent owns it, and the fix travels with the code that needs it.
    """

    def test_adds_the_flag_when_missing(self, tmp_path: Path) -> None:
        path = tmp_path / "mcp.json"
        path.write_text(json.dumps({"mcpServers": {
            "ai-council": {"type": "http", "url": "http://h:8090/mcp",
                           "headers": {"Authorization": EXPECTED_AUTH}},
            "playwright": {"command": "playwright-mcp", "args": []},
        }}))
        change = _reconcile(path)
        args = _read(path)["mcpServers"]["playwright"]["args"]
        assert "--output-dir" in change or "playwright" in change
        assert args[-2:] == ["--output-dir", "/var/lib/council-agent/browser-output"]

    def test_a_correct_config_is_left_alone(self, tmp_path: Path) -> None:
        """Reconciliation runs on every start; it must not rewrite the file each
        time, or every boot looks like a repair."""
        path = tmp_path / "mcp.json"
        path.write_text(json.dumps({"mcpServers": {
            "ai-council": {"type": "http", "url": "http://h:8090/mcp",
                           "headers": {"Authorization": EXPECTED_AUTH}},
            "playwright": {"command": "playwright-mcp", "args": [
                                "--output-dir", "/var/lib/council-agent/browser-output",
            ]},
        }}))
        assert _reconcile(path) == ""

    def test_an_operators_own_directory_is_respected(self, tmp_path: Path) -> None:
        """Only a value that would land inside a task stand is ours to correct —
        someone who pointed it deliberately elsewhere meant it."""
        path = tmp_path / "mcp.json"
        path.write_text(json.dumps({"mcpServers": {
            "ai-council": {"type": "http", "url": "http://h:8090/mcp",
                           "headers": {"Authorization": EXPECTED_AUTH}},
            "playwright": {"command": "playwright-mcp", "args": [
                "@playwright/mcp@0.0.76", "--output-dir", "/srv/shots",
            ]},
        }}))
        assert _reconcile(path) == ""
        args = _read(path)["mcpServers"]["playwright"]["args"]
        assert args[-1] == "/srv/shots"

    def test_a_config_without_a_browser_is_not_given_one(self, tmp_path: Path) -> None:
        path = tmp_path / "mcp.json"
        path.write_text(json.dumps({"mcpServers": {
            "ai-council": {"type": "http", "url": "http://h:8090/mcp",
                           "headers": {"Authorization": EXPECTED_AUTH}},
        }}))
        assert _reconcile(path) == ""
        assert "playwright" not in _read(path)["mcpServers"]


class TestPlaywrightRunsFromTheImageNotTheRegistry:
    """`npx pkg@VERSION` always resolves through the registry — even when the
    package is installed globally.

    The install script pre-installs `@playwright/mcp` globally and says so:
    "Pre-install the MCP server GLOBALLY so the worker's ``npx @playwright/mcp``
    [resolves locally]". It does not. Measured with the network cut:

        docker run --network none … npx @playwright/mcp@0.0.76 …
          → npm error EAI_AGAIN registry.npmjs.org

        docker run --network none … playwright-mcp …
          → {"result":{"protocolVersion":"2024-11-05", … }}

    So every worker turn that used a browser depended on npmjs.org being reachable,
    inside the one code path whose job is verifying the user's change. On 2026-08-10
    it failed for hours ("MCP server(s) unavailable: playwright (failed)") while the
    VM's disk was full, and nothing said why.

    npm links the CLI as `playwright-mcp` in both places the config is used — the
    task container and the VM host — so the fix is to call it. That also removes a
    version pinned in two files: the image decides which version exists, and the
    config no longer names one.
    """

    def test_an_npx_entry_is_migrated_to_the_installed_binary(
        self, tmp_path: Path,
    ) -> None:
        path = _write(
            tmp_path,
            {
                "mcpServers": {
                    "playwright": {
                        "command": "npx",
                        "args": [
                            "@playwright/mcp@0.0.76", "--headless", "--browser",
                            "chromium", "--output-dir", PLAYWRIGHT_OUTPUT_DIR,
                        ],
                    },
                },
            },
        )

        change = reconcile_mcp_config(path, council_host="h", jwt_token="t")

        entry = _read(path)["mcpServers"]["playwright"]
        assert entry["command"] == "playwright-mcp"
        assert not any(a.startswith("@playwright/mcp") for a in entry["args"])
        assert "--headless" in entry["args"]
        assert "playwright" in change

    def test_an_already_migrated_entry_is_left_alone(self, tmp_path: Path) -> None:
        """Idempotent: the agent reconciles this file on every start."""
        path = _write(
            tmp_path,
            {
                "mcpServers": {
                    "playwright": {
                        "command": "playwright-mcp",
                        "args": ["--headless", "--output-dir", PLAYWRIGHT_OUTPUT_DIR],
                    },
                },
            },
        )

        change = reconcile_mcp_config(path, council_host="h", jwt_token="t")

        entry = _read(path)["mcpServers"]["playwright"]
        assert entry["command"] == "playwright-mcp"
        assert entry["args"] == ["--headless", "--output-dir", PLAYWRIGHT_OUTPUT_DIR]
        assert "playwright" not in change

    def test_an_operators_custom_command_is_never_rewritten(
        self, tmp_path: Path,
    ) -> None:
        """Only the shape this project ships is ours to migrate. Someone running
        their own wrapper has a reason."""
        path = _write(
            tmp_path,
            {
                "mcpServers": {
                    "playwright": {
                        "command": "/opt/my-wrapper.sh",
                        "args": ["--headless", "--output-dir", PLAYWRIGHT_OUTPUT_DIR],
                    },
                },
            },
        )

        reconcile_mcp_config(path, council_host="h", jwt_token="t")

        assert _read(path)["mcpServers"]["playwright"]["command"] == "/opt/my-wrapper.sh"

    def test_an_npx_running_something_else_is_not_touched(
        self, tmp_path: Path,
    ) -> None:
        path = _write(
            tmp_path,
            {
                "mcpServers": {
                    "playwright": {
                        "command": "npx",
                        "args": ["some-other-server", "--output-dir", PLAYWRIGHT_OUTPUT_DIR],
                    },
                },
            },
        )

        reconcile_mcp_config(path, council_host="h", jwt_token="t")

        assert _read(path)["mcpServers"]["playwright"]["command"] == "npx"


class TestHooksConfigMovesOffTheGatewayPort:
    """Same install-time-state trap, one file over.

    The installer stamped ``api_url: <scheme>://<host>:8000`` once. Every release
    rebinds api-gateway's :8000 to 127.0.0.1 (the release build does it, and its
    check holds it) precisely so nothing dials it across a network, so on
    a released Council the VM's convention hooks called an address that answers
    nobody — and conventions silently never arrived.
    """

    def _cfg(self, tmp_path: Path, api_url: str, **extra: object) -> Path:
        path = tmp_path / "config.json"
        path.write_text(json.dumps({"api_url": api_url, "api_token": "t", **extra}))
        return path

    def test_a_remote_gateway_port_is_moved_to_the_origin(self, tmp_path: Path) -> None:
        path = self._cfg(tmp_path, "https://council.example:8000")

        assert "off :8000" in reconcile_hooks_config(path)
        assert _read(path)["api_url"] == "https://council.example"

    def test_the_machine_s_current_token_is_stamped(self, tmp_path: Path) -> None:
        """An upgrade of the installation may have renewed the token since the package was unpacked, and the
        hooks would keep calling Council with the one that stopped working."""
        path = self._cfg(tmp_path, "https://council.example", timeout=5)

        assert "token" in reconcile_hooks_config(path, jwt_token="renewed")

        doc = _read(path)
        assert doc["api_token"] == "renewed"
        assert doc["api_url"] == "https://council.example"
        assert doc["timeout"] == 5
        assert reconcile_hooks_config(path, jwt_token="renewed") == ""

    def test_a_package_linked_from_a_checkout_is_never_written(self, tmp_path: Path) -> None:
        """On a developer's machine the hooks are a link into the repository, so this file is tracked by
        git: a machine's token stamped through the link would land in the working tree. It did, with a
        test's "t", the day this stamp was written."""
        checkout = tmp_path / "repo" / "scripts" / "hooks" / "ai-council-conventions"
        checkout.mkdir(parents=True)
        (checkout / "config.json").write_text(
            json.dumps({"api_url": "https://council.example:8000", "api_token": ""}), encoding="utf-8",
        )
        hooks = tmp_path / "home" / ".claude" / "hooks"
        hooks.mkdir(parents=True)
        (hooks / "ai-council-conventions").symlink_to(checkout)

        change = reconcile_hooks_config(hooks / "ai-council-conventions" / "config.json", jwt_token="machine-jwt")

        assert change == ""
        assert _read(checkout / "config.json") == {"api_url": "https://council.example:8000", "api_token": ""}

    def test_a_package_install_hooks_manages_is_never_written(self, tmp_path: Path) -> None:
        hooks = tmp_path / ".claude" / "hooks"
        package = hooks / "ai-council-conventions"
        package.mkdir(parents=True)
        (hooks / ".ai-council-hooks-state.json").write_text('{"mode": "download"}', encoding="utf-8")
        path = self._cfg(package, "https://council.example")

        assert reconcile_hooks_config(path, jwt_token="machine-jwt") == ""
        assert _read(path)["api_token"] == "t"

    def test_no_token_given_leaves_the_one_there(self, tmp_path: Path) -> None:
        path = self._cfg(tmp_path, "https://council.example")

        assert reconcile_hooks_config(path) == ""
        assert _read(path)["api_token"] == "t"

    def test_the_rest_of_the_config_survives(self, tmp_path: Path) -> None:
        path = self._cfg(tmp_path, "http://council.example:8000", timeout=5)

        reconcile_hooks_config(path)

        doc = _read(path)
        assert doc["api_token"] == "t"
        assert doc["timeout"] == 5

    def test_a_co_located_gateway_keeps_its_port(self, tmp_path: Path) -> None:
        # Dev stack on the same box: :8000 is published and correct there.
        path = self._cfg(tmp_path, "http://localhost:8000")

        assert reconcile_hooks_config(path) == ""
        assert _read(path)["api_url"] == "http://localhost:8000"

    def test_an_already_correct_config_is_not_rewritten(self, tmp_path: Path) -> None:
        path = self._cfg(tmp_path, "https://council.example")
        before = path.stat().st_mtime_ns

        assert reconcile_hooks_config(path) == ""
        assert path.stat().st_mtime_ns == before

    def test_it_keeps_the_installed_permissions(self, tmp_path: Path) -> None:
        """The file embeds the same JWT; the installer creates it 0600."""
        path = self._cfg(tmp_path, "https://council.example:8000")
        path.chmod(0o600)

        reconcile_hooks_config(path)

        assert stat.S_IMODE(path.stat().st_mode) == 0o600

    @pytest.mark.parametrize("raw", ["{not json", json.dumps([1]), json.dumps({})])
    def test_a_config_it_cannot_read_is_left_alone(
        self, tmp_path: Path, raw: str,
    ) -> None:
        # Unlike mcp.json this file is not ours to author — the hook package owns
        # its shape, so an unexpected one is a reason to stand back.
        path = tmp_path / "config.json"
        path.write_text(raw)

        assert reconcile_hooks_config(path) == ""
        assert path.read_text() == raw

    def test_a_missing_file_is_not_an_error(self, tmp_path: Path) -> None:
        """A VM without the hook package is a supported state."""
        assert reconcile_hooks_config(tmp_path / "nope" / "config.json") == ""


class TestTheInstallScriptShipsTheSameShape:
    def test_it_leaves_the_browser_entry_to_the_agent(self) -> None:
        """The agent writes the Playwright entry on every start from the runtime it
        ships (reconcile_shipped_browser). An install that wrote one too would be a
        second author of the same entry, and the first start would quietly rewrite
        whatever it had put there."""
        script = _install_script()
        start = script.index("cat > /var/lib/council-agent/mcp.json <<MCPJSON\n")
        body = script[start:script.index("\nMCPJSON\n", start)]
        assert '"ai-council"' in body, body
        assert "playwright" not in body.lower(), body
        assert "@playwright/mcp@" not in script

    def test_it_addresses_council_by_origin_not_by_internal_ports(self) -> None:
        """The other half of the same rule: a fresh install must not re-create the
        shapes reconciliation exists to repair.

        ``:8090`` would also be self-contradictory here — COUNCIL_SCHEME defaults
        to https and that port serves plain HTTP.
        """
        script = _install_script()
        assert 'COUNCIL_MCP_URL:-${COUNCIL_SCHEME}://${COUNCIL_HOST}/mcp' in script
        assert "${COUNCIL_HOST}:8090/mcp" not in script
        assert 'COUNCIL_BASE_URL="${COUNCIL_SCHEME}://${COUNCIL_HOST:-unset}"' in script
        assert "AI_COUNCIL_AGENT_COUNCIL_ORIGIN=${COUNCIL_BASE_URL}" in script
        assert "${COUNCIL_HOST}:8000" not in script
