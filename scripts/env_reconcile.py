#!/usr/bin/env python3
"""Reconcile a stack's .env with the variables its compose files need — the one writer of .env.

WHAT THIS TOOL DOES NOT DO — read this before trusting its silence:

* It never checks that a value which IS set is right. A password the store rejects or a
  key list that does not match the encrypted rows is "set", and set means trusted.
* It never rotates anything. A guarded secret missing from .env while its store already
  exists is kept on the compose default (KEPT-DEFAULT) or reported for a person
  (MISSING) — never generated, because a datastore takes its password only when it is
  created (knowledge/note/6c7191afc80d48ea932d54032e0f686b).
* It decides which variables apply by reading compose TEXT line by line, stdlib only:
  YAML comments, block scalars and one-line quoted scalars are modelled; a quoted scalar
  spanning several lines is not. The compose files are cross-checked against a real YAML
  parser by tests/unit/test_distribution/test_the_env_manifest_covers_the_open_compose_files.py.
* A nested reference (``${A:-${B}}``) makes B applicable, never required: B is read only
  while A is unset, so it belongs to A's default.
* The store check is a moment: a volume created between it and ``compose up`` is not seen.
* Values are read the way docker compose v2 reads .env, measured on v2.32.4 against a
  scratch project with ``config --format json``: the last assignment wins, `` #`` ends an
  unquoted value, ``export KEY=`` counts, and ``KEY= #x`` means ``#x``. A shell
  ``source`` disagrees on that last shape.
* Values are written raw, the way the stack's .env has always been written: a value with
  whitespace, ``#``, quotes or ``$`` reads differently in compose and in ``source``. Only a
  line break or NUL is refused.

WHAT IT DOES

``apply`` walks ``infrastructure/env-manifest.json`` in order. An entry applies only when
its name is referenced (``${NAME...}`` or ``$NAME``; not ``$${NAME}``, not in a YAML
comment) by the compose files given with ``-f``, so an overlay's variables count only
with that overlay; an ``obsolete`` entry is reported whenever .env assigns it.
A value is missing when .env has no active assignment, or it is empty, or it is one of
the entry's ``empty_values``. One line per finding, then the exit code:

    ADDED NAME (secret: why)              generated and written
    WOULD-ADD NAME (secret: why)          --dry-run: nothing is written
    KEPT-DEFAULT NAME (volume V exists; rotating would lock the stack out)
    MISSING NAME: remedy                  a person has to act; exit 2
    OBSOLETE NAME: why                    left untouched
    env: nothing to reconcile

For a secret with ``guard_volume`` the tool asks docker whether that compose volume
exists: the project name comes from ``docker compose ... config --format json`` run with
the SAME env file (``COMPOSE_PROJECT_NAME`` there beats ``name:``), then ``docker volume
ls`` by the compose labels and by the exact volume name. When docker cannot answer, a
guarded secret is never generated.

That ``config`` call INTERPOLATES, the reading ``compose up`` makes. Measured 2026-09-17
on compose v2.32.4: every ``--no-interpolate`` variant refuses this stack's base file
(``invalid spec: ${AI_COUNCIL_PROJECTS_DIR:-..}:/projects:ro: too many colons``), and the
interpolating form exits 15 on the TLS overlay while its certificate paths are unset —
exactly the state this tool runs to report. So for that one call every referenced
``required`` variable that is missing gets ``PLACEHOLDER``; if the placeholder then shows
up in the project name or the guard volume's name, the answer is refused rather than
trusted.

``set KEY`` writes the value it reads from stdin (taken byte for byte, no newline added)
— the writer the offline bundle's installer wraps.

``merge --into OUT PART...`` writes one manifest holding every part's entries in order,
under the first part's notes, for a stack assembled from several parts. Each part is
read as ``apply`` reads a manifest; a variable two parts declare is refused, and nothing
is written then.

Every write keeps what the host reads the file through: the new content goes to a temp
file in the same directory that is handed the original's owner, group, mode and extended
attributes (an ACL lives there) before it replaces the file; when any of that cannot be
carried over — not root and the file is somebody else's — the SAME inode is rewritten in
place instead, so the owner never changes. A symlinked .env stays a symlink. A new file
is created 0600. No secret value is printed anywhere, errors included.

Exit codes: 0 fine (with or without changes), 2 something needs a person, 1 the tool
itself failed (a message on stderr, never a traceback).

Standard library only, Python >= 3.10: it runs on deployment hosts before the stack
exists, which is also why it cannot use ai_council_shared (its subprocess reaping is
redone below for the one call that can hang).
"""

