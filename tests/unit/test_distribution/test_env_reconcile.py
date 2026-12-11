"""scripts/env_reconcile.py — the one writer of a stack's .env, driven for real.

Production 2026-09-17: an optional component had been broken for three weeks because no
deploy path writes the variables a release introduces. The bundle's upgrade backfilled
three variables ad hoc, ``deploy-stack.sh`` wrote nothing, and two ``set_env``
implementations disagreed about commented template lines. The tool under test is
the single answer to "what must this .env gain before ``compose up``".

Every test here runs the SCRIPT as a subprocess against a throwaway .env and
compose set, with a FAKE ``docker`` as the only thing on PATH. The fake answers the
two questions the tool may ask (``compose ... config --format json`` and
``volume ls``) from files the test writes, logs every call, and refuses any other
verb — so a tool that tried to create, remove or start something fails here by
name instead of touching the machine.

The shape the fake returns for ``config`` is the one compose prints, measured
2026-09-17 on docker compose v2.32.4 against a scratch project (probe, re-runnable):

    docker compose --project-directory P -f P/c.yml config --format json
      -> {"name": "probe-top", "volumes": {"data": {"name": "probe-top_data"},
          "named-explicit": {"name": "my-explicit-vol"}}, ...}

One test hands ``compose ... config`` to the REAL compose instead: the fake answered any
arguments, and the first version of the tool asked with ``--no-interpolate`` — which the
real compose refuses on the base file of this very stack (see that test).

and ``COMPOSE_PROJECT_NAME=fromenv`` in the env file turns that into ``fromenv`` /
``fromenv_data`` — which is why the tool asks compose for the project name instead
of reading ``name:`` out of the file. Label filters on ``volume ls`` AND together and
``--filter name=`` matches a substring (same day, same daemon): the fake does both.

The compose fixtures are generated from the manifest for the behaviour under test.
That the compose files reference the manifest's variables in these shapes is held by
test_the_env_manifest_covers_the_open_compose_files.py, not assumed here.

The manifest under test is the open one plus two entries this file adds (``_STAND_INS``):
an overlay's own admin password and a variable nothing reads any more. The open stack
has neither, and the tool's handling of both is what an overlay relies on.
"""

from __future__ import annotations

import base64
import errno
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

import pytest

_REPO = Path(__file__).resolve().parents[3]
_SCRIPT = _REPO / "scripts" / "env_reconcile.py"
_MANIFEST = _REPO / "infrastructure" / "env-manifest.json"
_KIT_TEMPLATE = _REPO / "scripts" / "distribution" / "kit" / "env.example"
_DEV_TEMPLATE = _REPO / "infrastructure" / ".env.example"

_OVERLAY_SECRET = "OVERLAY_ADMIN_PASSWORD"
_RETIRED = "RETIRED_TOKEN"
_STAND_INS = (
    {
        "name": _OVERLAY_SECRET,
        "kind": "secret",
        "generator": "password_every_class",
        "why": "stand-in: an overlay's admin password, generated only while the overlay is deployed",
    },
    {"name": _RETIRED, "kind": "obsolete", "why": "stand-in: nothing reads this line and it can be deleted"},
)

# A stdlib-only script starts in well under a second. The ceiling only turns a hang
# into a failure; it is not a performance assertion (knowledge/note/76b5150c...:
# a subprocess timeout in a unit test measures the machine, not the code).
_RUN_TIMEOUT_S = 120

_NOT_A_DOCKER_DAEMON = (
    "Cannot connect to the Docker daemon at unix:///var/run/docker.sock. "
    "Is the docker daemon running?"
)

_FAKE_DOCKER = '''#!{python}
"""Stands in for the docker CLI: answers env_reconcile's two questions, logs every call."""
import json
import os
import sys

state = os.environ["FAKE_DOCKER_STATE"]
argv = sys.argv[1:]
with open(os.path.join(state, "calls.jsonl"), "a", encoding="utf-8") as fh:
    fh.write(json.dumps(argv) + "\\n")

failure = os.path.join(state, "fail")
if os.path.exists(failure):
    with open(failure, encoding="utf-8") as fh:
        sys.stderr.write(fh.read())
    sys.exit(1)

if argv[:1] == ["compose"] and "config" in argv:
    real = os.environ.get("FAKE_DOCKER_REAL_COMPOSE")
    if real:
        os.execv(real, [real, *argv])
    with open(os.path.join(state, "config.json"), encoding="utf-8") as fh:
        sys.stdout.write(fh.read())
    sys.exit(0)

if argv[:2] == ["volume", "ls"]:
    with open(os.path.join(state, "volumes.json"), encoding="utf-8") as fh:
        volumes = json.load(fh)
    filters = [argv[i + 1] for i, arg in enumerate(argv[:-1]) if arg in ("--filter", "-f")]

    def keep(volume):
        for spec in filters:
            kind, _, wanted = spec.partition("=")
            if kind == "label":
                key, has_value, value = wanted.partition("=")
                labels = volume.get("labels", {{}})
                if key not in labels or (has_value and labels[key] != value):
                    return False
            elif kind == "name":
                if wanted not in volume["name"]:  # docker matches a SUBSTRING
                    return False
            else:
                sys.stderr.write("fake docker: unsupported filter " + spec + "\\n")
                sys.exit(97)
        return True

    for volume in volumes:
        if keep(volume):
            print(volume["name"])
    sys.exit(0)

sys.stderr.write("fake docker: unexpected call: " + " ".join(argv) + "\\n")
sys.exit(97)
'''


# --------------------------------------------------------------------------- manifest


def _manifest() -> dict:
    """The open manifest plus this file's stand-ins, in the shape ``load_manifest`` reads."""
    manifest = json.loads(_MANIFEST.read_text("utf-8"))
    manifest["variables"] = [*manifest["variables"], *_STAND_INS]
    return manifest


