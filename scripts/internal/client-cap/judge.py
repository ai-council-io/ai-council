"""The verdict of smoke leg 16zb: what the client handed a model of the probe tool, road by road.

    judge.py <work-dir> <expected-cap> <cap-source> <probe-tool-name> <client-version> <verdict.json>

Reached from scripts/internal/client-cap-leg.sh after both of its runs. For each road directory
under <work-dir> (`direct`, `deferred`) it reads what the recording stand-in wrote
(`requests.jsonl`), the client's exit status (`rc`) and its stderr (`client.err`), and writes one
verdict per marker to <verdict.json>: `{"outcome": "pass" | "fail" | "not-judged", "text": …}`,
plus `drift` — a sentence for the leg to WARN with, or "".

## What it does not do

It does not decide what counts as a road. A road is the shape the tool arrived in — directly in
`tools[]`, or in `tools[]` with `defer_loading` after a ToolSearch call — and a run that produced
the other shape is a failed measurement, not a measurement of the other road. And it reads no
length off `len()`: the client appends "… [truncated]" to a cut, so `len()` would count the suffix
as delivered text (2 061 for a cut at 2 048). The kept length is the longest prefix the client
passed on UNCHANGED, compared against the texts imported from the probe server itself.
"""

from __future__ import annotations

import json
import os
import pathlib
import sys
from dataclasses import dataclass, field

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from probe_mcp_server import DESCRIPTION, PARAMETER, PARAMETER_DESCRIPTION  # noqa: E402

#: The client's switch for each road, and the shape the tool must arrive in on it.
ROADS = (("direct", "false", False), ("deferred", "true", True))
_ERR_HEAD = 300


@dataclass
class Road:
    name: str
    switch: str
    deferred: bool
    requests: int = 0
    rc: str = ""
    err: str = ""
    tool_search_offered: bool = False
    wrong_shape: bool = False
    carried_by: list[int] = field(default_factory=list)
    description_kept: int | None = None
    parameter_kept: int | None = None
    parameter_missing: bool = False

    @property
    def measured(self) -> bool:
        return bool(self.carried_by)


def _kept(original: str, delivered: object) -> int:
    return len(os.path.commonprefix([original, delivered if isinstance(delivered, str) else ""]))


def _read(work: pathlib.Path, name: str, switch: str, deferred: bool, probe: str) -> Road:
    road = Road(name, switch, deferred)
    base = work / name
    road.rc = (base / "rc").read_text(encoding="utf-8").strip() if (base / "rc").exists() else ""
    if (base / "client.err").exists():
        road.err = " ".join((base / "client.err").read_text(errors="replace").split())[:_ERR_HEAD]
    rows = []
    if (base / "requests.jsonl").exists():
        for line in (base / "requests.jsonl").read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                continue
    road.requests = len(rows)
    for row in rows:
        body = row.get("body") if isinstance(row.get("body"), dict) else {}
        tools = [t for t in body.get("tools") or [] if isinstance(t, dict)]
        road.tool_search_offered |= any(t.get("name") == "ToolSearch" for t in tools)
        for tool in (t for t in tools if t.get("name") == probe):
            if bool(tool.get("defer_loading")) != deferred:
                road.wrong_shape = True
                continue
            road.carried_by.append(int(row.get("n") or 0))
            kept = _kept(DESCRIPTION, tool.get("description"))
            road.description_kept = kept if road.description_kept is None else min(
                road.description_kept, kept)
            prop = ((tool.get("input_schema") or {}).get("properties") or {}).get(PARAMETER)
            if not isinstance(prop, dict):
                road.parameter_missing = True
                road.parameter_kept = 0
                continue
            kept = _kept(PARAMETER_DESCRIPTION, prop.get("description"))
            road.parameter_kept = kept if road.parameter_kept is None else min(
                road.parameter_kept, kept)
    return road


def _why_unmeasured(road: Road, probe: str) -> str:
    if road.requests == 0:
        exit_note = f"exited {road.rc}" if road.rc not in ("", "0") else "finished"
        if road.rc == "124":
            exit_note = "exited 124 (the leg's timeout)"
        return (f"the client {exit_note} without asking the model anything"
                + (f": {road.err}" if road.err else ""))
    if road.wrong_shape:
        wanted, got = (("deferred", "directly")
                       if road.deferred else ("direct", "deferred behind ToolSearch"))
        return (f"asked for the {wanted} road (ENABLE_TOOL_SEARCH={road.switch}), the tool arrived "
                f"{got} — the switch this leg selects roads with no longer does")
    if road.deferred and not road.tool_search_offered:
        return (f"with ENABLE_TOOL_SEARCH={road.switch} the client offered no ToolSearch tool in "
                f"{road.requests} request(s) — the deferred road this leg drives has changed shape")
    return (f"{road.requests} request(s) reached the model and none carried {probe} — the probe "
            "server did not connect, or the client hands tools over another way"
            + (f" (client exit {road.rc}: {road.err})" if road.rc not in ("", "0") else ""))