from __future__ import annotations

import argparse
import base64
import contextlib
import errno
import json
import os
import re
import secrets
import signal
import stat
import string
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import NoReturn

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_NEEDS_A_PERSON = 2

# `docker compose config` and `docker volume ls` answer in well under a second; the
# ceiling only turns a hung daemon into a MISSING line instead of a hung deploy.
DOCKER_TIMEOUT_S = 60
_STOP_GRACE_S = 5

#: The value a missing ``required`` variable carries into the one ``config`` call that
#: names the project: a colon-free absolute path, so a bind-mount spec still parses.
PLACEHOLDER = "/nonexistent/env-reconcile-placeholder"

_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_VARIABLE_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")


class ToolFailureError(Exception):
    """The tool itself cannot do its job; exit 1 with this message."""


class ManifestError(ToolFailureError):
    """env-manifest.json is unreadable or describes something the tool cannot do."""


# --------------------------------------------------------------------------- generators

# Kept as they are by a raw .env line and by a shell ``source``.
EVERY_CLASS_SPECIAL = "-_.@%^*+="


def _generate_token_urlsafe_32() -> str:
    return secrets.token_urlsafe(32)


def _generate_password() -> str:
    return secrets.token_urlsafe(24)


def _generate_fernet_key_list() -> str:
    """``["<key>"]``: the JSON list of Fernet keys state-service and forge-service parse."""
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii")
    return json.dumps([key], separators=(",", ":"))


def _generate_password_every_class() -> str:
    """20 characters with an upper-case letter, a lower-case letter, a digit and a special
    character by CONSTRUCTION, for a store whose password policy demands all four.

    ``token_urlsafe`` carries a special character only by luck, about every other time
    (knowledge/note/b07ff4afa19044abb1f4661627b083e9).
    """
    rng = secrets.SystemRandom()
    alphabet = string.ascii_letters + string.digits
    chars = [
        rng.choice(string.ascii_uppercase),
        rng.choice(string.ascii_lowercase),
        rng.choice(string.digits),
        rng.choice(EVERY_CLASS_SPECIAL),
    ]
    chars += [rng.choice(alphabet) for _ in range(16)]
    rng.shuffle(chars)
    return "".join(chars)


GENERATORS: dict[str, Callable[[], str]] = {
    "token_urlsafe_32": _generate_token_urlsafe_32,
    "password": _generate_password,
    "fernet_key_list": _generate_fernet_key_list,
    "password_every_class": _generate_password_every_class,
}


# ----------------------------------------------------------------------------- manifest

KINDS = ("secret", "required", "obsolete")
_ENTRY_FIELDS = frozenset(
    {"name", "kind", "why", "generator", "guard_volume", "replace_default", "empty_values", "remedy"}
)


@dataclass(frozen=True)
class Entry:
    name: str
    kind: str
    why: str
    generator: str | None = None
    guard_volume: str | None = None
    replace_default: bool = False
    empty_values: tuple[str, ...] = ()
    remedy: str | None = None

    def is_missing(self, value: str | None) -> bool:
        return value is None or value == "" or value in self.empty_values


def load_manifest(path: Path) -> list[Entry]:
    return _manifest_entries(path, _read_manifest_document(path))


def _read_manifest_document(path: Path) -> dict:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise ManifestError(f"cannot read manifest {path}: {exc.strerror or exc}") from None
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ManifestError(f"manifest {path} is not valid UTF-8 JSON: {exc}") from None
    return document


def _manifest_entries(path: Path, document: object) -> list[Entry]:
    if not isinstance(document, dict) or document.get("version") != 1:
        raise ManifestError(f'manifest {path} must be a JSON object with "version": 1')
    variables = document.get("variables")
    if not isinstance(variables, list):
        raise ManifestError(f'manifest {path} has no "variables" list')
    entries: list[Entry] = []
    for index, raw in enumerate(variables):
        entry = _manifest_entry(f"manifest {path}, variables[{index}]", raw)
        if any(existing.name == entry.name for existing in entries):
            raise ManifestError(f"manifest {path} declares {entry.name} twice")
        entries.append(entry)
    return entries


