"""What a reader of a knowledge entry is told about HK-D25's two states — said where the entry is read (rule 8).

``line_unmeasured``: the writer's branch was not measured, so Council placed the entry as knowledge of the project; it
may hold only on the branch its writer worked on. graph-service puts it beside every entry it hands over
(`claim_delivery.beside_entries`), and the Read hook, `brief_me_on`, `get_knowledge` and `list_knowledge` say it in
these words. ``held_reason``: the entry is saved but not knowledge yet — never delivered, so only a read by address or
a listing that asked shows it.

What this module does NOT do: decide either state (mcp-server's writer rule and graph-service do), or offer a person
any action — HK-D25 leaves knowledge management to the system and the agent.
"""

from __future__ import annotations

from typing import Any

from mcp_server.xml_text import xml_attr, xml_text


def unmeasured_sentence(reason: str) -> str:
    """What an entry whose writer's branch was not measured is, said beside it (HK-D25 rule 8): where Council put it
    and why that may be wider than it holds. The Read hook prints it too (`hook_delivery.file_context`)."""
    return (
        f"Its writer's branch was not measured ({reason.strip()}), so Council placed it as knowledge of the project "
        "rather than on a branch: it may hold only on the branch its writer worked on."
    )


def fmt_line_unmeasured(entry: dict[str, Any], indent: str = "  ") -> list[str]:
    """A ``<line_unmeasured>`` element above the body of an entry whose writer's branch was not measured (HK-D25 rule
    8); nothing for any other entry."""
    reason = str(entry.get("line_unmeasured") or "").strip()
    if not reason:
        return []
    said = xml_text(unmeasured_sentence(reason))
    return [f'{indent}<line_unmeasured reason="{xml_attr(reason)}">{said}</line_unmeasured>']


def fmt_held(entry: dict[str, Any], fqn: str, indent: str = "  ") -> list[str]:
    """A ``<held>`` element above the body of an entry read by its address while held (HK-D25): why, what that means,
    and — for a hold between lines — the one call that chooses among the lines it offers. Nothing for any other entry:
    a held entry is never delivered, so only a read by address or a listing that asked shows one."""
    reason = str(entry.get("held_reason") or "").strip()
    if not reason:
        return []
    lines = [str(line) for line in entry.get("held_lines") or [] if line]
    offered = ", ".join(lines)
    authors = ", ".join(str(line) for line in entry.get("held_author_lines") or [] if line)
    said = (
        "Held — saved and kept, never deleted, but not knowledge yet: hooks do not deliver it and listings leave it "
        "out unless asked, until its branch is established."
    )
    if lines:
        said += (
            " If it describes one of the offered branches, choose it: "
            f'update_knowledge(fqn="{fqn}", choose_line="<one of: {offered}>") puts it on that branch and releases it. '
            "No other branch can be named; not choosing leaves it held."
        )
    if authors:
        said += (
            " The knowledge review checks it against the default branch and releases it there if it holds; if it "
            "does not, it checks it on the branches its writer's working trees reported on (author_lines) and places "
            "it on the one where it holds."
        )
    at = f' lines="{xml_attr(offered)}"' if lines else ""
    at += f' author_lines="{xml_attr(authors)}"' if authors else ""
    return [f'{indent}<held reason="{xml_attr(reason)}"{at}>{xml_text(said)}</held>']


def unmeasured_badge(entry: dict[str, Any]) -> str:
    """A listing badge for an entry held, or written from a branch nobody measured (HK-D25 rule 8) — beside the title,
    where a scanned listing is read; nothing for any other entry."""
    if str(entry.get("held_reason") or "").strip():
        return " [HELD]"
    if str(entry.get("line_unmeasured") or "").strip():
        return " [BRANCH NOT MEASURED]"
    return ""
