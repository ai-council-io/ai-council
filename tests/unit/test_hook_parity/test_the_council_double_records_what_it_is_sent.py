"""The Council double of the parity instrument records each request as the server would read it.

Two clients send here, `curl` (what the bash hooks use) and urllib (another HTTP stack, standing in
for the program's), so a field one client sends and the other does not is visible in a test rather
than in a comparison that reads it as a hook's difference.
"""
from __future__ import annotations

import json
import subprocess
import urllib.request
from pathlib import Path

from tests.hook_parity.double import Answer, CouncilDouble, Request


def _curl(*args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["curl", "-s", "--max-time", "5", *args], capture_output=True, text=True, check=True,  # noqa: S607
    ).stdout


def test_a_request_is_recorded_by_method_path_query_headers_and_body() -> None:
    with CouncilDouble() as double:
        _curl("-X", "POST", "-H", "Authorization: Bearer aic_x", "-H", "Content-Type: application/json",
              "--data", '{"b": 2, "a": 1}', f"{double.url}/mcp/hooks/project-rules?z=1&a=&a=2")
        taken = double.take()
    assert taken == (Request(
        method="POST", path="/mcp/hooks/project-rules", query=(("a", ""), ("a", "2"), ("z", "1")),
        headers=(("authorization", "Bearer aic_x"), ("content-type", "application/json")),
        body='{"a":1,"b":2}',
    ),)


def test_two_http_stacks_sending_the_same_request_are_recorded_the_same() -> None:
    body = json.dumps({"a": 1, "b": [1, 2]}).encode()
    with CouncilDouble({("POST", "/x"): Answer(200, {})}) as double:
        _curl("-X", "POST", "-H", "Content-Type: application/json", "--data-binary", body.decode(),
              f"{double.url}/x?q=1")
        by_curl = double.take()
        urllib.request.urlopen(urllib.request.Request(  # noqa: S310 — the double on 127.0.0.1
            f"{double.url}/x?q=1", data=body, method="POST", headers={"Content-Type": "application/json"},
        ), timeout=5).read()
        by_urllib = double.take()
    assert by_curl == by_urllib, "user-agent, accept and length are the client's, not the hook's"


def test_a_route_answers_from_the_table_and_an_unknown_one_answers_404() -> None:
    answers = {("GET", "/mcp/hooks/project"): Answer(200, {"project_id": "p-1"})}
    with CouncilDouble(answers) as double:
        known = _curl("-w", " %{http_code}", f"{double.url}/mcp/hooks/project?name=x")
        unknown = _curl("-w", " %{http_code}", f"{double.url}/nowhere")
        assert len(double.take()) == 2
        assert double.take() == (), "take() hands each request over once"
    assert known == '{"project_id": "p-1"} 200'
    assert unknown.endswith(" 404")


def test_a_large_body_sent_with_expect_100_continue_is_received_whole(tmp_path: Path) -> None:
    """curl asks `Expect: 100-continue` above 1 KiB; a double that ignored it would record nothing."""
    big = tmp_path / "big.json"
    big.write_text(json.dumps({"text": "x" * 200_000}), encoding="utf-8")
    with CouncilDouble() as double:
        _curl("-X", "POST", "-H", "Content-Type: application/json", "--data-binary", f"@{big}", f"{double.url}/big")
        [request] = double.take()
    assert json.loads(request.body) == json.loads(big.read_text(encoding="utf-8"))