def merge_manifests(paths: list[Path]) -> dict:
    """One manifest document: every part's entries in order, under the first part's notes."""
    variables: list[dict] = []
    declared_in: dict[str, Path] = {}
    notes = None
    for path in paths:
        document = _read_manifest_document(path)
        for entry in _manifest_entries(path, document):
            if entry.name in declared_in:
                raise ManifestError(f"{entry.name} is declared by both {declared_in[entry.name]} and {path}")
            declared_in[entry.name] = path
        variables.extend(document["variables"])
        if notes is None:
            notes = document.get("notes")
    merged: dict = {"version": 1}
    if notes is not None:
        merged["notes"] = notes
    merged["variables"] = variables
    return merged


def _manifest_entry(where: str, raw: object) -> Entry:
    if not isinstance(raw, dict):
        raise ManifestError(f"{where} is not an object")
    unknown = sorted(set(raw) - _ENTRY_FIELDS)
    if unknown:
        raise ManifestError(f"{where} has unknown fields: {', '.join(unknown)}")
    name = raw.get("name")
    if not isinstance(name, str) or not _VARIABLE_NAME.match(name):
        raise ManifestError(f"{where} has no valid variable name")
    where = f"{where} ({name})"
    kind = raw.get("kind")
    if kind not in KINDS:
        raise ManifestError(f"{where}: kind must be one of {', '.join(KINDS)}")
    why = _optional_text(where, raw, "why")
    if why is None:
        raise ManifestError(f"{where}: why is required")
    generator = _optional_text(where, raw, "generator")
    guard_volume = _optional_text(where, raw, "guard_volume")
    remedy = _optional_text(where, raw, "remedy")
    replace_default = raw.get("replace_default", False)
    if not isinstance(replace_default, bool):
        raise ManifestError(f"{where}: replace_default must be true or false")
    empty_values = raw.get("empty_values", [])
    if not isinstance(empty_values, list) or not all(isinstance(v, str) for v in empty_values):
        raise ManifestError(f"{where}: empty_values must be a list of strings")

    if kind == "secret":
        if generator not in GENERATORS:
            known = ", ".join(sorted(GENERATORS))
            raise ManifestError(f"{where}: unknown generator {generator!r} (known: {known})")
        if replace_default and guard_volume is None:
            raise ManifestError(f"{where}: replace_default only means something with a guard_volume")
        if guard_volume is not None and remedy is None:
            raise ManifestError(f"{where}: a guarded secret needs a remedy for when its store exists")
    elif kind == "required":
        if generator is not None or guard_volume is not None or replace_default:
            raise ManifestError(f"{where}: a required variable is never generated")
        if remedy is None:
            raise ManifestError(f"{where}: a required variable needs a remedy")
    elif generator is not None or guard_volume is not None or replace_default or empty_values or remedy:
        raise ManifestError(f"{where}: an obsolete variable carries only why")

    return Entry(
        name=name,
        kind=kind,
        why=why,
        generator=generator,
        guard_volume=guard_volume,
        replace_default=replace_default,
        empty_values=tuple(empty_values),
        remedy=remedy,
    )


def _optional_text(where: str, raw: dict, key: str) -> str | None:
    value = raw.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ManifestError(f"{where}: {key} must be a non-empty string")
    return value


# ------------------------------------------------------------------- compose references


@dataclass(frozen=True)
class Reference:
    """One variable compose interpolates: ``${NAME}``, ``${NAME:-default}``, ``$NAME``."""

    name: str
    modifier: str  # "", "-", ":-", "+", ":+", "?" or ":?"
    nested: bool  # inside another reference's modifier word
    line: int

    @property
    def has_default(self) -> bool:
        return self.modifier in ("-", ":-")


_MODIFIERS = (":-", ":+", ":?", "-", "+", "?")
# `key: |`, `- >-`, `key: &anchor |2` — the value of this node is a block scalar.
_BLOCK_SCALAR_START = re.compile(r"(?:[:-][ \t]+|^[ \t]*)(?:[&!]\S*[ \t]+)*[|>][1-9+-]{0,2}$")


def compose_references(text: str) -> list[Reference]:
    """Every reference compose would interpolate in a compose file's text.

    A ``#`` line inside a block scalar is content, not a YAML comment — compose
    interpolates it — so block scalars are tracked by indentation.
    """
    found: list[Reference] = []
    block_indent: int | None = None
    for number, raw in enumerate(text.split("\n"), start=1):
        line = raw[:-1] if raw.endswith("\r") else raw
        if block_indent is not None:
            if not line.strip() or _indentation(line) > block_indent:
                found.extend(references_in_scalar(line, number))
                continue
            block_indent = None
        if line.lstrip().startswith("#"):
            continue
        content = _without_trailing_comment(line)
        found.extend(references_in_scalar(content, number))
        if _BLOCK_SCALAR_START.search(content.rstrip()):
            block_indent = _indentation(line)
    return found


