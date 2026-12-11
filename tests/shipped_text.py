"""What a text shipped to EVERY project may not say: the stack, the paths and the records of one project.

What it does NOT see, first:

- It reads words, not meaning. A rule about one project's domain written in generic words passes.
- A path counts only when it exists in THIS repository's tree; a path of another project is not seen.
- The toolchain list is literal (`TOOLCHAIN`): it names other people's tools, which nothing in the
  tree can derive. The services and the third-party stores are derived from the compose file.
- The language check sees the SCRIPT, not the language: German or French written in Latin letters
  passes. What it catches is the case that happens here — a rule copied with its Cyrillic text.

The criterion (`knowledge/decision/9b4e827d8c5145d5b450d5891075d004`): a text seeded into every
project may only hold what is true regardless of what code the project contains. Council's own
surface — `store_knowledge`, `brief_me_on`, the analyzer's findings — is universal; this
repository's services, commands, files and decisions are not. Read by the gates over the reflection
templates and over the default conventions.
"""
from __future__ import annotations

import re
import unicodedata
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
_COMPOSE = REPO / "infrastructure" / "docker-compose.yml"

#: Toolchain commands and transports that name ONE project's stack. Literal, with its reason:
#: these cannot be derived from anything in the tree, because they are the names of other
#: people's tools. `uv`, `ruff`, `pyright` and `pytest` are the measured case; the rest are the
#: obvious neighbours, so a later edit cannot swap one invented command for another.
TOOLCHAIN = (
    "uv run", "pytest", "ruff", "pyright", "mypy",
    "npm ", "pnpm", "npx", "yarn",
    "mvn", "gradle", "cargo", "go test", "dotnet", "bundle exec", "composer",
    "gRPC", "NATS", "proto",
)

_MIN_DERIVED_TOKEN = 4

#: This project's own records: an ADR number and a knowledge entry's address.
_PROJECT_RECORD = re.compile(r"\bADR-\d+\b|\bknowledge/[a-z]+/[0-9a-f]{32}\b")
_PATH_LIKE = re.compile(r"[A-Za-z0-9_.-]+(?:/[A-Za-z0-9_.-]+)+")


def _own_services() -> set[str]:
    """This repository's own services, read off the compose file rather than remembered."""
    text = _COMPOSE.read_text(encoding="utf-8")
    return {
        match.group(1)
        for match in re.finditer(r"dockerfile: services/([a-z0-9-]+)/Dockerfile", text)
    }


def _third_party_images() -> set[str]:
    """The stores and servers this installation runs on — also from the compose file."""
    text = _COMPOSE.read_text(encoding="utf-8")
    names = set()
    for match in re.finditer(r"^\s+image: ([A-Za-z0-9./_-]+)", text, re.MULTILINE):
        names.add(match.group(1).split("/")[-1])
    return names


def stack_tokens() -> list[str]:
    """Every word that names this installation's services, stores or one project's toolchain."""
    derived = {
        name for name in _own_services() | _third_party_images()
        if len(name) >= _MIN_DERIVED_TOKEN
    }
    assert len(derived) > 10, f"the compose file stopped answering: {derived}"
    return sorted(derived) + list(TOOLCHAIN)


def stack_tokens_in(text: str) -> list[str]:
    return [
        token for token in stack_tokens()
        if re.search(rf"(?<![A-Za-z0-9]){re.escape(token)}(?![A-Za-z0-9])", text, re.IGNORECASE)
    ]


def repository_paths_in(text: str, repo: Path = REPO) -> list[str]:
    """Paths the text names that exist in this repository — a file another project does not have."""
    return sorted({p for p in _PATH_LIKE.findall(text) if (repo / p.rstrip(".")).exists()})


def project_records_in(text: str) -> list[str]:
    """This project's ADRs and knowledge entries, which another project's agent cannot open."""
    return sorted(set(_PROJECT_RECORD.findall(text)))


def non_latin_letters_in(text: str) -> list[str]:
    """Letters of any script but Latin: text in the language of one project's people.

    Punctuation and symbols — an em dash, an arrow, `≤` — are not letters and pass.
    """
    return sorted({
        ch for ch in text
        if ch.isalpha() and not unicodedata.name(ch, "").startswith("LATIN ")
    })
