"""An install that serves the UI over HTTPS keeps the sign-in on HTTPS.

The TLS overlay (infrastructure/docker-compose.tls.yml, listed by `quickstart.sh --tls-cert` and by
the paid kit's `tls` mode) is the one switch for HTTPS. With it:

* the gateway marks its auth cookies `Secure` — a cookie without it is sent over any plain-HTTP
  request to the same host;
* the UI's plain-HTTP server sends a BROWSER's navigation (`Upgrade-Insecure-Requests: 1`) to
  HTTPS, so nobody signs in over `http://` and loses the `Secure` cookie the browser will not
  keep there; machine clients — `host_runtime.py` and `curl` fetching `/agent/`, hooks and MCP —
  send no such header and keep their plain-HTTP answers.

The entrypoint script is RUN, against a temporary nginx directory (`AI_COUNCIL_NGINX_DIR`), and
what it writes is read through the include of the real `ui/nginx.conf`. nginx itself is not run
here: the live check of OC-7.15 (knowledge/note/039a132301914739adb1d2eedfc0183f) ran the ui
image's nginx and the gateway.
"""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_COMPOSE = _REPO / "infrastructure" / "docker-compose.yml"
_TLS_OVERLAY = _REPO / "infrastructure" / "docker-compose.tls.yml"
_ENTRYPOINT = _REPO / "ui" / "docker-entrypoint.d" / "50-ai-council-tls.sh"
_HTTP_SERVER = _REPO / "ui" / "nginx.conf"
_NGINX_DIR = "/etc/nginx"


def _environment(path: Path, service: str) -> dict[str, str]:
    services = yaml.safe_load(path.read_text(encoding="utf-8"))["services"]
    env = (services.get(service) or {}).get("environment") or {}
    assert isinstance(env, dict), f"{path.name}: {service}.environment is not a mapping"
    return {str(k): str(v) for k, v in env.items()}


def _cookie_secure(*files: Path) -> str:
    """The value compose hands the gateway: a later file's key replaces an earlier one's."""
    merged: dict[str, str] = {}
    for path in files:
        merged.update(_environment(path, "api-gateway"))
    return merged["AI_COUNCIL_COOKIE_SECURE"]


def test_without_the_overlay_the_cookie_is_not_secure() -> None:
    """The control: plain HTTP on the base file, where a Secure cookie would break the sign-in."""
    assert _cookie_secure(_COMPOSE) == "${AI_COUNCIL_COOKIE_SECURE:-false}"


def test_the_overlay_makes_the_cookie_secure_whatever_env_says() -> None:
    """A literal, not `${…:-true}`: a `false` left in .env must not take Secure off HTTPS."""
    assert _cookie_secure(_COMPOSE, _TLS_OVERLAY) == "true"


def test_the_overlay_tells_the_ui_its_https_port() -> None:
    """The redirect has to name the host port HTTPS is published on, not the container's 443."""
    overlay = yaml.safe_load(_TLS_OVERLAY.read_text(encoding="utf-8"))["services"]["ui"]
    published = [p for p in overlay["ports"] if str(p).endswith(":443")]
    assert published, "the overlay no longer publishes the container's 443"
    host_side = str(published[0]).rsplit(":", 1)[0]
    assert _environment(_TLS_OVERLAY, "ui")["AI_COUNCIL_UI_HTTPS_PORT"] == host_side


def _http_server_includes() -> list[str]:
    """The include globs of the plain-HTTP server in ui/nginx.conf, besides the common file."""
    text = _HTTP_SERVER.read_text(encoding="utf-8")
    server = re.search(r"server\s*\{(?P<body>.*?)\n\}", text, re.S)
    assert server and re.search(r"listen\s+80;", server["body"]), "no plain-HTTP server in nginx.conf"
    return [
        g for g in re.findall(r"^\s*include\s+(\S+);", server["body"], re.M)
        if not g.endswith("ai-council-server-common.conf")
    ]