def references_in_scalar(text: str, line: int = 0) -> list[Reference]:
    """References in one string exactly as compose sees it (no YAML comments inside)."""
    found: list[Reference] = []
    _scan(text, 0, line, found, nested=False, closing=False)
    return found


def _indentation(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _scan(text: str, index: int, line: int, found: list[Reference], *, nested: bool, closing: bool) -> int:
    """Collect references from ``text[index:]``; with ``closing``, stop at an unmatched ``}``."""
    length = len(text)
    while index < length:
        char = text[index]
        if closing and char == "}":
            return index
        if char != "$":
            index += 1
            continue
        following = text[index + 1 : index + 2]
        if following == "$":
            index += 2
        elif following == "{":
            index = _braced(text, index, line, found, nested=nested)
        else:
            match = _NAME.match(text, index + 1)
            if match:
                found.append(Reference(match.group(0), "", nested, line))
                index = match.end()
            else:
                index += 1
    return length


def _braced(text: str, start: int, line: int, found: list[Reference], *, nested: bool) -> int:
    """Parse the ``${...}`` at ``start``; a template compose would refuse yields nothing."""
    match = _NAME.match(text, start + 2)
    if not match:
        return start + 2
    index = match.end()
    modifier = next((m for m in _MODIFIERS if text.startswith(m, index)), "")
    if not modifier:
        if text.startswith("}", index):
            found.append(Reference(match.group(0), "", nested, line))
            return index + 1
        return start + 2
    inner: list[Reference] = []
    end = _scan(text, index + len(modifier), line, inner, nested=True, closing=True)
    if end >= len(text):
        return start + 2
    found.append(Reference(match.group(0), modifier, nested, line))
    found.extend(inner)
    return end + 1


def _without_trailing_comment(line: str) -> str:
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if quote == "'":
            if char == "'":
                if line.startswith("''", index):
                    index += 2
                    continue
                quote = ""
        elif quote == '"':
            if char == "\\":
                index += 2
                continue
            if char == '"':
                quote = ""
        elif char == "#" and (index == 0 or line[index - 1] in " \t"):
            return line[:index]
        elif char in "'\"" and _opens_quoted_scalar(line, index):
            quote = char
        index += 1
    return line


def _opens_quoted_scalar(line: str, index: int) -> bool:
    """A quote opens a quoted scalar only where a scalar starts; inside a plain one it is text."""
    before = line[:index]
    stripped = before.rstrip(" \t")
    if not stripped:
        return True
    last = stripped[-1]
    if last in "[{,":
        return True
    separated = len(stripped) < len(before)
    if last == ":":
        return separated
    return last == "-" and separated and not stripped[:-1].strip()


def _uses_by_name(compose_files: Iterable[Path]) -> dict[str, list[Reference]]:
    uses: dict[str, list[Reference]] = {}
    for path in compose_files:
        try:
            text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ToolFailureError(f"cannot read compose file {path}: {exc.strerror or exc}") from None
        except UnicodeDecodeError:
            raise ToolFailureError(f"compose file {path} is not UTF-8") from None
        for reference in compose_references(text):
            uses.setdefault(reference.name, []).append(reference)
    return uses


# ----------------------------------------------------------------------------- env file


def _body(line: str) -> str:
    if line.endswith("\r\n"):
        return line[:-2]
    return line[:-1] if line.endswith("\n") else line


def _terminator(line: str) -> str:
    return line[len(_body(line)) :]


def _active_assignment(line: str, key: str) -> re.Match[str] | None:
    return re.match(rf"[ \t]*(?:export[ \t]+)?{re.escape(key)}=", _body(line))


def _template_line(line: str, key: str) -> re.Match[str] | None:
    """``#KEY=`` or ``# KEY=`` at column 0 — not ``#   KEY=example`` inside prose."""
    return re.match(rf"#[ ]?(export[ \t]+)?{re.escape(key)}=", _body(line))


_ANY_ASSIGNMENT = re.compile(r"[ \t]*(?:export[ \t]+)?([A-Za-z_][A-Za-z0-9_]*)=")


def parse_value(raw: str) -> str:
    """The value compose v2 reads from the text after ``KEY=`` (see the module docstring)."""
    text = raw.rstrip("\r").lstrip(" \t")
    if text[:1] in ("'", '"'):
        quote = text[0]
        chars: list[str] = []
        index = 1
        while index < len(text):
            char = text[index]
            if quote == '"' and char == "\\" and index + 1 < len(text):
                chars.append(text[index + 1])
                index += 2
                continue
            if char == quote:
                return "".join(chars)
            chars.append(char)
            index += 1
    return re.split(r"[ \t]#", text, maxsplit=1)[0].rstrip(" \t")


@dataclass
class EnvFile:
    path: Path
    lines: list[str] = field(default_factory=list)
    exists: bool = False

    @classmethod
    def read(cls, path: Path) -> EnvFile:
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return cls(path)
        except OSError as exc:
            raise ToolFailureError(f"cannot read {path}: {exc.strerror or exc}") from None
        text = data.decode("utf-8", "surrogateescape")
        pieces = text.split("\n")
        lines = [piece + "\n" for piece in pieces[:-1]]
        if pieces[-1]:
            lines.append(pieces[-1])
        return cls(path, lines, True)

    def value(self, key: str) -> str | None:
        """The effective value: the LAST active assignment wins, as in compose."""
        found: str | None = None
        for line in self.lines:
            match = _active_assignment(line, key)
            if match:
                found = parse_value(_body(line)[match.end() :])
        return found

    def assignments(self) -> Iterable[tuple[str, str, str]]:
        """(key, parsed value, raw text after ``=``) for every active assignment."""
        for line in self.lines:
            match = _ANY_ASSIGNMENT.match(_body(line))
            if match:
                raw = _body(line)[match.end() :]
                yield match.group(1), parse_value(raw), raw.strip()

    def assign(self, key: str, value: str) -> None:
        """Replace the effective assignment in place, else fill a template line, else append."""
        for index in range(len(self.lines) - 1, -1, -1):
            match = _active_assignment(self.lines[index], key)
            if match:
                self.lines[index] = match.group(0) + value + _terminator(self.lines[index])
                return
        for index, line in enumerate(self.lines):
            match = _template_line(line, key)
            if match:
                self.lines[index] = f"{match.group(1) or ''}{key}={value}{_terminator(line)}"
                return
        if self.lines and not self.lines[-1].endswith("\n"):
            self.lines[-1] += "\n"
        self.lines.append(f"{key}={value}\n")

    def render(self) -> bytes:
        return "".join(self.lines).encode("utf-8", "surrogateescape")


# ---------------------------------------------------------------------------- the write

# errno values meaning "this new inode cannot carry what the old one had".
_CANNOT_CARRY = frozenset({errno.EPERM, errno.EACCES, errno.ENOTSUP, errno.EOPNOTSUPP})


def write_env_file(path: Path, data: bytes) -> None:
    """Give the env file at ``path`` the content ``data`` without changing how it is read.

    An installation grants the service user group-read (chgrp + 0640) and the host units
    (claude-bridge, agent-job-worker) ``source`` .env through that group; deploy-stack.sh
    re-grants nothing afterwards. A plain temp-file-and-rename would hand the file to
    whoever ran this tool and drop the group, so the replacement first receives the
    original's owner, group, mode and extended attributes — and when it cannot, the
    original inode is rewritten in place. The symlink, if any, is followed, not replaced.
    """
    target = os.path.realpath(path)
    try:
        original: os.stat_result | None = os.stat(target)
    except FileNotFoundError:
        original = None
    if not _replace_atomically(target, data, original):
        _rewrite_in_place(target, data)


def _replace_atomically(target: str, data: bytes, original: os.stat_result | None) -> bool:
    """Replace ``target`` by a complete new file; False when it could not match the original."""
    directory = os.path.dirname(target)
    try:
        descriptor, temporary = tempfile.mkstemp(prefix=".env-reconcile-", suffix=".tmp", dir=directory)
    except PermissionError:
        if original is None:
            raise
        return False
    try:
        try:
            _write_all(descriptor, data)
            if original is None:
                os.fchmod(descriptor, 0o600)
            else:
                try:
                    os.fchown(descriptor, original.st_uid, original.st_gid)
                    os.fchmod(descriptor, stat.S_IMODE(original.st_mode))
                    _copy_extended_attributes(target, descriptor)
                except OSError as exc:
                    if exc.errno in _CANNOT_CARRY:
                        return False
                    raise
            os.fsync(descriptor)
        finally:
            os.close(descriptor)
        os.replace(temporary, target)
        temporary = ""
    finally:
        if temporary:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(temporary)
    _fsync_directory(directory)
    return True


def _rewrite_in_place(target: str, data: bytes) -> None:
    descriptor = os.open(target, os.O_WRONLY)
    try:
        _write_all(descriptor, data)
        os.ftruncate(descriptor, len(data))
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_all(descriptor: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(descriptor, view) :]


def _copy_extended_attributes(source: str, descriptor: int) -> None:
    if not hasattr(os, "listxattr"):
        return
    try:
        names = os.listxattr(source)
    except OSError as exc:
        if exc.errno in (errno.ENOTSUP, errno.EOPNOTSUPP):
            return
        raise
    for name in names:
        os.setxattr(descriptor, name, os.getxattr(source, name))


def _fsync_directory(directory: str) -> None:
    with contextlib.suppress(OSError):
        descriptor = os.open(directory, os.O_RDONLY)
        try:
            os.fsync(descriptor)
        finally:
            os.close(descriptor)


# -------------------------------------------------------------------------------- docker


class DockerUnansweredError(Exception):
    """docker could not answer; the message says why."""


def _docker(arguments: list[str], *, extra_env: dict[str, str] | None = None) -> str:
    try:
        process = subprocess.Popen(
            ["docker", *arguments],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            env={**os.environ, **extra_env} if extra_env else None,
        )
    except FileNotFoundError:
        raise DockerUnansweredError("docker is not installed or not on PATH") from None
    except OSError as exc:
        raise DockerUnansweredError(f"docker could not be started: {exc.strerror or exc}") from None
    try:
        stdout, stderr = process.communicate(timeout=DOCKER_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        _stop(process)
        raise DockerUnansweredError(f"docker did not answer within {DOCKER_TIMEOUT_S} s") from None
    if process.returncode != 0:
        said = (stderr or stdout).decode("utf-8", "replace").strip().splitlines()
        reason = said[-1].strip() if said else "no output"
        raise DockerUnansweredError(f"docker {arguments[0]} exited {process.returncode}: {reason}")
    return stdout.decode("utf-8", "replace")


def _stop(process: subprocess.Popen[bytes]) -> None:
    """Stop the whole group docker leads: ``docker compose`` runs its plugin as a child,
    and killing only the CLI would leave that child behind."""
    for sig in (signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(ProcessLookupError):
            os.killpg(process.pid, sig)
        with contextlib.suppress(subprocess.TimeoutExpired):
            process.communicate(timeout=_STOP_GRACE_S)
            return


class StoreProbe:
    """Answers "does this compose volume already exist?" for one deployment."""

    def __init__(
        self,
        project_directory: Path,
        compose_files: list[Path],
        env_file: Path,
        *,
        placeholders: dict[str, str] | None = None,
    ) -> None:
        self._project_directory = project_directory
        self._compose_files = compose_files
        self._env_file = env_file
        self._placeholders = dict(placeholders or {})
        self._config: dict | None = None
        self._answers: dict[str, bool | DockerUnansweredError] = {}

    def exists(self, volume: str) -> bool:
        if volume not in self._answers:
            try:
                self._answers[volume] = self._ask(volume)
            except DockerUnansweredError as exc:
                self._answers[volume] = exc
        answer = self._answers[volume]
        if isinstance(answer, DockerUnansweredError):
            raise answer
        return answer

    def _ask(self, volume: str) -> bool:
        config = self._merged_config()
        project = config["name"]
        declared = (config.get("volumes") or {}).get(volume)
        name = f"{project}_{volume}"
        if isinstance(declared, dict) and isinstance(declared.get("name"), str) and declared["name"]:
            name = declared["name"]
        if self._placeholders and PLACEHOLDER in f"{project} {name}":
            unset = ", ".join(sorted(self._placeholders))
            raise DockerUnansweredError(f"the name of volume {volume} depends on {unset}, which is not set")
        labelled = _docker(
            [
                "volume", "ls", "-q",
                "--filter", f"label=com.docker.compose.project={project}",
                "--filter", f"label=com.docker.compose.volume={volume}",
            ]
        )
        if any(line.strip() for line in labelled.splitlines()):
            return True
        # `--filter name=` matches a substring: compare the exact name here.
        named = _docker(["volume", "ls", "-q", "--filter", f"name={name}"])
        return name in {line.strip() for line in named.splitlines()}

    def _merged_config(self) -> dict:
        if self._config is None:
            arguments = [
                "compose",
                "--project-directory", str(self._project_directory),
                "--env-file", str(self._env_file),
            ]
            for compose_file in self._compose_files:
                arguments += ["-f", str(compose_file)]
            arguments += ["config", "--format", "json"]
            output = _docker(arguments, extra_env=self._placeholders)
            try:
                config = json.loads(output)
            except json.JSONDecodeError:
                raise DockerUnansweredError("docker compose config did not print JSON") from None
            if not isinstance(config, dict) or not isinstance(config.get("name"), str) or not config["name"]:
                raise DockerUnansweredError("docker compose config named no project")
            self._config = config
        return self._config


# ----------------------------------------------------------------------------- redaction

_REDACT_MIN_LENGTH = 6
_SECRET_LOOKING = re.compile(r"PASSWORD|SECRET|TOKEN|_KEY", re.IGNORECASE)


class Redactor:
    """Removes every value this run has seen from any text it prints.

    docker compose reads the env file itself, and its dotenv parser quotes the offending
    text when a line is malformed — so a relayed error can carry a value.
    """

    def __init__(self) -> None:
        self._values: set[str] = set()

    def remember(self, value: str | None) -> None:
        if value and len(value) >= _REDACT_MIN_LENGTH:
            self._values.add(value)

    def remember_env(self, env: EnvFile, names: Iterable[str] = ()) -> None:
        wanted = set(names)
        for key, value, raw in env.assignments():
            if key in wanted or _SECRET_LOOKING.search(key):
                self.remember(value)
                self.remember(raw)

    def __call__(self, text: str) -> str:
        for value in sorted(self._values, key=len, reverse=True):
            text = text.replace(value, "<redacted>")
        return text


# ------------------------------------------------------------------------------ commands


@dataclass(frozen=True)
class _Finding:
    line: str
    needs_a_person: bool = False
    generated: str | None = None


def _judge_secret(entry: Entry, uses: list[Reference], probe: StoreProbe, *, dry_run: bool) -> _Finding:
    if entry.guard_volume is not None:
        try:
            store_exists = probe.exists(entry.guard_volume)
        except DockerUnansweredError as exc:
            return _Finding(
                f"MISSING {entry.name}: could not tell whether volume {entry.guard_volume} exists ({exc})",
                needs_a_person=True,
            )
        if store_exists:
            if entry.replace_default and all(use.has_default for use in uses):
                return _Finding(
                    f"KEPT-DEFAULT {entry.name} (volume {entry.guard_volume} exists; "
                    "rotating would lock the stack out)"
                )
            return _Finding(f"MISSING {entry.name}: {entry.remedy}", needs_a_person=True)
    assert entry.generator is not None  # load_manifest guarantees it for a secret
    verb = "WOULD-ADD" if dry_run else "ADDED"
    return _Finding(f"{verb} {entry.name} (secret: {entry.why})", generated=GENERATORS[entry.generator]())


def command_apply(arguments: argparse.Namespace, redactor: Redactor) -> int:
    entries = load_manifest(arguments.manifest)
    env_path: Path = arguments.env_file
    env = EnvFile.read(env_path)
    if not env.exists:
        print(
            f"env: {env_path} does not exist; create it from the .env.example that ships "
            "with the compose files, then deploy again"
        )
        return EXIT_NEEDS_A_PERSON
    redactor.remember_env(env, (entry.name for entry in entries))
    uses = _uses_by_name(arguments.compose_files)
    placeholders = {
        entry.name: PLACEHOLDER
        for entry in entries
        if entry.kind == "required"
        and entry.name in uses
        and entry.is_missing(env.value(entry.name))
        and not os.environ.get(entry.name)
    }
    probe = StoreProbe(
        arguments.project_directory, arguments.compose_files, env_path, placeholders=placeholders
    )

    findings: list[_Finding] = []
    for entry in entries:
        value = env.value(entry.name)
        if entry.kind == "obsolete":
            if value is not None:
                findings.append(_Finding(f"OBSOLETE {entry.name}: {entry.why}"))
            continue
        if entry.name not in uses or not entry.is_missing(value):
            continue
        if entry.kind == "required":
            findings.append(_Finding(f"MISSING {entry.name}: {entry.remedy}", needs_a_person=True))
            continue
        finding = _judge_secret(entry, uses[entry.name], probe, dry_run=arguments.dry_run)
        redactor.remember(finding.generated)
        findings.append(finding)
        if finding.generated is not None:
            env.assign(entry.name, finding.generated)

    if not arguments.dry_run and any(f.generated is not None for f in findings):
        write_env_file(env_path, env.render())

    for finding in findings:
        print(redactor(finding.line))
    if not findings:
        print("env: nothing to reconcile")
    return EXIT_NEEDS_A_PERSON if any(f.needs_a_person for f in findings) else EXIT_OK


def command_set(arguments: argparse.Namespace, redactor: Redactor) -> int:
    key: str = arguments.key
    if not _VARIABLE_NAME.match(key):
        print(
            "env_reconcile: refusing to set a key that is not a variable name "
            "(letters, digits and underscores, not starting with a digit)",
            file=sys.stderr,
        )
        return EXIT_NEEDS_A_PERSON
    data = sys.stdin.buffer.read()
    try:
        value = data.decode("utf-8")
    except UnicodeDecodeError:
        print(f"env_reconcile: refusing to set {key}: the value is not valid UTF-8", file=sys.stderr)
        return EXIT_NEEDS_A_PERSON
    redactor.remember(value)
    if any(char in value for char in "\n\r\x00"):
        print(
            f"env_reconcile: refusing to set {key}: the value contains a line break or NUL; "
            "pass it on stdin without a trailing newline, e.g. printf '%s' \"$value\"",
            file=sys.stderr,
        )
        return EXIT_NEEDS_A_PERSON
    env = EnvFile.read(arguments.env_file)
    redactor.remember_env(env)
    env.assign(key, value)
    write_env_file(arguments.env_file, env.render())
    return EXIT_OK


def command_merge(arguments: argparse.Namespace) -> int:
    merged = merge_manifests(arguments.parts)
    write_env_file(arguments.into, (json.dumps(merged, indent=2, ensure_ascii=False) + "\n").encode("utf-8"))
    return EXIT_OK


class _ArgumentParser(argparse.ArgumentParser):
    """A usage error is the calling script's bug: exit 1, not the "needs a person" 2."""

    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        self.exit(EXIT_FAILED, f"{self.prog}: {message}\n")


def _parser() -> argparse.ArgumentParser:
    parser = _ArgumentParser(
        prog="env_reconcile.py",
        description="Reconcile a stack's .env with env-manifest.json (see the module docstring).",
    )
    commands = parser.add_subparsers(dest="command", required=True, parser_class=_ArgumentParser)

    apply = commands.add_parser("apply", help="add the secrets a deployment is missing")
    apply.add_argument("--dry-run", action="store_true", help="report, write nothing")
    apply.add_argument("--env-file", type=Path, required=True)
    apply.add_argument("--manifest", type=Path, required=True)
    apply.add_argument("--project-directory", type=Path, required=True)
    apply.add_argument(
        "-f", "--file", dest="compose_files", type=Path, action="append", required=True,
        help="a compose file of the deployed set, as the deploy passes it to docker compose",
    )

    merge = commands.add_parser("merge", help="write one manifest from several parts")
    merge.add_argument("--into", type=Path, required=True)
    merge.add_argument("parts", type=Path, nargs="+")

    set_ = commands.add_parser("set", help="write KEY with the value read from stdin")
    set_.add_argument("key")
    set_.add_argument("--env-file", type=Path, required=True)
    return parser


def main(argv: list[str] | None = None) -> int:
    arguments = _parser().parse_args(argv)
    redactor = Redactor()
    try:
        if arguments.command == "apply":
            return command_apply(arguments, redactor)
        if arguments.command == "merge":
            return command_merge(arguments)
        return command_set(arguments, redactor)
    except ToolFailureError as exc:
        message = str(exc)
    except OSError as exc:
        message = f"{exc.strerror or type(exc).__name__}: {exc.filename}" if exc.filename else str(exc)
    except Exception as exc:  # noqa: BLE001 — the contract is a message, never a traceback that may carry a value
        message = f"unexpected {type(exc).__name__}: {exc}"
    print(f"env_reconcile: {redactor(message)}", file=sys.stderr)
    return EXIT_FAILED


if __name__ == "__main__":
    sys.exit(main())
