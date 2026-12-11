"""Every file in Prometheus's rules directory must load as a rule file.

## What this does NOT do, and which way it errs

**It is a NECESSARY condition, not a sufficient one.** It asserts that a file parses as
YAML and carries a top-level `groups:` list. It does not run `promtool check rules`, so a
file that satisfies the structure and is still refused by Prometheus passes here. What
covers sufficiency is the neighbouring gate: `bash scripts/run-tests.sh alerts` runs
promtool over the case files, and each case names its subject in `rule_files:`, so every
rule file that HAS a case is really parsed by promtool. A rule file nobody wrote a case
for is checked only by this weaker predicate — say so rather than assume the pair covers
everything.

It reads the CONFIG, never a running Prometheus, so the dominant direction of error is
**silence**: a container started before a config change is outside what this measures.

It errs toward **alarm** in one way, stated so the next author does not "fix" it: the
sweep judges EVERY file in the directory, not only `*.yml`. A README parked there fails.
That is intended — the invariant is "this directory contains rule files and nothing
else", and an exception to it should have to argue with a test rather than appear. The
first name to trip it will most likely be `.gitkeep`, added by reflex by whoever empties
the directory temporarily: that is the gate working, not the gate breaking.

**It reads the BASE compose only, and that is a decision.** Measured 2026-09-10: the rules
mount lives in `docker-compose.yml`, and `docker-compose.override.yml` touches only the
`scrape-configs` target — which it REPLACES rather than adds, pointing it at a `-dev`
source. So the base file is the right subject for a gate guarding what ships. The blind
spot that follows is worth naming: if an override ever re-pointed `/etc/prometheus/rules`
the same way, this gate would judge the host directory the distribution uses while the dev
stack read another one, and it would stay green doing it.

## Why it exists

A promtool case file is not a rule file — it has `tests:` and `rule_files:` at the top
level and no `groups:` — so Prometheus refuses it and **the whole rules directory fails
with it**. Every alert then silently stops existing, which is the failure the alerts in
that directory were written to prevent.

On 2026-09-10 this repository was one character away from that. Two case files were
created under `infrastructure/configs/prometheus-rules/tests/`, inside the directory the
compose mounts as `/etc/prometheus/rules`. They survived only because `rule_files` reads
`/etc/prometheus/rules/*.yml` — a SINGLE-level glob.

## Three things this file got wrong before, each found by review rather than by a run

All three are one class: **a predicate hung on a naming convention, or a population
gathered by pattern-matching text instead of by parsing it.**

1. **The predicate was the file NAME** (`*_test.yml`). Prometheus fails on content, not on
   a name, so a case file called `liveness.yml` passed. Measured: the two populations
   split totally by top-level key — rules `['groups']`, cases
   `['evaluation_interval', 'rule_files', 'tests']`.
2. **The sweep was still by name, one level down** (`rglob("*.yml")`). Measured: a file
   named `liveness.yaml` in the same directory was invisible to it. The sweep now takes
   every file and lets the parser decide what a rule is.
3. **`rule_files` was read with a regex, and a COMMENT between entries hid one.** Measured,
   with a control:

       - rules/*.yml, # comment, - extra/*.yml   regex -> 1 entry   yaml -> 2 entries
       - rules/*.yml, blank line,  - extra/*.yml  regex -> 2 entries

   The blank line is harmless; the comment is what truncates the group. That silently
   disabled the assertion below about a prefix outside the mount — the loop never reached
   the hidden entry. And the form is not hypothetical: `prometheus.yml` carries a comment
   right under `rule_files` explaining the directory layout, so a comment between entries
   is what the next author writes. Both config and compose are now parsed with
   `yaml.safe_load` rather than matched.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[3]
_INFRA = _ROOT / "infrastructure"
_COMPOSE = _INFRA / "docker-compose.yml"
_PROM_CONFIG = _INFRA / "configs" / "prometheus.yml"
_RULES_MOUNTPOINT = "/etc/prometheus/rules"


def _mounted_at(destination: str) -> Path:
    """The host directory the compose bind-mounts at `destination`.

    Derived rather than written down: a rename that did not reach this file would turn the
    gate vacuous, which reads exactly like passing. Both volume syntaxes are handled — the
    short `./src:/dst:ro` string and the long mapping — because the compose file is parsed,
    not pattern-matched.
    """
    compose = yaml.safe_load(_COMPOSE.read_text())
    for service in (compose.get("services") or {}).values():
        for volume in service.get("volumes") or []:
            source = target = ""
            if isinstance(volume, str):
                parts = volume.split(":")
                if len(parts) >= 2:
                    source, target = parts[0], parts[1]
            elif isinstance(volume, dict):
                source, target = str(volume.get("source", "")), str(volume.get("target", ""))
            if target == destination and source.startswith("./"):
                return _INFRA / source[2:]
    msg = (
        f"no bind mount onto {destination} found in {_COMPOSE} — the gate cannot say "
        "which host directory Prometheus reads, so it asserts nothing"
    )
    raise AssertionError(msg)


def _rule_file_globs() -> list[str]:
    """Every glob Prometheus is told to load rules from, read by parsing the config."""
    config: Any = yaml.safe_load(_PROM_CONFIG.read_text())
    globs = config.get("rule_files") or []
    assert globs, f"no rule_files in {_PROM_CONFIG}"
    return [str(g) for g in globs]


def _why_prometheus_would_refuse(path: Path) -> str:
    """Empty when the file loads as a rule file; otherwise the reason, for a human."""
    try:
        loaded = yaml.safe_load(path.read_text())
    except (yaml.YAMLError, UnicodeDecodeError) as exc:
        return f"not valid YAML ({type(exc).__name__})"
    if not isinstance(loaded, dict):
        return f"top level is {type(loaded).__name__}, not a mapping"
    if "groups" not in loaded:
        return f"no top-level 'groups:' — its top-level keys are {sorted(loaded)}"
    if not isinstance(loaded["groups"], list):
        # `groups:` with nothing under it parses to None: the key is present and the file
        # is still not a rule file. Requiring a list is what makes the presence check mean
        # something.
        return f"'groups:' is {type(loaded['groups']).__name__}, not a list"
    return ""


def test_every_file_in_the_rules_directory_is_a_rule_file() -> None:
    """The latent hazard: a file one glob-widening away from taking every alert with it.

    Scoped to the whole mounted directory rather than to what the glob matches TODAY,
    because that is the difference between a defect and an outage: `rule_files` reads
    `rules/*.yml`, so a stray in `rules/tests/` is invisible until somebody writes `**`.
    """
    rules_dir = _mounted_at(_RULES_MOUNTPOINT)
    assert rules_dir.is_dir(), f"{rules_dir} is not a directory"
    found = sorted(p for p in rules_dir.rglob("*") if p.is_file())
    assert found, (
        f"no files under {rules_dir} — the mount was read wrongly, and an empty sweep "
        "cannot disagree with anything"
    )
    refused = {
        str(p.relative_to(_ROOT)): reason
        for p in found
        if (reason := _why_prometheus_would_refuse(p))
    }
    assert not refused, (
        "these files sit in the directory Prometheus loads rules from and are not rule "
        "files — one widened glob and every alert in the directory dies with them:\n  "
        + "\n  ".join(f"{k}: {v}" for k, v in sorted(refused.items()))
        + "\nPromtool cases belong beside it, in "
        "infrastructure/configs/prometheus-rules-tests/."
    )


def test_the_configured_globs_resolve_onto_the_mounted_directory() -> None:
    """The container-path-to-host-path mapping, and nothing more than that.

    Named for what it actually contributes. It cannot go red on its own for a stray file:
    it globs the same directory the sweep above already walks, so its matches are a subset
    of that sweep's — measured (`**/*.yml` over the rules directory returns the same three
    files as `*.yml`), and the reason an earlier version of this file needed two mutations
    to redden its second test. What it holds alone is that the mapping still works, which
    is what stops the sweep above from being vacuous.
    """
    rules_dir = _mounted_at(_RULES_MOUNTPOINT)
    matched: list[Path] = []
    for glob in _rule_file_globs():
        assert glob.startswith(f"{_RULES_MOUNTPOINT}/"), (
            f"rule_files names {glob!r}, which is outside {_RULES_MOUNTPOINT} — "
            "Prometheus reads rules from a directory this gate does not know how to map "
            "onto the host, so nothing is checking it. Add the mount and extend this gate "
            "rather than letting the path go unwatched. (The comment under rule_files in "
            "prometheus.yml already anticipates a second directory.)"
        )
        matched.extend(rules_dir.glob(glob[len(_RULES_MOUNTPOINT) + 1 :]))
    assert matched, (
        f"rule_files matched nothing under {rules_dir} — the mapping from the container "
        "path to the host path is wrong, and an empty expansion cannot disagree with "
        "anything"
    )
