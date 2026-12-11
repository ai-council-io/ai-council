"""Static conformance checks for the Caddy preview-proxy stanza (T10.1
+ T10.2 tri-mode TLS).

These tests parse ``infrastructure/docker-compose.yml`` +
``infrastructure/caddy/Caddyfile`` + ``infrastructure/.env.example`` as
text. No live Caddy is spun up — runtime validation runs via the
``caddy validate`` call in ``infrastructure/caddy/docker-entrypoint.sh``.

NOTE (T10.2): the runtime config is now ``infrastructure/caddy/
Caddyfile.template`` (rendered in-container per TLS mode), not the
committed ``Caddyfile``.  The ``TestCaddyfileContent`` tests below still
read the committed ``Caddyfile`` (a T10.1 leftover); repointing them to
the placeholder-bearing template is a separate follow-up (see T14.2
report 2026-05-30).

The drift this catches:
  * "I added the stanza but forgot the env var in .env.example"
  * "I renamed the host port and only the compose file saw it"
  * "I removed the admin-API line from Caddyfile so T10.4 can't
    register routes anymore"
  * "I accidentally published the admin port to the host"
"""
from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_COMPOSE = _REPO_ROOT / "infrastructure" / "docker-compose.yml"
_CADDYFILE = _REPO_ROOT / "infrastructure" / "caddy" / "Caddyfile"
_ENV_EXAMPLE = _REPO_ROOT / "infrastructure" / ".env.example"