def _entries(kind: str) -> list[dict]:
    return [entry for entry in _manifest()["variables"] if entry["kind"] == kind]


def _entry(name: str) -> dict:
    matches = [entry for entry in _manifest()["variables"] if entry["name"] == name]
    assert matches, f"{name} is neither in {_MANIFEST} nor a stand-in of this file"
    return matches[0]


def _compose_referencing(entries: Iterable[dict], *, no_default: Iterable[str] = ()) -> str:
    """A compose file consuming each entry in the shape the shipped files use.

    A ``replace_default`` secret gets a dev default (``${POSTGRES_PASSWORD:-password}``),
    a guarded secret whose empty value is its default gets that (``${KEYS:-[]}``),
    everything else is referenced bare (``${AI_COUNCIL_JWT_SECRET}``).
    """
    bare = set(no_default)
    lines = [
        "name: ai-council",
        "services:",
        "  consumer:",
        "    image: consumer:latest",
        "    environment:",
    ]
    volumes: set[str] = set()
    for entry in entries:
        name = entry["name"]
        if name in bare:
            reference = f"${{{name}}}"
        elif entry.get("replace_default"):
            reference = f"${{{name}:-dev-default}}"
        elif entry.get("guard_volume") and entry.get("empty_values"):
            reference = f"${{{name}:-{entry['empty_values'][0]}}}"
        else:
            reference = f"${{{name}}}"
        lines.append(f"      {name}: {reference}")
        if entry.get("guard_volume"):
            volumes.add(entry["guard_volume"])
    if volumes:
        lines.append("volumes:")
        lines.extend(f"  {volume}:" for volume in sorted(volumes))
    return "\n".join(lines) + "\n"


def _complete_env(*, missing: Iterable[str] = (), skip: Iterable[str] = ()) -> str:
    """Every secret set to a distinctive value; ``missing`` ones as template lines."""
    absent = set(missing)
    left_out = set(skip)
    lines = ["# stack env", "AI_COUNCIL_LOG_LEVEL=info"]
    for entry in _entries("secret"):
        name = entry["name"]
        if name in left_out:
            continue
        if name in absent:
            lines.append(f"# {name}=")
        elif entry["generator"] == "fernet_key_list":
            key = base64.urlsafe_b64encode(b"k" * 32).decode()
            lines.append(f'{name}=["{key}"]')
        else:
            lines.append(f"{name}=existing-{name.lower().replace('_', '-')}-value")
    return "\n".join(lines) + "\n"