def _run_entrypoint(nginx_dir: Path, *, with_pair: bool, https_port: str | None) -> None:
    (nginx_dir / "conf.d").mkdir(parents=True, exist_ok=True)
    (nginx_dir / "tls").mkdir(exist_ok=True)
    for name in ("cert.pem", "key.pem"):
        pem = nginx_dir / "tls" / name
        if with_pair:
            pem.write_text("PEM\n", encoding="utf-8")
        else:
            pem.unlink(missing_ok=True)
    env = {"PATH": "/usr/bin:/bin", "AI_COUNCIL_NGINX_DIR": str(nginx_dir)}
    if https_port is not None:
        env["AI_COUNCIL_UI_HTTPS_PORT"] = https_port
    subprocess.run(["sh", str(_ENTRYPOINT)], check=True, env=env, capture_output=True, text=True)


def _what_the_http_server_reads(nginx_dir: Path) -> str:
    """The text nginx would include into the plain-HTTP server, read through nginx.conf's include."""
    globs = _http_server_includes()
    assert globs, "the plain-HTTP server includes nothing the entrypoint can write"
    found: list[Path] = []
    for glob in globs:
        assert glob.startswith(_NGINX_DIR + "/"), f"include {glob} is outside {_NGINX_DIR}"
        found += sorted(nginx_dir.glob(glob.removeprefix(_NGINX_DIR + "/")))
    return "".join(p.read_text(encoding="utf-8") for p in found)


@pytest.mark.parametrize(
    ("https_port", "location"),
    [
        (None, "https://$host$request_uri"),
        ("443", "https://$host$request_uri"),
        ("8443", "https://$host:8443$request_uri"),
    ],
    ids=["port-unset", "port-443", "port-8443"],
)
def test_with_a_certificate_a_browser_navigation_over_http_goes_to_https(
    tmp_path: Path, https_port: str | None, location: str
) -> None:
    _run_entrypoint(tmp_path, with_pair=True, https_port=https_port)
    snippet = _what_the_http_server_reads(tmp_path)
    condition = re.search(r"if\s*\(\$http_upgrade_insecure_requests\s*=\s*\"?1\"?\)\s*\{(?P<body>[^}]*)\}", snippet)
    assert condition, f"no redirect keyed on Upgrade-Insecure-Requests:\n{snippet}"
    assert re.search(rf"return\s+30[1278]\s+{re.escape(location)};", condition["body"]), snippet


def test_a_machine_request_over_http_is_not_redirected(tmp_path: Path) -> None:
    """Nothing in the snippet answers outside the browser's condition — `/agent/` stays plain HTTP."""
    _run_entrypoint(tmp_path, with_pair=True, https_port="443")
    snippet = _what_the_http_server_reads(tmp_path)
    outside = re.sub(r"if\s*\([^)]*\)\s*\{[^}]*\}", "", snippet)
    assert not re.search(r"^\s*(return|rewrite)\b", outside, re.M), snippet


def test_https_loads_after_the_shared_access_log_format(tmp_path: Path) -> None:
    _run_entrypoint(tmp_path, with_pair=True, https_port="443")
    [vhost] = (tmp_path / "conf.d").glob("*.conf")
    assert vhost.name > "default.conf"


def test_without_a_certificate_the_http_server_is_left_as_it_was(tmp_path: Path) -> None:
    """A stack that had TLS and no longer has it drops the redirect along with the HTTPS server."""
    _run_entrypoint(tmp_path, with_pair=True, https_port="443")
    _run_entrypoint(tmp_path, with_pair=False, https_port="443")
    assert "return" not in _what_the_http_server_reads(tmp_path)
    assert not list((tmp_path / "conf.d").glob("*.conf"))


def test_a_port_that_is_not_a_number_stops_the_entrypoint(tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError) as stopped:
        _run_entrypoint(tmp_path, with_pair=True, https_port="443; return 200")
    assert "AI_COUNCIL_UI_HTTPS_PORT" in stopped.value.stderr
