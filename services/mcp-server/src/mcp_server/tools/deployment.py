"""How to run this project here — read on demand, never injected wholesale.

A worker that has to work out how to start a project reverse-engineers it, and
when it cannot, it fakes the verification instead (observed 2026-07-29: the
worker hit a licence gate and spent its turn intercepting ``fetch`` and ``XHR``).

The recipe therefore lives in the project's deployment section and is fetched
with a tool rather than pasted into every prompt: most tasks never deploy and
should not pay for it in context, and the manifest can be long. What the mentor
puts in the brief is a POINTER — one line — not the payload.

The tool is named after the question the agent is actually asking itself. An
agent reaches for ``how_to_run_this_project`` far more readily than for
``get_deployment_manifest``, and a tool that does not get called is the same
failure as no tool at all.

Secret VALUES are deliberately absent from every response here. They are already
on disk in the stand, placed before the worker woke; there is no call that
returns one, so a worker that reads an injected instruction in a code comment has
nothing to exfiltrate through.
"""

from __future__ import annotations

from mcp_server.client import get_client, resolve_project
from mcp_server.project_checks import (
    COMMANDS_KEY,
    EVIDENCE_KEY,
    recorded_checks,
)
from mcp_server.server import mcp


def _render(
    manifest: str,
    secrets: list[dict[str, str]],
    evidence: str = "",
    checks: list[str] | None = None,
    checks_evidence: str = "",
) -> str:
    lines: list[str] = []
    if manifest.strip():
        lines.append("# How to run this project\n")
        lines.append(manifest.rstrip())
        # Provenance travels with the recipe. A recipe someone READ off a
        # compose file and one they RAN look identical on the page and are
        # worth very different amounts when the next task is deciding whether
        # to trust it or re-check it.
        lines.append(
            "\n\n_How this was established: "
            + (evidence.strip() or "not stated by whoever recorded it.")
            + "_",
        )
    else:
        lines.append(
            "# How to run this project\n\n"
            "Nobody has recorded this yet. Work it out, and once you have a "
            "command that VERIFIABLY brings the project up, record it with "
            "`record_deployment_recipe` so the next task starts from it.",
        )

    # How the project is CHECKED — a different question from how it is started, and the only
    # place the completion checklist may take a command from. Rendered here too, so an agent
    # that reaches for the recipe before working gets both answers in one read.
    lines.append("\n\n## How this project is checked\n")
    if checks:
        lines.extend(f"\n- {check}" for check in checks)
        lines.append(
            "\n\n_How these were established: "
            + (checks_evidence or "not stated by whoever recorded it.")
            + "_",
        )
    else:
        lines.append(
            "\nNobody has recorded this yet, so the completion checklist asks for this "
            "project's tests and linters without naming a command — a command guessed from a "
            "build file is an instruction nobody verified. Once you have commands you have "
            "actually RUN, record them with `record_check_commands`.",
        )

    files = [s for s in secrets if s.get("kind") == "file"]
    variables = [s for s in secrets if s.get("kind") == "variable"]

    if files or variables:
        lines.append(
            "\n\n## Environment already provided\n\n"
            "These were placed into your stand before you started — you do not "
            "need to obtain them, and their values are not readable through any "
            "tool.",
        )
    for f in files:
        where = (
            f"`{f['target_path']}`"
            if f.get("target_path")
            else (
                "**not placed yet** — its destination is unknown. It is staged "
                "outside the worktree; if you work out where it belongs, move it "
                "and record the path with `record_deployment_secret_path`."
            )
        )
        desc = f" — {f['description']}" if f.get("description") else ""
        lines.append(f"\n- file `{f['name']}` → {where}{desc}")
    for v in variables:
        desc = f" — {v['description']}" if v.get("description") else ""
        lines.append(f"\n- variable `{v['name']}` (exported){desc}")

    return "".join(lines)


@mcp.tool()
async def how_to_run_this_project(project: str | None = None) -> str:
    """Call BEFORE trying to start, deploy, or verify this project in a browser.

    Returns the project's recorded deployment recipe plus an inventory of the
    files and variables already placed in your stand. Values are never included —
    they are on disk where the project expects them.

    Args:
        project: Project UUID or name. Omit to use the task's project.
    """
    project_id = await resolve_project(project)
    client = get_client()
    settings = await client.get_project(project_id)
    manifest = str(
        (settings.get("settings") or {}).get("deployment_manifest", "") or "",
    )
    evidence = str(
        (settings.get("settings") or {}).get(
            "deployment_manifest_evidence", "",
        ) or "",
    )
    checks, checks_evidence = recorded_checks(settings.get("settings"))
    listing = await client.list_deployment_secrets(project_id)
    return _render(
        manifest,
        list(listing.get("secrets", [])),
        evidence,
        checks=checks,
        checks_evidence=checks_evidence,
    )


