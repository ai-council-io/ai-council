"""CLI of the review load run (ADR-169). See `tests.load.review` for the steps.

    uv run python -m tests.load.review make-repo /home/me/projects/.review-load-x10
    uv run python -m tests.load.review rules --project <id> --token-file <file>
    uv run python -m tests.load.review serve-reviewer --port-file <file> [--tally-file <file>]
    uv run python -m tests.load.review follow --project <id> --run <id> --token-file <file>

The token is read from a file and never printed: it is a session of whoever runs this.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import asdict
from pathlib import Path

import httpx

from tests.load.review import reviewer, world
from tests.scale_profile import BIG_CRM, HEADROOM


def _headers(token_file: Path) -> dict[str, str]:
    return {"Authorization": f"Bearer {token_file.read_text(encoding='utf-8').strip()}"}


async def _write_rules(base_url: str, token_file: Path, project: str, concurrency: int) -> int:
    bodies = world.rulebook(BIG_CRM, headroom=HEADROOM)
    gate = asyncio.Semaphore(concurrency)
    failures: list[str] = []
    started = time.monotonic()
    async with httpx.AsyncClient(base_url=base_url, headers=_headers(token_file),
                                 timeout=300) as client:

        async def one(body: dict[str, object]) -> None:
            async with gate:
                answer = await client.post(f"/api/v1/projects/{project}/conventions", json=body)
                if answer.status_code != 201:  # noqa: PLR2004 - Created
                    failures.append(f"{body['name']}: HTTP {answer.status_code} {answer.text[:200]}")

        await asyncio.gather(*(one(b) for b in bodies))
    spent = time.monotonic() - started
    print(json.dumps({"rules": len(bodies), "failed": len(failures), "seconds": round(spent, 1),
                      "first_failures": failures[:5]}, ensure_ascii=False))
    return 1 if failures else 0


async def _follow(base_url: str, token_file: Path, project: str, run: str, poll: float) -> int:
    started = time.monotonic()
    last = None
    async with httpx.AsyncClient(base_url=base_url, headers=_headers(token_file),
                                 timeout=60) as client:
        while True:
            answer = await client.get(f"/api/v1/projects/{project}/review-runs/{run}")
            state = answer.json() if answer.status_code == 200 else {"state": f"HTTP {answer.status_code}"}  # noqa: PLR2004
            now = (state.get("state"), state.get("calls_done"), state.get("calls_total"))
            if now != last:
                print(f"{time.monotonic() - started:8.1f}s {now[0]} {now[1]} of {now[2]} calls",
                      flush=True)
                last = now
            if state.get("state") not in ("RUNNING",):
                print(json.dumps(state, ensure_ascii=False)[:2000])
                return 0 if state.get("state") == "COMPLETED" else 1
            await asyncio.sleep(poll)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m tests.load.review")
    sub = parser.add_subparsers(dest="step", required=True)
    repo = sub.add_parser("make-repo", help="build the load world's git repository")
    repo.add_argument("target", type=Path)
    steps = {
        "rules": "create the load world's rulebook in a project through the gateway",
        "follow": "poll a review run until it ends, printing its calls as they move",
    }
    for name, said in steps.items():
        step = sub.add_parser(name, help=said)
        step.add_argument("--base-url", default="http://localhost:8000")
        step.add_argument("--token-file", type=Path, required=True)
        step.add_argument("--project", required=True)
    sub.choices["rules"].add_argument("--concurrency", type=int, default=8)
    sub.choices["follow"].add_argument("--run", required=True)
    sub.choices["follow"].add_argument("--poll", type=float, default=15.0)
    serve = sub.add_parser(
        "serve-reviewer", help="serve the stand-in Messages API the host worker's claude calls",
    )
    serve.add_argument("--port-file", type=Path, required=True)
    serve.add_argument("--tally-file", type=Path)
    args = parser.parse_args()

    if args.step == "make-repo":
        started = time.monotonic()
        facts = world.make_repository(args.target, scale=BIG_CRM, headroom=HEADROOM)
        summary = asdict(facts)
        summary["reviewed_paths"] = len(facts.reviewed_paths)
        summary["moved_paths"] = len(facts.moved_paths)
        summary["seconds"] = round(time.monotonic() - started, 1)
        print(json.dumps(summary))
        return 0
    if args.step == "rules":
        return asyncio.run(_write_rules(args.base_url, args.token_file, args.project,
                                        args.concurrency))
    if args.step == "follow":
        return asyncio.run(_follow(args.base_url, args.token_file, args.project, args.run,
                                   args.poll))
    reviewer.serve(args.port_file, tally_file=args.tally_file)
    return 0


if __name__ == "__main__":
    sys.exit(main())