def _read_env(path: Path) -> dict[str, str]:
    """Last active KEY=value per key — the reading compose applies (measured above)."""
    values: dict[str, str] = {}
    for line in path.read_text("utf-8").splitlines():
        match = re.match(r"^(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
        if match:
            values[match.group(1)] = match.group(2)
    return values


def _compose_volume(key: str, *, project: str = "ai-council", name: str | None = None) -> dict:
    """A volume record the way compose creates it: canonical name plus both labels."""
    return {
        "name": name or f"{project}_{key}",
        "labels": {
            "com.docker.compose.project": project,
            "com.docker.compose.volume": key,
        },
    }


# ------------------------------------------------------------------------ generators


def _check_token_urlsafe_32(value: str) -> None:
    assert re.fullmatch(r"[A-Za-z0-9_-]{43}", value), "not token_urlsafe(32)"


def _check_password(value: str) -> None:
    assert re.fullmatch(r"[A-Za-z0-9_-]{32}", value), "not token_urlsafe(24)"


def _check_fernet_key_list(value: str) -> None:
    keys = json.loads(value)
    assert isinstance(keys, list) and len(keys) == 1, "not a one-key JSON list"
    assert isinstance(keys[0], str) and len(keys[0]) == 44
    assert len(base64.urlsafe_b64decode(keys[0])) == 32, "a Fernet key is 32 bytes"


def _check_password_every_class(value: str) -> None:
    """A policy that wants every character class, plus what .env and a shell `source` survive."""
    special = set("-_.@%^*+=")
    unsafe = set("&\\|$`\"'#()! \t")
    assert len(value) >= 12, f"too short: {value!r}"
    assert any(c.isupper() for c in value), f"no uppercase: {value!r}"
    assert any(c.islower() for c in value), f"no lowercase: {value!r}"
    assert any(c.isdigit() for c in value), f"no digit: {value!r}"
    assert any(c in special for c in value), f"no special character: {value!r}"
    assert not (set(value) & unsafe), f"unsafe character: {value!r}"


_FORMAT_CHECKS: dict[str, Callable[[str], None]] = {
    "token_urlsafe_32": _check_token_urlsafe_32,
    "password": _check_password,
    "fernet_key_list": _check_fernet_key_list,
    "password_every_class": _check_password_every_class,
}


def _import_tool() -> ModuleType:
    spec = importlib.util.spec_from_file_location("env_reconcile", _SCRIPT)
    assert spec is not None and spec.loader is not None, f"cannot load {_SCRIPT}"
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ----------------------------------------------------------------------------- stand


@dataclass
class Run:
    returncode: int
    stdout: str
    stderr: str

    @property
    def lines(self) -> list[str]:
        return [line for line in self.stdout.splitlines() if line.strip()]

    @property
    def output(self) -> str:
        return self.stdout + self.stderr

    @property
    def report(self) -> str:
        return f"exit {self.returncode}\n--- stdout\n{self.stdout}--- stderr\n{self.stderr}"


class Stand:
    """A project directory, its .env, and a fake docker that is the whole PATH."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.state = root / "docker-state"
        self.project = root / "stack"
        for directory in (self.bin, self.state, self.project):
            directory.mkdir()
        self.env_file = self.project / ".env"
        self.manifest = root / "env-manifest.json"
        self.manifest.write_text(json.dumps(_manifest()), "utf-8")
        self.extra_env: dict[str, str] = {}
        fake = self.bin / "docker"
        fake.write_text(_FAKE_DOCKER.format(python=sys.executable), "utf-8")
        fake.chmod(0o755)
        self.config({"postgres-data": {"name": "ai-council_postgres-data"}})
        self.volumes()

    def config(self, volumes: dict[str, dict], *, project: str = "ai-council") -> None:
        payload = {"name": project, "services": {}, "volumes": volumes}
        (self.state / "config.json").write_text(json.dumps(payload), "utf-8")

    def volumes(self, *records: dict) -> None:
        (self.state / "volumes.json").write_text(json.dumps(list(records)), "utf-8")

    def docker_fails(self, message: str) -> None:
        (self.state / "fail").write_text(message + "\n", "utf-8")

    def compose(self, name: str, text: str) -> Path:
        path = self.project / name
        path.write_text(text, "utf-8")
        return path

    def calls(self) -> list[list[str]]:
        log = self.state / "calls.jsonl"
        if not log.exists():
            return []
        return [json.loads(line) for line in log.read_text("utf-8").splitlines()]

    def _env(self, path_dirs: list[Path]) -> dict[str, str]:
        return {
            "PATH": os.pathsep.join(str(d) for d in path_dirs),
            "FAKE_DOCKER_STATE": str(self.state),
            "LANG": "C.UTF-8",
            **self.extra_env,
        }

    def apply(
        self,
        *compose_files: Path,
        dry_run: bool = False,
        manifest: Path | None = None,
        docker_on_path: bool = True,
    ) -> Run:
        argv = [sys.executable, str(_SCRIPT), "apply"]
        if dry_run:
            argv.append("--dry-run")
        argv += [
            "--env-file", str(self.env_file),
            "--manifest", str(manifest or self.manifest),
            "--project-directory", str(self.project),
        ]
        for compose_file in compose_files:
            argv += ["-f", str(compose_file)]
        empty = self.root / "empty-path"
        empty.mkdir(exist_ok=True)
        path_dirs = [self.bin] if docker_on_path else [empty]
        return self._run(argv, self._env(path_dirs), stdin=b"")

    def set(self, key: str, value: bytes) -> Run:
        argv = [sys.executable, str(_SCRIPT), "set", key, "--env-file", str(self.env_file)]
        return self._run(argv, self._env([self.bin]), stdin=value)

    @staticmethod
    def _run(argv: list[str], env: dict[str, str], *, stdin: bytes) -> Run:
        completed = subprocess.run(
            argv,
            input=stdin,
            env=env,
            capture_output=True,
            timeout=_RUN_TIMEOUT_S,
            check=False,
        )
        return Run(
            completed.returncode,
            completed.stdout.decode("utf-8", "replace"),
            completed.stderr.decode("utf-8", "replace"),
        )


@pytest.fixture
def stand(tmp_path: Path) -> Stand:
    return Stand(tmp_path)


# ------------------------------------------------------------------------ apply: add


def test_a_commented_template_line_becomes_the_assignment_in_place_and_mode_is_kept(
    stand: Stand,
) -> None:
    body = _complete_env(skip={_OVERLAY_SECRET}).splitlines()
    lines = [*body[:2], "# The overlay's admin", f"# {_OVERLAY_SECRET}=", *body[2:]]
    stand.env_file.write_text("\n".join(lines) + "\n", "utf-8")
    stand.env_file.chmod(0o640)
    others = [e for e in _entries("secret") if e["name"] != _OVERLAY_SECRET]
    base = stand.compose("stack.yml", _compose_referencing(others))
    overlay = stand.compose("overlay.yml", _compose_referencing([_entry(_OVERLAY_SECRET)]))

    run = stand.apply(base, overlay)

    assert run.returncode == 0, run.report
    after = stand.env_file.read_text("utf-8").splitlines()
    assert len(after) == len(lines)
    index = lines.index(f"# {_OVERLAY_SECRET}=")
    assert after[index].startswith(f"{_OVERLAY_SECRET}=")
    _check_password_every_class(after[index].split("=", 1)[1])
    assert after[:index] + after[index + 1 :] == lines[:index] + lines[index + 1 :]
    assert stat.S_IMODE(stand.env_file.stat().st_mode) == 0o640
    assert sorted(p.name for p in stand.project.iterdir()) == [".env", "overlay.yml", "stack.yml"]


def test_values_that_are_already_set_are_never_touched(stand: Stand) -> None:
    """No volumes exist, so a tool that misread any of these as missing WOULD write."""
    secrets_ = _entries("secret")
    shapes = [
        lambda name, value: f"{name}={value}",
        lambda name, value: f"export {name}={value}",
        lambda name, value: f'{name}="{value}"',
        lambda name, value: f"{name}={value}  # set by hand",
    ]
    lines = ["# hand-edited", "AI_COUNCIL_PROJECTS_DIR=/srv/projects", ""]
    for index, entry in enumerate(secrets_):
        value = f"hand-set-{index}-value"
        if entry["generator"] == "fernet_key_list":
            value = '["' + base64.urlsafe_b64encode(bytes([index]) * 32).decode() + '"]'
            lines.append(f"{entry['name']}={value}")
            continue
        lines.append(shapes[index % len(shapes)](entry["name"], value))
    stand.env_file.write_text("\n".join(lines) + "\n", "utf-8")
    compose = stand.compose("stack.yml", _compose_referencing(secrets_))
    before = stand.env_file.read_bytes()

    run = stand.apply(compose)

    assert run.returncode == 0, run.report
    assert run.lines == ["env: nothing to reconcile"]
    assert stand.env_file.read_bytes() == before
    assert stand.calls() == [], "docker was asked although nothing guarded was missing"


# ---------------------------------------------------------------- apply: guard volume


def test_an_existing_store_keeps_its_compose_default_and_nothing_is_written(stand: Stand) -> None:
    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    compose = stand.compose("stack.yml", _compose_referencing(_entries("secret")))
    stand.volumes(_compose_volume("postgres-data"))
    before = stand.env_file.read_bytes()

    run = stand.apply(compose)

    assert run.returncode == 0, run.report
    assert run.lines == [
        "KEPT-DEFAULT POSTGRES_PASSWORD (volume postgres-data exists; "
        "rotating would lock the stack out)"
    ]
    assert stand.env_file.read_bytes() == before


def test_an_existing_store_without_a_compose_default_stops_for_a_person(stand: Stand) -> None:
    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    compose = stand.compose(
        "stack.yml",
        _compose_referencing(_entries("secret"), no_default={"POSTGRES_PASSWORD"}),
    )
    stand.volumes(_compose_volume("postgres-data"))
    before = stand.env_file.read_bytes()

    run = stand.apply(compose)

    assert run.returncode == 2, run.report
    assert run.lines == [f"MISSING POSTGRES_PASSWORD: {_entry('POSTGRES_PASSWORD')['remedy']}"]
    assert stand.env_file.read_bytes() == before


def test_a_guarded_secret_whose_default_is_the_empty_value_is_never_kept(stand: Stand) -> None:
    """``${KEYS:-[]}`` has a default, but ``[]`` is exactly the broken state."""
    text = _complete_env().replace(
        next(
            line
            for line in _complete_env().splitlines()
            if line.startswith("AI_COUNCIL_TOKEN_ENCRYPTION_KEYS=")
        ),
        "AI_COUNCIL_TOKEN_ENCRYPTION_KEYS=[]",
    )
    stand.env_file.write_text(text, "utf-8")
    compose = stand.compose("stack.yml", _compose_referencing(_entries("secret")))
    stand.volumes(_compose_volume("postgres-data"))
    before = stand.env_file.read_bytes()

    run = stand.apply(compose)

    keys = _entry("AI_COUNCIL_TOKEN_ENCRYPTION_KEYS")
    assert run.returncode == 2, run.report
    assert run.lines == [f"MISSING AI_COUNCIL_TOKEN_ENCRYPTION_KEYS: {keys['remedy']}"]
    assert stand.env_file.read_bytes() == before


@pytest.mark.parametrize(
    ("config_volumes", "records", "exists"),
    [
        pytest.param(
            {"postgres-data": {"name": "ai-council_postgres-data"}},
            [_compose_volume("postgres-data")],
            True,
            id="created-by-compose",
        ),
        pytest.param(
            {"postgres-data": {"name": "ai-council_postgres-data"}},
            [_compose_volume("postgres-data", name="legacy-name-from-an-older-release")],
            True,
            id="labels-only",
        ),
        pytest.param(
            {"postgres-data": {"name": "ai-council_postgres-data"}},
            [{"name": "ai-council_postgres-data", "labels": {}}],
            True,
            id="exact-name-only",
        ),
        pytest.param(
            {"postgres-data": {"name": "pinned-pg-store"}},
            [{"name": "pinned-pg-store", "labels": {}}],
            True,
            id="explicit-name-in-compose",
        ),
        pytest.param(
            {"postgres-data": {"name": "ai-council_postgres-data"}},
            [
                {"name": "ai-council_postgres-data-old", "labels": {}},
                _compose_volume("postgres-data", project="another-stack"),
            ],
            False,
            id="substring-and-foreign-project-decoys",
        ),
    ],
)
def test_a_store_is_recognised_by_its_labels_or_its_exact_name_and_nothing_else(
    stand: Stand, config_volumes: dict, records: list[dict], exists: bool
) -> None:
    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    compose = stand.compose("stack.yml", _compose_referencing(_entries("secret")))
    stand.config(config_volumes)
    stand.volumes(*records)

    run = stand.apply(compose)

    assert run.returncode == 0, run.report
    if exists:
        assert [line.split(" ", 1)[0] for line in run.lines] == ["KEPT-DEFAULT"], run.report
    else:
        assert run.lines == [f"ADDED POSTGRES_PASSWORD (secret: {_entry('POSTGRES_PASSWORD')['why']})"]
        _check_password(_read_env(stand.env_file)["POSTGRES_PASSWORD"])


def test_the_project_is_named_by_compose_from_the_same_env_file(stand: Stand) -> None:
    """COMPOSE_PROJECT_NAME beats ``name:`` — so the tool must ask compose, with this .env."""
    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    compose = stand.compose("stack.yml", _compose_referencing(_entries("secret")))
    stand.config({"postgres-data": {"name": "fromenv_postgres-data"}}, project="fromenv")
    # A volume for the project name the FILE declares must not count; fromenv's must.
    stand.volumes(_compose_volume("postgres-data", project="ai-council", name="decoy"))

    decoy_only = stand.apply(compose)
    assert decoy_only.lines == [
        f"ADDED POSTGRES_PASSWORD (secret: {_entry('POSTGRES_PASSWORD')['why']})"
    ], decoy_only.report

    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    stand.volumes(_compose_volume("postgres-data", project="fromenv", name="real"))
    (stand.state / "calls.jsonl").unlink()
    real = stand.apply(compose)
    assert [line.split(" ", 1)[0] for line in real.lines] == ["KEPT-DEFAULT"], real.report

    config_calls = [call for call in stand.calls() if call[:1] == ["compose"]]
    assert len(config_calls) == 1
    call = config_calls[0]
    assert call[call.index("--project-directory") + 1] == str(stand.project)
    assert call[call.index("--env-file") + 1] == str(stand.env_file)
    assert [call[i + 1] for i, arg in enumerate(call) if arg == "-f"] == [str(compose)]
    # Interpolating, the way `compose up` reads the files: `--no-interpolate` makes compose
    # refuse this stack's own base file (the real-compose test below).
    assert "config" in call and "--no-interpolate" not in call
    assert call[call.index("--format") + 1] == "json"


def _real_docker_with_compose() -> str | None:
    docker = shutil.which("docker")
    if docker is None:
        return None
    try:
        version = subprocess.run(
            [docker, "compose", "version"], capture_output=True, timeout=_RUN_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return docker if version.returncode == 0 else None


def test_the_store_probe_reads_the_stack_through_the_real_compose(stand: Stand) -> None:
    """The fake answered ANY config call, so the tool's real question was never asked.

    Measured on the dev stand 2026-09-17 (compose v2.32.4), running the tool against the
    stand's own files: every ``config --no-interpolate`` variant exits 1 on the base file,
    ``invalid spec: ${AI_COUNCIL_PROJECTS_DIR:-..}:/projects:ro: too many colons``, so a
    deploy whose .env lacked POSTGRES_PASSWORD stopped for a person over a store question
    compose could have answered. Interpolating is the reading ``compose up`` makes — and it
    exits 15 on the TLS overlay while its certificate paths are unset, which is why a
    missing ``required`` path gets a placeholder for that one call. Compose parses; only
    ``volume ls`` stays fake, so nothing touches the daemon.
    """
    real = _real_docker_with_compose()
    if real is None:
        pytest.skip("no `docker compose` here: the probe's real door is unverified on this machine")
    stand.extra_env = {"FAKE_DOCKER_REAL_COMPOSE": real, "HOME": os.environ.get("HOME", "")}
    if os.environ.get("DOCKER_CONFIG"):
        stand.extra_env["DOCKER_CONFIG"] = os.environ["DOCKER_CONFIG"]

    project = "envreconcile-probe"
    base_text = _compose_referencing(_entries("secret")).replace(
        "    environment:\n",
        # The base compose's own bind-mount shape: a default inside short volume syntax.
        "    volumes:\n      - ${AIC_PROBE_PROJECTS_DIR:-..}:/projects:ro\n    environment:\n",
        1,
    ).replace("name: ai-council", f"name: {project}", 1)
    base = stand.compose("stack.yml", base_text)
    tls = stand.compose(
        "tls.yml",
        "services:\n  consumer:\n    volumes:\n"
        '      - "${AI_COUNCIL_UI_TLS_CERT}:/etc/nginx/tls/cert.pem:ro"\n'
        '      - "${AI_COUNCIL_UI_TLS_KEY}:/etc/nginx/tls/key.pem:ro"\n',
    )
    added = f"ADDED POSTGRES_PASSWORD (secret: {_entry('POSTGRES_PASSWORD')['why']})"

    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    base_only = stand.apply(base)
    assert base_only.returncode == 0, base_only.report
    assert base_only.lines == [added], base_only.report

    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    with_tls = stand.apply(base, tls)
    assert with_tls.returncode == 2, with_tls.report
    assert added in with_tls.lines, with_tls.report
    assert sorted(line.split(":", 1)[0] for line in with_tls.lines if line.startswith("MISSING")) == [
        "MISSING AI_COUNCIL_UI_TLS_CERT", "MISSING AI_COUNCIL_UI_TLS_KEY",
    ], with_tls.report

    # Positive control: the project name real compose returned is the one the label filter
    # asks about — a volume of THAT project makes the store exist.
    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    stand.volumes(_compose_volume("postgres-data", project=project))
    existing = stand.apply(base, tls)
    assert any(line.startswith("KEPT-DEFAULT POSTGRES_PASSWORD") for line in existing.lines), existing.report
    assert "POSTGRES_PASSWORD" not in _read_env(stand.env_file)


def test_a_volume_name_built_from_a_placeholder_is_not_an_answer(stand: Stand) -> None:
    """A placeholder only lets compose PARSE; a name made from it names nothing real.

    Were a guard volume's name derived from a missing required variable, the probe would
    look for a volume nobody could have created, call the store absent, and generate a
    password for a database that exists. It refuses instead.
    """
    tool = _import_tool()
    stand.env_file.write_text(_complete_env(missing={"POSTGRES_PASSWORD"}), "utf-8")
    compose = stand.compose(
        "stack.yml",
        _compose_referencing(_entries("secret"))
        + "x-tls:\n  cert: ${AI_COUNCIL_UI_TLS_CERT}\n",
    )
    stand.config({"postgres-data": {"name": f"{tool.PLACEHOLDER}_postgres-data"}})

    run = stand.apply(compose)

    assert run.returncode == 2, run.report
    assert any(
        line.startswith("MISSING POSTGRES_PASSWORD: could not tell whether volume postgres-data exists")
        and "depends on AI_COUNCIL_UI_TLS_CERT" in line
        for line in run.lines
    ), run.report
    assert "POSTGRES_PASSWORD" not in _read_env(stand.env_file)


# --------------------------------------------------------------- apply: applicability


def test_an_overlay_secret_is_managed_only_when_its_overlay_is_deployed(stand: Stand) -> None:
    others = [e for e in _entries("secret") if e["name"] != _OVERLAY_SECRET]
    stand.env_file.write_text(_complete_env(missing={_OVERLAY_SECRET}), "utf-8")
    base = stand.compose("stack.yml", _compose_referencing(others))
    overlay = stand.compose("overlay.yml", _compose_referencing([_entry(_OVERLAY_SECRET)]))
    before = stand.env_file.read_bytes()

    without = stand.apply(base)
    assert without.returncode == 0, without.report
    assert without.lines == ["env: nothing to reconcile"]
    assert stand.env_file.read_bytes() == before

    with_overlay = stand.apply(base, overlay)
    assert with_overlay.returncode == 0, with_overlay.report
    assert with_overlay.lines == [
        f"ADDED {_OVERLAY_SECRET} (secret: {_entry(_OVERLAY_SECRET)['why']})"
    ]


_NOT_REFERENCES = """\
services:
  overlay-one-shot:
    image: analysis-worker
    # OVERLAY_ADMIN_PASSWORD: ${OVERLAY_ADMIN_PASSWORD}
    command: ["sh", "-c", "echo $${OVERLAY_ADMIN_PASSWORD}"]
    environment:
      MODE: provision  # reads ${OVERLAY_ADMIN_PASSWORD}
"""

_BLOCK_SCALAR_REFERENCE = """\
services:
  overlay-one-shot:
    image: analysis-worker
    command:
      - |
        # a shell comment inside a block scalar is NOT a YAML comment:
        # compose interpolates ${OVERLAY_ADMIN_PASSWORD} on this line
        exec provision
"""


def test_escaped_and_commented_references_do_not_count_but_block_scalar_lines_do(
    stand: Stand,
) -> None:
    others = [e for e in _entries("secret") if e["name"] != _OVERLAY_SECRET]
    stand.env_file.write_text(_complete_env(missing={_OVERLAY_SECRET}), "utf-8")
    base = stand.compose("stack.yml", _compose_referencing(others))
    before = stand.env_file.read_bytes()

    not_referenced = stand.apply(base, stand.compose("comments.yml", _NOT_REFERENCES))
    assert not_referenced.returncode == 0, not_referenced.report
    assert not_referenced.lines == ["env: nothing to reconcile"]
    assert stand.env_file.read_bytes() == before

    referenced = stand.apply(base, stand.compose("block.yml", _BLOCK_SCALAR_REFERENCE))
    assert referenced.returncode == 0, referenced.report
    assert [line.split(" ", 2)[:2] for line in referenced.lines] == [
        ["ADDED", _OVERLAY_SECRET]
    ]


def test_a_required_variable_is_reported_and_never_written(stand: Stand) -> None:
    required = _entries("required")
    assert required, "the manifest declares no required variable — this test is vacuous"
    stand.env_file.write_text(_complete_env(), "utf-8")
    base = stand.compose("stack.yml", _compose_referencing(_entries("secret")))
    overlay = stand.compose("tls.yml", _compose_referencing(required))
    before = stand.env_file.read_bytes()

    run = stand.apply(base, overlay)

    assert run.returncode == 2, run.report
    assert run.lines == [f"MISSING {e['name']}: {e['remedy']}" for e in required]
    assert stand.env_file.read_bytes() == before


def test_an_obsolete_variable_is_reported_and_left_alone(stand: Stand) -> None:
    token = "planted_obsolete_token_0123456789"
    stand.env_file.write_text(_complete_env() + f"{_RETIRED}={token}\n", "utf-8")
    compose = stand.compose("stack.yml", _compose_referencing(_entries("secret")))
    before = stand.env_file.read_bytes()

    run = stand.apply(compose)

    obsolete = _entry(_RETIRED)
    assert obsolete["kind"] == "obsolete"
    assert run.returncode == 0, run.report
    assert run.lines == [f"OBSOLETE {_RETIRED}: {obsolete['why']}"]
    assert stand.env_file.read_bytes() == before
    assert token not in run.output


# -------------------------------------------------------------------- apply: failures


def test_a_missing_env_file_stops_for_a_person(stand: Stand) -> None:
    compose = stand.compose("stack.yml", _compose_referencing(_entries("secret")))

    run = stand.apply(compose)

    assert run.returncode == 2, run.report
    assert str(stand.env_file) in run.output
    assert not stand.env_file.exists()


def test_an_invalid_manifest_is_a_crash_with_a_message_and_no_traceback(
    stand: Stand, tmp_path: Path
) -> None:
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "version": 1,
                "variables": [
                    {"name": "X_SECRET", "kind": "secret", "generator": "no-such-generator", "why": "w"}
                ],
            }
        ),
        "utf-8",
    )
    stand.env_file.write_text(_complete_env(), "utf-8")
    compose = stand.compose("stack.yml", _compose_referencing(_entries("secret")))

    run = stand.apply(compose, manifest=manifest)

    assert run.returncode == 1, run.report
    assert "no-such-generator" in run.stderr
    assert "Traceback" not in run.output


# ---------------------------------------------------------------------------- merge


def _write_manifest(path: Path, variables: Iterable[dict], *, notes: str = "notes") -> Path:
    path.write_text(json.dumps({"version": 1, "notes": notes, "variables": list(variables)}), "utf-8")
    return path


def _merge(*argv: str) -> Run:
    return Stand._run([sys.executable, str(_SCRIPT), "merge", *argv], {"PATH": "", "LANG": "C.UTF-8"}, stdin=b"")


def test_merge_writes_one_manifest_with_every_part_in_order_and_the_tool_reads_it(tmp_path: Path) -> None:
    """A stack assembled from several parts ships one manifest (the release build writes it)."""
    first = _write_manifest(tmp_path / "first.json", [_entry("AI_COUNCIL_JWT_SECRET")], notes="kept")
    second = _write_manifest(tmp_path / "second.json", _STAND_INS, notes="not carried")

    run = _merge("--into", str(first), str(first), str(second))

    assert run.returncode == 0, run.report
    assert run.output == ""
    merged = json.loads(first.read_text("utf-8"))
    assert merged["notes"] == "kept"
    assert merged["variables"] == [_entry("AI_COUNCIL_JWT_SECRET"), *_STAND_INS]
    names = [entry.name for entry in _import_tool().load_manifest(first)]
    assert names == ["AI_COUNCIL_JWT_SECRET", _OVERLAY_SECRET, _RETIRED]


def test_merge_refuses_a_variable_two_parts_declare_and_writes_nothing(tmp_path: Path) -> None:
    first = _write_manifest(tmp_path / "first.json", [_entry(_OVERLAY_SECRET)])
    second = _write_manifest(tmp_path / "second.json", [_entry(_RETIRED), _entry(_OVERLAY_SECRET)])
    into = tmp_path / "merged.json"

    run = _merge("--into", str(into), str(first), str(second))

    assert run.returncode == 1, run.report
    assert _OVERLAY_SECRET in run.stderr and str(second) in run.stderr and str(first) in run.stderr
    assert not into.exists()


def test_merge_refuses_a_part_the_tool_could_not_apply(tmp_path: Path) -> None:
    good = _write_manifest(tmp_path / "good.json", [_entry(_RETIRED)])
    bad = _write_manifest(
        tmp_path / "bad.json",
        [{"name": "X_SECRET", "kind": "secret", "generator": "no-such-generator", "why": "w"}],
    )
    into = tmp_path / "merged.json"

    run = _merge("--into", str(into), str(good), str(bad))

    assert run.returncode == 1, run.report
    assert "no-such-generator" in run.stderr
    assert "Traceback" not in run.output
    assert not into.exists()


def test_an_unreadable_compose_file_is_a_crash_with_a_message(stand: Stand) -> None:
    stand.env_file.write_text(_complete_env(), "utf-8")

    run = stand.apply(stand.project / "does-not-exist.yml")

    assert run.returncode == 1, run.report
    assert "does-not-exist.yml" in run.stderr
    assert "Traceback" not in run.output


# ------------------------------------------------------------------------------- set


def test_set_replaces_the_effective_assignment_in_place_and_says_nothing(stand: Stand) -> None:
    stand.env_file.write_text("A=1\nexport KEY=old\nB=2\n", "utf-8")
    stand.env_file.chmod(0o640)

    run = stand.set("KEY", b"new-value-0123456789")

    assert run.returncode == 0, run.report
    assert stand.env_file.read_text("utf-8") == "A=1\nexport KEY=new-value-0123456789\nB=2\n"
    assert run.output == ""
    assert stat.S_IMODE(stand.env_file.stat().st_mode) == 0o640


def test_set_replaces_the_last_of_duplicate_assignments_because_the_last_one_wins(
    stand: Stand,
) -> None:
    stand.env_file.write_text("KEY=first\nA=1\nKEY=second\n", "utf-8")

    run = stand.set("KEY", b"third")

    assert run.returncode == 0, run.report
    assert stand.env_file.read_text("utf-8") == "KEY=first\nA=1\nKEY=third\n"


@pytest.mark.parametrize("template_line", ["# KEY=", "#KEY=example"])
def test_set_fills_a_commented_template_line_in_place(stand: Stand, template_line: str) -> None:
    stand.env_file.write_text(f"A=1\n{template_line}\nB=2\n", "utf-8")

    run = stand.set("KEY", b"filled")

    assert run.returncode == 0, run.report
    assert stand.env_file.read_text("utf-8") == "A=1\nKEY=filled\nB=2\n"


def test_set_does_not_mistake_an_indented_example_in_prose_for_a_template_line(
    stand: Stand,
) -> None:
    text = "# Example:\n#   KEY=example-from-the-docs\nA=1"
    stand.env_file.write_text(text, "utf-8")

    run = stand.set("KEY", b"value")

    assert run.returncode == 0, run.report
    assert stand.env_file.read_text("utf-8") == text + "\nKEY=value\n"


def test_set_creates_a_missing_file_readable_by_its_owner_only(stand: Stand) -> None:
    run = stand.set("KEY", b"value")

    assert run.returncode == 0, run.report
    assert stand.env_file.read_text("utf-8") == "KEY=value\n"
    assert stat.S_IMODE(stand.env_file.stat().st_mode) == 0o600


@pytest.mark.parametrize("value", [b"s3cr3t-planted\n", b"s3cr3t\r\nplanted", b"s3cr3t\x00planted"])
def test_set_refuses_a_value_that_would_break_the_line_and_never_echoes_it(
    stand: Stand, value: bytes
) -> None:
    stand.env_file.write_text("KEY=old\n", "utf-8")
    before = stand.env_file.read_bytes()

    run = stand.set("KEY", value)

    # Exit 2 alone is not evidence: python itself exits 2 when it cannot open the script.
    assert run.returncode == 2, run.report
    assert "refusing to set KEY" in run.stderr, run.report
    assert stand.env_file.read_bytes() == before
    assert "s3cr3t" not in run.output
    assert "planted" not in run.output


def test_set_refuses_a_key_that_is_not_a_variable_name_without_echoing_it(stand: Stand) -> None:
    """A caller that swapped its arguments would otherwise print the value as the key."""
    run = stand.set("NOT A KEY s3cr3t", b"value")

    assert run.returncode == 2, run.report
    assert "refusing to set a key that is not a variable name" in run.stderr, run.report
    assert "s3cr3t" not in run.output
    assert not stand.env_file.exists()


# ------------------------------------------------------------- host <-> file boundary
#
# An installation grants the service user group-read on .env (chgrp + 0640) and the host
# units (claude-bridge, agent-job-worker) `source` it through that group. A write
# through temp file + rename makes a NEW inode owned by whoever ran the tool, so
# without care the group is gone and the next host-unit start dies on
# "source .env: Permission denied" — and deploy-stack.sh re-grants nothing afterwards.


def _a_supplementary_group() -> int | None:
    primary = os.getegid()
    return next((gid for gid in os.getgroups() if gid != primary), None)


def _stage_one_missing_unguarded_secret(stand: Stand) -> Path:
    """An env where apply has exactly one thing to do: generate the JWT secret."""
    stand.env_file.write_text(_complete_env(missing={"AI_COUNCIL_JWT_SECRET"}), "utf-8")
    return stand.compose("stack.yml", _compose_referencing(_entries("secret")))


def _write(stand: Stand, command: str, compose: Path) -> Run:
    if command == "apply":
        return stand.apply(compose)
    return stand.set("AI_COUNCIL_JWT_SECRET", b"set-by-the-installer-0123456789")


@pytest.mark.parametrize("command", ["apply", "set"])
def test_the_group_and_mode_the_host_units_read_through_survive_a_write(
    stand: Stand, command: str
) -> None:
    gid = _a_supplementary_group()
    if gid is None:
        pytest.skip(
            "DECLARED SKIP: the test user belongs to no supplementary group, so a group "
            "change cannot be staged; ownership is still pinned in-process by "
            "test_the_replacement_file_is_handed_the_original_owner_and_group"
        )
    compose = _stage_one_missing_unguarded_secret(stand)
    os.chown(stand.env_file, -1, gid)
    stand.env_file.chmod(0o640)
    before = stand.env_file.read_bytes()

    run = _write(stand, command, compose)

    assert run.returncode == 0, run.report
    assert stand.env_file.read_bytes() != before, "control: the write did happen"
    written = stand.env_file.stat()
    assert written.st_gid == gid, "the group the host units read .env through was lost"
    assert stat.S_IMODE(written.st_mode) == 0o640


@pytest.mark.parametrize("command", ["apply", "set"])
def test_a_symlinked_env_stays_a_symlink_and_its_target_is_written(
    stand: Stand, command: str
) -> None:
    target = stand.root / "secrets" / "stack.env"
    target.parent.mkdir()
    stand.env_file.symlink_to(target)
    compose = _stage_one_missing_unguarded_secret(stand)
    target.chmod(0o640)
    before = target.read_bytes()

    run = _write(stand, command, compose)

    assert run.returncode == 0, run.report
    assert stand.env_file.is_symlink(), "the symlink was replaced by a regular file"
    assert Path(os.readlink(stand.env_file)) == target
    assert target.read_bytes() != before
    assert stat.S_IMODE(target.stat().st_mode) == 0o640
    assert sorted(p.name for p in target.parent.iterdir()) == ["stack.env"]


def test_the_replacement_file_is_handed_the_original_owner_and_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool = _import_tool()
    env = tmp_path / ".env"
    env.write_bytes(b"KEY=old\n")
    original = env.stat()
    handed: list[tuple[int, int]] = []
    real_fchown = os.fchown

    def recording_fchown(fd: int, uid: int, gid: int) -> None:
        handed.append((uid, gid))
        real_fchown(fd, uid, gid)

    monkeypatch.setattr(tool.os, "fchown", recording_fchown)
    tool.write_env_file(env, b"KEY=new\n")

    assert handed == [(original.st_uid, original.st_gid)]
    assert env.read_bytes() == b"KEY=new\n"


def test_when_ownership_cannot_be_carried_over_the_same_inode_is_rewritten(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Not root and the file is somebody else's: keep the inode, never change its owner."""
    tool = _import_tool()
    old = b"A=1\nKEY=a-much-longer-old-value-than-the-new-one\nB=2\n"
    new = b"A=1\nKEY=short\nB=2\n"
    atomic = tmp_path / "atomic" / ".env"
    in_place = tmp_path / "in-place" / ".env"
    for path in (atomic, in_place):
        path.parent.mkdir()
        path.write_bytes(old)
        path.chmod(0o640)

    atomic_inode = atomic.stat().st_ino
    tool.write_env_file(atomic, new)
    assert atomic.stat().st_ino != atomic_inode, "control: an ordinary write replaces the inode"

    in_place_inode = in_place.stat().st_ino

    def refuse(fd: int, uid: int, gid: int) -> None:
        raise PermissionError(errno.EPERM, "Operation not permitted")

    monkeypatch.setattr(tool.os, "fchown", refuse)
    tool.write_env_file(in_place, new)

    assert in_place.stat().st_ino == in_place_inode
    assert in_place.read_bytes() == atomic.read_bytes() == new
    assert stat.S_IMODE(in_place.stat().st_mode) == 0o640
    assert sorted(p.name for p in in_place.parent.iterdir()) == [".env"], "a temp file was left"


def test_extended_attributes_such_as_an_acl_survive_a_write(tmp_path: Path) -> None:
    """An ACL granting the service user read access is an xattr — a new inode drops it."""
    tool = _import_tool()
    env = tmp_path / ".env"
    env.write_bytes(b"KEY=old\n")
    if not hasattr(os, "setxattr"):
        pytest.skip("DECLARED SKIP: this platform has no extended attributes")
    try:
        os.setxattr(env, "user.ai_council_probe", b"kept")
    except OSError as exc:
        pytest.skip(f"DECLARED SKIP: {tmp_path} does not store user xattrs ({exc.strerror})")

    tool.write_env_file(env, b"KEY=new\n")

    assert env.read_bytes() == b"KEY=new\n"
    assert os.getxattr(env, "user.ai_council_probe") == b"kept"


# ------------------------------------------------------------------------ generators


def test_every_generator_is_safe_to_write_unquoted_and_meets_its_format() -> None:
    """Sampled, because a policy met by chance fails about every other install
    (knowledge/note/b07ff4af...: token_urlsafe had no special character ~50% of the time)."""
    tool = _import_tool()
    assert set(tool.GENERATORS) == set(_FORMAT_CHECKS), "a generator has no format check"
    unsafe = set(" \t\r\n#$`\\'")
    for name, generate in tool.GENERATORS.items():
        seen = set()
        for _ in range(300):
            value = generate()
            assert not set(value) & unsafe, f"{name} produced a character .env/source would mangle"
            _FORMAT_CHECKS[name](value)
            seen.add(value)
        assert len(seen) == 300, f"{name} repeated a value"