def _where(roads: list[Road]) -> str:
    if len(roads) == len(ROADS):
        return "on both roads"
    return f"on the {roads[0].name} road only"


def judge(
    work: pathlib.Path, cap_text: str, cap_source: str, probe: str, version: str,
) -> dict[str, object]:
    roads = [_read(work, name, switch, deferred, probe) for name, switch, deferred in ROADS]
    measured = [road for road in roads if road.measured]
    client = version or "the client"
    verdict: dict[str, object] = {"client": version, "drift": ""}

    if len(measured) == len(roads):
        carried = "; ".join(
            f"{road.name}: request {road.carried_by[0]}"
            + (" after a ToolSearch call" if road.deferred else "")
            for road in roads
        )
        verdict["measured"] = {"outcome": "pass",
                               "text": f"{client} handed the probe tool to the model on both roads "
                                       f"({carried})"}
    else:
        lost = "; ".join(f"{road.name} road: {_why_unmeasured(road, probe)}"
                         for road in roads if not road.measured)
        verdict["measured"] = {"outcome": "fail", "text": f"{client} — {lost}"}

    if not measured:
        nothing = {"outcome": "not-judged",
                   "text": "the client handed no probe tool to the model on any road"}
        verdict["cut-at-contract"] = dict(nothing)
        verdict["schema-whole"] = dict(nothing)
        return verdict

    where = _where(measured)
    if not cap_text.isdigit():
        verdict["cut-at-contract"] = {
            "outcome": "fail",
            "text": f"no cap to judge by — CLIENT_DESCRIPTION_CAP could not be read from "
                    f"services/mcp-server/src/mcp_server/tool_contract.py, and "
                    f"SMOKE_CLIENT_CAP_EXPECTED ({cap_text or 'unset'}) is not a number",
        }
    else:
        cap = int(cap_text)
        short = [road for road in measured if (road.description_kept or 0) < cap]
        if short:
            detail = "; ".join(
                f"{road.name} road kept {road.description_kept}" for road in short)
            verdict["cut-at-contract"] = {
                "outcome": "fail",
                "text": f"{client} keeps fewer characters of a tool description than {cap} "
                        f"({cap_source}): {detail} — a description between the kept length and {cap} "
                        "loses its tail before any model reads it. Lower CLIENT_DESCRIPTION_CAP in "
                        "tool_contract.py to the kept length and rewrite the descriptions the unit "
                        "gate then names",
            }
        else:
            kept = sorted({road.description_kept or 0 for road in measured})
            whole = len(DESCRIPTION)
            said = " / ".join("the whole " + str(whole) if k == whole else str(k) for k in kept)
            verdict["cut-at-contract"] = {
                "outcome": "pass",
                "text": f"{client} keeps {said} characters of a tool description {where} — every "
                        f"description held to {cap} ({cap_source}) arrives whole",
            }
            if kept[0] > cap:
                verdict["drift"] = (
                    f"{client} now keeps {said} characters {where}, more than {cap} "
                    f"({cap_source}): nothing is lost, but the server holds its descriptions "
                    "stricter than this client needs — raise CLIENT_DESCRIPTION_CAP with this "
                    "measurement beside it")

    total = len(PARAMETER_DESCRIPTION)
    cut = [road for road in measured if road.parameter_kept != total]
    if cut:
        detail = "; ".join(
            f"{road.name} road: the tool arrived without its `{PARAMETER}` parameter"
            if road.parameter_missing
            else f"{road.name} road kept {road.parameter_kept} of {total}" for road in cut)
        verdict["schema-whole"] = {
            "outcome": "fail",
            "text": f"{client} no longer delivers a parameter's schema description whole ({detail})"
                    " — ADR-140 moved every parameter's documentation into the schema because the "
                    "schema arrived whole",
        }
    else:
        verdict["schema-whole"] = {
            "outcome": "pass",
            "text": f"the parameter's description arrived whole ({total} characters) {where}",
        }
    return verdict


def main() -> None:
    work, cap_text, cap_source, probe, version, out = sys.argv[1:7]
    verdict = judge(pathlib.Path(work), cap_text, cap_source, probe, version)
    pathlib.Path(out).write_text(json.dumps(verdict), encoding="utf-8")


if __name__ == "__main__":
    main()
