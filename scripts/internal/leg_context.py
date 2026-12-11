"""Judge, from the model requests a leg recorded, whether Council's skill and its rules file reached
the model — the two levels the agent loads by itself, with no hook in between (HK-7.13).

Each agent puts them in its own words, so the judges read every string of every request at any depth
and look for what Council itself wrote: the skill's description (its ``SKILL.md``) and the rules block's
sentence naming the agent (``council-hooks/src/install/pieces/rules.rs::pointer``).

Several agents read other agents' places too — Grok Build and opencode list a skill from Claude Code's
``~/.claude/skills`` — so a skill seen is not proof that Council's own link in THIS agent's place works.
Where the agent prints the skill's path, ``skill`` takes the agent's own place and holds the skill to it.
Where it prints no path (Hermes, oh-my-pi, opencode), only the description can be judged.

Only the requests of the agent's turn are read — those that offer the model tools. An agent's own
housekeeping requests carry none, and some quote a skill without listing it: oh-my-pi 19.1.0 asks the
model to compress each skill's description into a routing hint, so the skill's text stands in a request
whose turn may not list the skill at all.

Measured on 2026-11-30 against the agents' release builds on a fake model
(``knowledge/note/6d3f4488ba2e4909b426b37293f026e2``).
"""
from __future__ import annotations

import json
import re

#: The opening of Council's skill description (``skills/ai-council/SKILL.md``); Hermes cuts the rest.
SKILL_TEXT = "AI Council MCP tools to explore"
#: A path the agent prints for the skill, up to Council's ``SKILL.md``.
SKILL_FILE = re.compile(r"[^\s\"'<>()]*/ai-council/SKILL\.md")


def strings(node: object) -> list[str]:
    """Every string a request's JSON holds, at any depth."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for value in node.values() for s in strings(value)]
    if isinstance(node, list):
        return [s for value in node for s in strings(value)]
    return []


def text(requests: list[dict]) -> str:
    """Every string of the requests of the agent's turn: those offering the model tools."""
    return "\n".join(s for body in requests if body.get("tools") for s in strings(body))


def rules_block(agent_name: str) -> str:
    """The sentence Council's rules block opens with, for the agent the block names."""
    return f"AI Council is connected to {agent_name} on this machine"


def rules(requests: list[dict], agent_name: str) -> str:
    """``ok`` when Council's rules block, naming ``agent_name``, is in a request; else why not."""
    if rules_block(agent_name) in text(requests):
        return "ok"
    return f"no model request carries Council's rules block naming {agent_name}"


def skill(requests: list[dict], own_place: re.Pattern[str] | None) -> str:
    """``ok`` when Council's skill is listed to the model — from ``own_place`` where the agent prints
    the skill's path; else why not."""
    seen = text(requests)
    if SKILL_TEXT not in seen:
        return "no model request lists Council's ai-council skill"
    if own_place is None:
        return "ok"
    paths = SKILL_FILE.findall(seen)
    if any(own_place.search(path) for path in paths):
        return "ok"
    return (f"the model sees an ai-council skill, but not from the agent's own place "
            f"({own_place.pattern}): {json.dumps(sorted(set(paths))[:2])}")