@pytest.fixture(scope="module")
def compose_doc() -> dict:
    return yaml.safe_load(_COMPOSE.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def caddyfile_text() -> str:
    return _CADDYFILE.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def env_example_text() -> str:
    return _ENV_EXAMPLE.read_text(encoding="utf-8")


# ---------------------------------------------------------------------------
# Compose stanza
# ---------------------------------------------------------------------------


class TestComposeStanza:
    def test_caddy_preview_service_defined(self, compose_doc: dict) -> None:
        assert "caddy-preview" in compose_doc["services"], (
            "caddy-preview service stanza missing from docker-compose.yml"
        )

    def test_caddy_built_from_local_dockerfile_with_pinned_base(
        self, compose_doc: dict,
    ) -> None:
        # T10.2: the preview proxy is now a CUSTOM build, not a stock
        # image — ``caddy:2-alpine`` can't solve the ACME DNS-01 challenge
        # (the DNS-provider plugins aren't compiled in), and a wildcard
        # cert is only obtainable via DNS-01.  The version pin moved from
        # compose ``image:`` to the Dockerfile (``ARG CADDY_VERSION`` +
        # ``FROM caddy:<ver>-alpine``) so ops still see upgrades as
        # intentional.
        svc = compose_doc["services"]["caddy-preview"]
        assert "image" not in svc, (
            "caddy-preview must build from ./caddy (custom Caddy with the "
            "DNS-01 plugins), not pull a stock image"
        )
        assert svc["build"]["context"] == "./caddy"
        assert svc["build"]["dockerfile"] == "Dockerfile"
        dockerfile = (
            _REPO_ROOT / "infrastructure" / "caddy" / "Dockerfile"
        ).read_text(encoding="utf-8")
        # Base Caddy version pinned, alpine variant — upgrades explicit.
        assert "ARG CADDY_VERSION=" in dockerfile
        assert "FROM caddy:${CADDY_VERSION}-alpine" in dockerfile
        # The DNS-01 provider plugins that justify the custom build.
        assert "caddy-dns/cloudflare" in dockerfile
        assert "caddy-dns/route53" in dockerfile

    def test_proxy_ports_published_http_8081_https_8443(
        self, compose_doc: dict,
    ) -> None:
        # T10.2 tri-mode TLS publishes TWO host ports: HTTP 8081→:80
        # (8081 because the ui nginx container owns :80) and HTTPS
        # 8443→:443 (for ``internal`` / ``acme`` modes).  Env-parameterised
        # with collision-safe defaults so an operator can remap without
        # editing compose.  This pin surfaces a port collision or a
        # dropped HTTPS listener the moment the stanza changes.
        ports = compose_doc["services"]["caddy-preview"]["ports"]
        assert ports == [
            "${AI_COUNCIL_PREVIEW_HTTP_PORT:-8081}:80",
            "${AI_COUNCIL_PREVIEW_HTTPS_PORT:-8443}:443",
        ], f"caddy-preview should publish 8081:80 + 8443:443, got {ports!r}"

    def test_admin_port_not_published_to_host(
        self, compose_doc: dict,
    ) -> None:
        # The Caddy admin API is the route-mutation surface (T10.4
        # POSTs config patches here).  It MUST stay cluster-internal —
        # public exposure would let any host-network process register
        # arbitrary reverse-proxy routes.
        ports = compose_doc["services"]["caddy-preview"]["ports"]
        for entry in ports:
            assert not str(entry).startswith("2019"), (
                "Caddy admin API (:2019) must not be published to the "
                "host — runtime route-mutation surface is cluster-only"
            )
            assert ":2019" not in str(entry), (
                "Caddy admin API (:2019) must not be published to the "
                "host — runtime route-mutation surface is cluster-only"
            )

    def test_caddyfile_not_host_bind_mounted(self, compose_doc: dict) -> None:
        # T10.2: the Caddyfile is no longer a host bind-mount.  It is
        # image-baked as ``Caddyfile.template`` and rendered in-container
        # at start by ``docker-entrypoint.sh`` (envsubst per TLS mode), so
        # there is no host file to drift and no writable on-disk config
        # the proxy could clobber.  Assert nothing bind-mounts ``/etc/caddy``
        # (the config dir) — config comes from the image alone.
        volumes = compose_doc["services"]["caddy-preview"]["volumes"]
        caddy_config_mounts = [
            v for v in volumes
            if isinstance(v, str) and "/etc/caddy" in v
        ]
        assert caddy_config_mounts == [], (
            "caddy-preview must not bind-mount /etc/caddy — the Caddyfile is "
            "image-baked + entrypoint-rendered (T10.2), got "
            f"{caddy_config_mounts!r}"
        )

    def test_named_volumes_for_data_and_config(
        self, compose_doc: dict,
    ) -> None:
        # /data persists TLS certs (T10.2 will need it), /config
        # persists the admin API's running JSON so per-task routes
        # survive a restart.
        volumes = compose_doc["services"]["caddy-preview"]["volumes"]
        bind_targets = [
            str(v).split(":")[1] for v in volumes if ":" in str(v)
        ]
        assert "/data" in bind_targets
        assert "/config" in bind_targets

    def test_preview_domain_env_var_threaded(
        self, compose_doc: dict,
    ) -> None:
        env = compose_doc["services"]["caddy-preview"]["environment"]
        # Default keeps local dev working without operator action.
        # The ${VAR:-default} form mirrors the rest of the compose file.
        assert "AI_COUNCIL_PREVIEW_DOMAIN" in env
        assert (
            env["AI_COUNCIL_PREVIEW_DOMAIN"]
            == "${AI_COUNCIL_PREVIEW_DOMAIN:-preview.localhost}"
        )

    def test_tls_mode_env_vars_threaded(self, compose_doc: dict) -> None:
        # T10.2 tri-mode TLS (off|internal|acme) is selected entirely by
        # env — one image serves all three modes, no rebuild to switch.
        # Pin the mode selector + DNS-provider selector so a future edit
        # that drops them surfaces here, not at container start.  Default
        # ``off`` keeps local dev on plain HTTP (iframe-friendly).
        env = compose_doc["services"]["caddy-preview"]["environment"]
        assert (
            env["AI_COUNCIL_PREVIEW_TLS_MODE"]
            == "${AI_COUNCIL_PREVIEW_TLS_MODE:-off}"
        )
        assert "AI_COUNCIL_PREVIEW_DNS_PROVIDER" in env

    def test_healthcheck_uses_dedicated_endpoint(
        self, compose_doc: dict,
    ) -> None:
        # /healthz endpoint lives on the bare :80 listener (not the
        # wildcard host) so the check works without the preview domain
        # being resolvable inside the container.
        hc = compose_doc["services"]["caddy-preview"]["healthcheck"]
        cmd = " ".join(hc["test"][1:])
        assert "/healthz" in cmd, (
            f"healthcheck must hit /healthz, got {cmd!r}"
        )

    def test_volumes_declared_at_top_level(self, compose_doc: dict) -> None:
        # Named volumes need declaration in the top-level volumes block;
        # missing entry would let compose silently create an unnamed
        # volume that wouldn't be reused across restarts.
        top_level = compose_doc["volumes"]
        assert "caddy-preview-data" in top_level
        assert "caddy-preview-config" in top_level

    def test_no_resume_flag_in_command_override(
        self, compose_doc: dict,
    ) -> None:
        # Architectural pin (T10.1 hand-off to T10.4):
        # ``caddy:2-alpine`` default CMD is
        # ``caddy run --config /etc/caddy/Caddyfile --adapter caddyfile``
        # — no ``--resume``.  This means:
        #   * Caddyfile is the source of truth on every boot
        #     (operator can edit the file and a restart picks it up)
        #   * Runtime per-task routes installed by T10.4 via the admin
        #     API DO NOT survive container restart
        #   * T10.4 must implement a reconciliation loop that re-posts
        #     active routes on agent reconnect, sourced from
        #     state-service's ``dev_server`` registry (the durable
        #     source of truth)
        #
        # Adding ``--resume`` would flip these semantics: autosave.json
        # would override Caddyfile edits, runtime routes would survive,
        # but operator Caddyfile changes would be silently ignored.  That
        # trade-off should be a deliberate decision, not a quiet edit.
        svc = compose_doc["services"]["caddy-preview"]
        command = svc.get("command")
        if command is None:
            # Implicit: image's default CMD wins.  This is the desired
            # state for T10.1.
            return
        # If somebody added a ``command:`` override, make sure they did
        # not include ``--resume``.
        cmd_str = " ".join(command) if isinstance(command, list) else str(command)
        assert "--resume" not in cmd_str, (
            "compose ``command:`` override adds ``--resume`` — this flips "
            "the Caddyfile-vs-autosave precedence and breaks operator's "
            "ability to edit Caddyfile.  See T10.1 architectural pin in "
            "this test's docstring."
        )


# ---------------------------------------------------------------------------
# Caddyfile content
# ---------------------------------------------------------------------------


class TestCaddyfileContent:
    def test_admin_api_enabled(self, caddyfile_text: str) -> None:
        # Without an admin block, T10.4's runtime route patches would
        # have nowhere to land.
        assert "admin 0.0.0.0:2019" in caddyfile_text

    def test_wildcard_host_matcher_uses_env_var(
        self, caddyfile_text: str,
    ) -> None:
        # ``{$NAME:default}`` substitution is the standard Caddyfile
        # form for env-var interpolation; using it (not a hardcoded
        # domain) is what lets operators override at deploy time.
        assert (
            "*.{$AI_COUNCIL_PREVIEW_DOMAIN:preview.localhost}"
            in caddyfile_text
        )

    def test_default_response_is_503_not_404(
        self, caddyfile_text: str,
    ) -> None:
        # 503 = "service unavailable", not 404.  The task may exist —
        # the dev server just hasn't been started/registered.  Reading
        # this as 404 would mislead the operator into thinking the
        # task is gone.
        assert " 503" in caddyfile_text, (
            "Default response for unregistered preview must be 503"
        )

    def test_health_endpoint_present(self, caddyfile_text: str) -> None:
        # Pairs with the compose healthcheck (test above).
        assert "/healthz" in caddyfile_text

    def test_auto_https_disabled_for_t10_1(
        self, caddyfile_text: str,
    ) -> None:
        # T10.2 wires the DNS-01 wildcard cert.  Until then, on-the-fly
        # cert issuance for *.preview.localhost would fail (LE doesn't
        # issue for .localhost).  Pin the disable so a future edit that
        # re-enables auto_https without DNS-01 plugin would break this
        # test instead of breaking the container at boot.
        assert "auto_https off" in caddyfile_text

    def test_default_503_body_carries_operator_guidance(
        self, caddyfile_text: str,
    ) -> None:
        # The 503 body is the first user-visible signal when an operator
        # clicks a stale preview URL.  A generic "service unavailable"
        # would leave them guessing; the body must name the cause and
        # tell them where to go (Dev Server tab).  Pin both halves so a
        # later edit can't quietly shorten the message into uselessness.
        assert "No dev server registered" in caddyfile_text
        assert "Dev Server tab" in caddyfile_text

    def test_admin_api_security_model_documented(
        self, caddyfile_text: str,
    ) -> None:
        # T10.1 deliberately ships without admin-API authentication —
        # cluster-network IS the trust boundary.  The risk + the why-
        # we-can't-just-add-``origins`` empirical finding live in a
        # comment right above the ``admin`` directive so future
        # maintainers don't try to fix the wrong thing.  This test
        # pins the comment exists so the rationale survives a future
        # refactor.
        #
        # Caddy fmt wraps long comment lines, so the words can appear
        # across line breaks — collapse the text first before matching.
        collapsed = " ".join(caddyfile_text.split())
        assert "Security model" in collapsed
        assert "trust boundary" in collapsed
        # The empirical-test note prevents the next agent from reaching
        # for the ``origins`` directive as a security boundary.
        assert "CSRF" in collapsed or "DNS-rebinding" in collapsed
        # Also pin the explicit "origins is not source-IP firewall"
        # rationale so a later edit shortening the comment to just
        # "no admin auth" loses the don't-reach-for-origins lesson.
        assert "source-IP firewall" in collapsed


# ---------------------------------------------------------------------------
# .env.example
# ---------------------------------------------------------------------------


class TestEnvExample:
    def test_preview_domain_documented(
        self, env_example_text: str,
    ) -> None:
        # The env var MUST be documented in .env.example so operators
        # know it exists.  Commented-out so the default ("preview.localhost"
        # from compose) wins for local dev without operator action.
        assert "AI_COUNCIL_PREVIEW_DOMAIN" in env_example_text

    def test_browser_auto_resolve_explained(
        self, env_example_text: str,
    ) -> None:
        # If the operator opens .env.example to figure out why preview
        # URLs work without DNS, the explanation should be right there.
        # Searching for "localhost" + "RFC" together pins both halves
        # of the explanation.
        assert "RFC 6761" in env_example_text or "auto-resolve" in env_example_text
        assert "localhost" in env_example_text