@mcp.tool()
async def record_deployment_recipe(
    manifest: str,
    evidence: str,
    project: str | None = None,
) -> str:
    """Call AFTER working out how this project starts, to record it and what proved it.

    This becomes durable configuration every later task starts from, so a recipe
    that is merely plausible costs each of them the time to discover it is wrong.

    ``evidence`` is what you OBSERVED, not an assurance: the command you ran and
    what came back. If you did not run it, say that plainly — "not executed;
    read from infrastructure/docker-compose.yml" is a useful recording and an
    honest one. It is stored verbatim and shown to whoever reads the recipe next,
    so an unproved recipe stays useful without pretending to be proved.

    You are the right author for this: when you change how the project starts —
    adding a service, a migration step — you know it before anyone else does.

    Args:
        manifest: Free prose. Commands, readiness signal, known traps.
        evidence: What you observed. Say so if you did not run it.
        project: Project UUID or name. Omit to use the task's project.
    """
    project_id = await resolve_project(project)
    client = get_client()
    await client.update_project_settings(
        project_id,
        {
            "deployment_manifest": manifest,
            "deployment_manifest_evidence": evidence,
        },
    )
    return (
        f"Recorded the deployment recipe for {project_id} "
        f"({len(manifest)} chars), with your evidence attached to it. "
        f"Future tasks read both before starting."
    )


@mcp.tool()
async def record_check_commands(
    commands: list[str],
    evidence: str,
    project: str | None = None,
) -> str:
    """Call AFTER running this project's own tests, linter or type checker, to record how.

    The completion checklist every session gets at the end of a turn names a command only if
    somebody recorded it for THIS project. Until then it asks for the project's tests and
    linters without naming anything, because a command inferred from a build file is an
    instruction nobody verified: knowing that a project uses Maven does not say whether its
    tests are run with ``./mvnw test``, ``./mvnw -pl <module> test`` or a script beside it.

    Write each entry as the checklist line you want the next session to see — a short claim and
    the command that settles it, e.g. ``the affected tests pass — `./mvnw -pl core test` ``.
    What you pass is printed verbatim, on the agent's side AND on the person's screen.

    ``evidence`` is what you OBSERVED, in your own words: the run and what came back. Say so
    plainly if you did not run them — it is stored verbatim beside the commands and shown to
    whoever reads them next, so an unproved recording stays useful without pretending.

    Args:
        commands: One check per entry, as the line to print. Blank entries are dropped.
        evidence: What you observed when you ran them. Say so if you did not run them.
        project: Project UUID or name. Omit to use the task's project.
    """
    cleaned = [line.strip() for line in commands if line.strip()]
    if not cleaned:
        # Writing the empty list would erase whatever a person recorded on the settings page,
        # and an agent calling this with nothing has worked nothing out. Refuse in words.
        return (
            "Nothing was recorded: every entry was blank. Pass one check per entry, each the "
            "line you want the next session's checklist to show, and say in `evidence` what "
            "you observed when you ran them."
        )

    project_id = await resolve_project(project)
    client = get_client()
    await client.update_project_settings(
        project_id,
        {COMMANDS_KEY: cleaned, EVIDENCE_KEY: evidence},
    )
    return (
        f"Recorded {len(cleaned)} check(s) for {project_id}, with your evidence attached. "
        f"Every completion checklist in this project now names them; an operator can edit them "
        f"on the project's Deployment settings page."
    )


@mcp.tool()
async def record_deployment_secret_path(
    name: str,
    target_path: str,
    kind: str = "file",
    project: str | None = None,
) -> str:
    """Call AFTER a run proved where a provided file belongs, to record its path.

    A human may leave a path empty ("I don't know") or set one that is
    confidently wrong; both leave you tripping over a file that is not where the
    project looks for it. Once you have moved it and the project has actually
    come up, record the real path so nobody trips again.

    This edits metadata only. The secret's VALUE is never read or written here.

    Args:
        name: The item's name as shown by ``how_to_run_this_project``.
        target_path: Repo-relative path that worked.
        kind: "file" (default) or "variable".
        project: Project UUID or name. Omit to use the task's project.
    """
    project_id = await resolve_project(project)
    client = get_client()
    await client.upsert_deployment_secret(
        project_id,
        kind=kind,
        name=name,
        target_path=target_path,
        value_unchanged=True,
    )
    return f"Recorded {kind} `{name}` → `{target_path}` for {project_id}."
