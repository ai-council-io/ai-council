"""The recall trigger counts what the agent SAID, not what it was handed, and stays quiet.

This hook is the first surface in the project that VOLUNTEERS knowledge nobody asked for, on
`Write`, `Edit` and `Bash`. Everything it does is therefore constrained by one asymmetry: a
plausible wrong line costs trust in the whole mechanism and every line after it, while a missed
recall costs one un-recalled entry. So the tests here are mostly about SILENCE — below the
threshold, on furniture, on a second showing, when the base has nothing, when it is switched off.

They run the real hook (`council-hooks recall-trigger`) against a real (stub) HTTP base: most of
what can go wrong lives between the counting and the reader — what the hint prints, what state it
keeps between calls, what the base's answer is matched against — and none of that is reachable by
testing the counting in isolation.
"""
from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import subprocess
import threading
import uuid
from collections.abc import Iterator
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest

from tests.council_hooks_program import program
from tests.hook_invocation_gate import hook_isolation_env
from tests.unit.test_hooks.program_place import place

# Where the counting rules are declared since the hook became the program (HK-3.2).
COUNTING = Path(__file__).resolve().parents[3] / "council-hooks/src/recall_count.rs"
REPO = Path(__file__).resolve().parents[3]

#: What the stub answers with, and what it was asked. Rebound per test by the fixture.
ANSWER: dict = {"results": []}
ASKED: list[str] = []
#: An answer for one term (`q`), where a test needs the base to say different things about
#: different terms. Any term not named here gets `ANSWER`.
ANSWER_BY_TERM: dict[str, dict] = {}


class _Base(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        ASKED.append(self.path)
        term = (parse_qs(urlsplit(self.path).query).get("q") or [""])[0]
        body = json.dumps(ANSWER_BY_TERM.get(term, ANSWER)).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002, N802 — matches BaseHTTPRequestHandler
        """Silence: the stub's access log would otherwise land in pytest's captured stderr."""


def _searches() -> list[str]:
    """The searches the hook sent — `ASKED` also holds what it asks around them: the project, for the default branch
    its reader's base is measured against (BR-4.5b-2)."""
    return [path for path in ASKED if "/knowledge-similar" in path]


@pytest.fixture
def base() -> Iterator[str]:
    """A real HTTP server on a real socket, so the hook's HTTP client runs for real."""
    ANSWER["results"] = []
    ASKED.clear()
    ANSWER_BY_TERM.clear()
    server = http.server.HTTPServer(("127.0.0.1", 0), _Base)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def session(tmp_path: Path) -> Iterator[tuple[str, str, Path]]:
    """A session id, a project id, and a transcript path — all unique, all cleaned up.

    The uniqueness is not decoration. An earlier hook test in this repository keyed its session
    on ``tmp_path.name``, which pytest REUSES across runs, and passed on state left by the
    previous run rather than on the behaviour it asserted.
    """
    session_id = f"recall-test-{uuid.uuid4()}"
    project_name = f"recall-proj-{uuid.uuid4().hex[:12]}"
    project_id = str(uuid.uuid4())

    # Resolution without a network: the hook reads this cache before it asks the API. Writing it
    # is how the test gets a project id without touching the shared config.json.
    cache = place("project-resolution", str(REPO), project_name)
    cache.write_text(project_id)

    transcript = tmp_path / "transcript.jsonl"
    try:
        yield session_id, project_name, transcript
    finally:
        cache.unlink(missing_ok=True)
        state = _state_dir(session_id)
        if state.exists():
            shutil.rmtree(state, ignore_errors=True)


def _state_dir(session_id: str) -> Path:
    return place("session", session_id)


def _say(text: str, *, thinking: bool = False) -> str:
    """One assistant turn — the agent's OWN words."""
    kind = "thinking" if thinking else "text"
    return json.dumps({
        "type": "assistant",
        "message": {"content": [{"type": kind, kind: text}]},
    })


def _heard(text: str) -> str:
    """One tool result — words HANDED to the agent, which must never be counted."""
    return json.dumps({
        "type": "user",
        "message": {"content": [{"type": "tool_result", "content": text}]},
    })


def _compacted(summary: str) -> str:
    """A context compaction as the client writes it: APPENDED, never a rewrite of the file.

    Three records, in the shape measured on a live transcript (2.1.284): the boundary, the
    summary the agent is handed as a user turn, and a hook's context attachment after it. Only
    the boundary says that the agent's context was replaced; the other two are words HANDED to
    it, and the summary routinely repeats the very identifiers the agent used before.
    """
    return "\n".join([
        json.dumps({
            "type": "system", "subtype": "compact_boundary", "content": "Conversation compacted",
            "compactMetadata": {"trigger": "auto", "preTokens": 969552, "postTokens": 10706},
        }),
        json.dumps({
            "type": "user", "isCompactSummary": True,
            "message": {"role": "user", "content": f"This session is being continued. {summary}"},
        }),
        json.dumps({
            "type": "attachment",
            "attachment": {"type": "hook_additional_context", "content": [summary]},
        }),
    ])


def _run(
    session: tuple[str, str, Path],
    base_url: str,
    *,
    env: dict[str, str] | None = None,
) -> str:
    session_id, project_name, transcript = session
    payload = json.dumps({
        "session_id": session_id,
        "transcript_path": str(transcript),
        "tool_name": "Bash",
        "tool_input": {"command": "ls"},
    })
    full = {
        **os.environ,
        **hook_isolation_env(),
        # The program reads its key beside the hooks root: a private one, never the machine's.
        "AI_COUNCIL_HOOKS_ROOT": str(transcript.parent / "hooks-root"),
        "AI_COUNCIL_URL": base_url,
        "AI_COUNCIL_PROJECT_NAME": project_name,
        "CLAUDE_PROJECT_DIR": str(REPO),
        **(env or {}),
    }
    out = subprocess.run(  # noqa: S603
        [str(program()), "--agent", "claude-code", "recall-trigger"],
        input=payload, capture_output=True, text=True, check=False, env=full,
    )
    assert out.returncode == 0, (
        "a hook on PreToolUse must never exit non-zero for its own reasons — a non-zero code "
        f"here would BLOCK the agent's tool call. stderr: {out.stderr[:400]}"
    )
    return out.stdout


def _found(title: str, fqn: str) -> dict:
    return {"results": [{"title": title, "fqn": fqn, "score": 0.71}]}


# ---------------------------------------------------------------------------
# What counts as attention
# ---------------------------------------------------------------------------


def test_it_fires_on_the_agents_own_repeated_words(
    session: tuple[str, str, Path], base: str,
) -> None:
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"checking provisional_until again ({n})")
                                    for n in range(12)))
    ANSWER.update(_found("The provisional layer is not Draft Mode",
                         "proj::knowledge/decision/eaa3a75c"))

    out = _run(session, base)

    assert "[Recall]" in out
    assert "provisional_until" in out


def test_words_handed_to_the_agent_are_not_attention(
    session: tuple[str, str, Path], base: str,
) -> None:
    """The distinction this whole hook exists for.

    Counting tool results measures DELIVERY. Delivery and attention were confused once already
    in this project, at a cost of 2 % precision against 75 %: material arrives constantly and is
    read rarely, so a counter fed by arrivals fires on whatever the base happened to send.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_heard(f"provisional_until appears here ({n})")
                                    for n in range(40)))
    ANSWER.update(_found("Should never be reached", "proj::knowledge/decision/xxxx"))

    assert _run(session, base) == ""
    assert ASKED == [], "the base must not even be asked about a term the agent never used"


def _transcript_directory() -> Path:
    """Where the client files this checkout's transcripts: its root, `/` and `_` written as `-`.

    Derived from the checkout, never written as a login. A literal would carry one machine's home
    into the open tree (OC-8, 2026-12-11), and it is wrong on every other machine anyway — where
    this finds nothing, the corpus test below skips BY NAME rather than passing quietly.
    """
    slug = "-" + str(Path(__file__).resolve().parents[3]).lstrip("/").replace("/", "-").replace("_", "-")
    return Path.home() / ".claude/projects" / slug


TRANSCRIPTS = _transcript_directory()

#: The date the corpus is split at: since then the client records the agent's reasoning as text in
#: most transcripts. A fixed date, so it never ages.
RECORDED_SINCE = "2026-09-21"


def _reasoning_of(path: Path) -> tuple[str, str]:
    """(first timestamp, kind) of one transcript — kind is `none`, `empty` or `text`.

    `empty`: the agent's `thinking` blocks are present with an empty field; `text`: at least one
    carries text, which `own_words` then counts.
    """
    first = ""
    blocks = filled = 0
    with path.open(errors="ignore") as handle:
        for line in handle:
            try:
                record = json.loads(line)
            except Exception:  # noqa: BLE001, S112
                continue
            first = first or str(record.get("timestamp") or "")
            content = (record.get("message") or {}).get("content")
            if record.get("type") != "assistant" or not isinstance(content, list):
                continue
            for block in content:
                if isinstance(block, dict) and block.get("type") == "thinking":
                    blocks += 1
                    filled += 1 if (block.get("thinking") or "").strip() else 0
    return first, ("none" if not blocks else "text" if filled else "empty")


def test_both_branches_are_live_and_the_docstring_says_how_much() -> None:
    """The header states a PROPORTION with its date, and this reads the whole corpus to check it.

    The first version asserted the `thinking` field was empty in 100 % of transcripts, sampled
    twelve of them in filename order, and was green while the claim was false. The second held
    the shape "most transcripts record no reasoning" — true of its 2026-08 corpus (206 of 226
    empty) and false a month later: this test went red on 2026-10-28 at 144 of 278 recording it.
    A property of the CLIENT's transcripts moves under the hook, so the claim carries its date.

    What it defends now is the shape of the header's claim for transcripts opened since
    `RECORDED_SINCE`: MOST record reasoning, and a minority still do not — so `own_words` counts
    mostly what the agent reasoned, and for the rest only what it said, and both branches are
    live. If reasoning stops being recorded for most, the counter is back to speech; if the
    minority vanishes, "for the rest" is dead text. Either way the header must be rewritten, and
    this fails.

    Announced skip, never silent: no transcripts means UNCHECKED, which is not the same as
    confirmed.
    """
    files = sorted(TRANSCRIPTS.glob("*.jsonl")) if TRANSCRIPTS.is_dir() else []
    if not files:
        pytest.skip(
            "no transcripts on this machine — the proportion is UNCHECKED here, not confirmed",
        )

    kinds = [kind for first, kind in map(_reasoning_of, files)
             if kind != "none" and first >= RECORDED_SINCE]
    if not kinds:
        pytest.skip(f"no reasoning blocks in transcripts opened since {RECORDED_SINCE} — "
                    "nothing to take a share of")

    with_text = kinds.count("text")
    share = with_text / len(kinds)
    assert 0.5 < share < 0.95, (
        f"since {RECORDED_SINCE}, {with_text} of {len(kinds)} transcripts record reasoning "
        f"({share:.0%}). This test says most do and a minority do not, so the counter sees "
        "mostly reasoning and for the rest only speech; that no longer holds and this test and "
        "the docstring of `own_words` (council-hooks/src/recall_count.rs) must be rewritten."
    )


def test_thinking_counts_when_it_carries_text(
    session: tuple[str, str, Path], base: str,
) -> None:
    """A `thinking` block that carries text is the agent's own words, and is counted.

    Once a fixture of a case almost no transcript held (4 % in 2026-08), and labelled so; since
    2026-09-21 it is the commoner case (see the test above). The block has the form the client
    writes — `{"type": "thinking", "thinking": <text>, "signature": …}`; `own_words` reads the
    `thinking` field and nothing else, so the signature is left out here.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"rebind_all_knowledge, again ({n})", thinking=True)
                                    for n in range(12)))
    ANSWER.update(_found("The rebind reached 8% of entries", "proj::knowledge/note/bbbb"))

    assert "[Recall]" in _run(session, base)


@pytest.mark.parametrize("term", [
    "agent-job-worker",   # the one the user asked about, silent for the hook's whole first day
    "claude-bridge",
    "agent-gateway",
])
def test_a_kebab_name_is_a_name(term: str, session: tuple[str, str, Path], base: str) -> None:
    """This project names services, scripts and workers in kebab, and the counter could not see it.

    Found as a SILENCE by the person using it — nothing was recalled about
    `start-agent-job-worker.sh` while the base held plenty. The tell had been in the code all
    along: `is_furniture` stripped `-service` and `-server`, a rule written for terms that could
    never reach it.

    Measured in agents' own words: `council-agent` 470 uses, `api-gateway` 289,
    `agent-job-worker` 49; 7 of the 10 most-used answered with an on-topic entry from the live
    base.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"разбираю {term} ({n})") for n in range(6)))
    ANSWER.update(_found("Suggest branch name — first synchronous job",
                         "proj::knowledge/decision/aaaa1111"))

    out = _run(session, base)

    assert "[Recall]" in out
    assert term in out


@pytest.mark.parametrize("term", ["read-only", "end-to-end", "fail-open", "one-shot"])
def test_hyphenated_english_is_not_a_name(
    term: str, session: tuple[str, str, Path], base: str,
) -> None:
    """A person reasoning writes hyphenated English constantly; none of it names anything.

    The live base agrees without being told — `one-shot`, `workspace-env` and `setting-sources`
    all stayed silent under `must_mention` while the real names answered. This list only keeps
    the loudest prose out of the candidate set before a request is spent on it.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"это {term} по замыслу ({n})") for n in range(8)))
    ANSWER.update(_found("Should never be reached", "proj::knowledge/note/xxxx"))

    assert _run(session, base) == ""


@pytest.mark.parametrize("term", [
    "file_path",        # envelope furniture — in every payload, about nothing
    "graph_service",    # where the work happens, never what it is about
    "brief_me_on",      # the agent's own instrument
    "updated_at",
])
def test_furniture_never_fires(term: str, session: tuple[str, str, Path], base: str) -> None:
    """The loudest terms in the corpus are the ones that say least.

    Session 0d measured the head of the distribution over 10 104 agent turns: tool names, service
    names and envelope fields are 15 % of all firings. Left in, they would be the FIRST thing
    every session ever saw from this hook, and the trigger would be the lamp that is always on.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"{term} {term} {term} ({n})") for n in range(30)))
    ANSWER.update(_found("Should never be reached", "proj::knowledge/note/xxxx"))

    assert _run(session, base) == ""


@pytest.mark.parametrize("term", [
    "DefaultKeyManager",             # said 7 times on keycloak and counted ZERO times
    "GzipResourceEncodingProvider",  # four humps
    "UserStorageManager",
])
def test_a_class_name_is_a_name(term: str, session: tuple[str, str, Path], base: str) -> None:
    """In a Java, C# or TypeScript project the class name IS what the agent repeats.

    Measured live on keycloak 2026-10-15 (`knowledge/note/caedb7fba6634e5bb33fa7e6f13f7b38`):
    the agent wrote `DefaultKeyManager` seven times in its own words, the hook read that text,
    and `recall-counts` held `getactivekey: 1` and `getkey: 1` and nothing else — the camelCase
    branch starts at a LOWERCASE letter, so a class name matched no form at all. The base
    answers for these names under `must_mention`, and the titles of keycloak's own entries are
    built out of them ("Realm keys: how DefaultKeyManager…", "UserStorageManager").

    Measured over the 12 largest transcripts of each project: keycloak had 2 candidates above
    the threshold in total and PascalCase doubles that; on ai_council it adds 87, all of them
    real subjects, once platforms and the client's own tool names are furniture (the test below).
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"читаю {term} ещё раз ({n})") for n in range(6)))
    ANSWER.update(_found("Realm keys: how the key manager picks the active key",
                         "proj::knowledge/note/cccc2222"))

    out = _run(session, base)

    assert "[Recall]" in out
    assert term in out


@pytest.mark.parametrize("furniture", [
    "GitHub",       # 393 own uses in the corpus — the forge, not the subject
    "GitLab",       # 157
    "SonarQube",    # 43 — the scanner
    "TypeScript",   # 31 — the language
    "PreToolUse",   # the client's own event vocabulary
    "MultiEdit",    # the agent's own instrument
])
def test_a_platform_or_the_clients_own_tool_is_not_a_subject(
    furniture: str, session: tuple[str, str, Path], base: str,
) -> None:
    """PascalCase brings its own loudest noise, and it is the same class `is_furniture` names.

    `GitHub` and `GitLab` are where the work happens, `TypeScript` what it is written in,
    `PreToolUse` and `MultiEdit` the agent's own instruments — the three groups already ruled
    out for `-service`, `_server` and the MCP tool names. Left in, they would be the FIRST thing
    every session saw from this hook: measured over the 12 largest ai_council transcripts, the
    five platform words alone account for 679 of the 111 terms PascalCase would add.

    The control is in the SAME text: a real class name said six times, which must still fire.
    Without it this test passes on a hook that counts nothing at all.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(
        [_say(f"{furniture} {furniture} {furniture} ({n})") for n in range(30)]
        + [_say(f"а предмет — ThemeResource ({n})") for n in range(6)],
    ))
    ANSWER.update(_found("Theme resources and their cache", "proj::knowledge/note/dddd3333"))

    out = _run(session, base)

    assert "ThemeResource" in out, (
        "the control did not fire — this test would then pass on a hook that counts nothing"
    )
    assert furniture not in out
    assert not [path for path in ASKED if furniture.lower() in path.lower()], (
        f"the base was asked about {furniture}: a request spent on furniture is the lamp that "
        "is always on, one request earlier"
    )


@pytest.mark.parametrize("term", [
    "OIDCLoginProtocol",   # 586 occurrences in keycloak's own services/src/main/java
    "JWSBuilder",          # an acronym with a single hump after it
    "IDToken",
    "KeycloakOIDCClient",  # the acronym in the MIDDLE
    "OAuth2Constants",
    "GRPCError",
    "DeleteMRNote",
])
def test_a_name_with_an_acronym_is_a_name(
    term: str, session: tuple[str, str, Path], base: str,
) -> None:
    """The PascalCase branch demanded a lowercase after EVERY capital, so an acronym hid the name.

    Found by the session filming the recall scene, on the fix that was supposed to close exactly
    this class: `DefaultKeyManager` counted, `OIDCLoginProtocol` did not. In an OAuth/OIDC
    codebase that is most of the vocabulary — `OIDCLoginProtocol` appears 586 times in keycloak's
    services tree, `APIResponse` 627 — and the base answers for those names (`OIDCLoginProtocol`
    5 entries, `SAMLEndpoint` 5, `IDToken` 4, measured 2026-10-15).
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"смотрю на {term} снова ({n})") for n in range(6)))
    ANSWER.update(_found("Ticket #51712: Logout URL does not allow OIDC response parameters",
                         "proj::knowledge/note/eeee4444"))

    out = _run(session, base)

    assert "[Recall]" in out
    assert term in out


@pytest.mark.parametrize("noise", [
    "OIDC", "SAML", "JWT",        # a bare acronym is a word of prose here, not a name
    "IDs", "URLs", "RPCs", "ADRs", "VMs",   # and so is one in the plural
    # Five letters and up — and THESE are the ones the two guards actually decide. Everything
    # above is refused by the length floor whether the guards exist or not, which is why both
    # guards survived a mutation with all 79 tests green (measured 2026-10-15): the words that
    # test them were never in the population.
    "UUIDs", "TODOs", "JSONs",    # a plural acronym long enough to clear the floor
    "CLAUDE", "RUNNING", "COMPLETED",   # a shouted word: the lookahead's own case
    "ACTIVE", "PASSIVE", "DISABLED",    # the same, in what the keycloak agents write
])
def test_a_bare_or_plural_acronym_is_not_a_name(
    noise: str, session: tuple[str, str, Path], base: str,
) -> None:
    """The same reason a single hump is not a name: it is how people write, not what they name.

    Measured in agents' own words, 12 largest transcripts of each project, 2026-10-15:

        the lookahead keeps out   ai_council  RUNNING 46, CLAUDE 38, FAILED 37, COMPLETED 33,
                                              CALLS 23, UNKNOWN 19, UNDETERMINED 18
                                  keycloak    ACTIVE 38, PASSIVE 23, README 23, DISABLED 19
        the plural rule keeps out ai_council  IDs 6, RPCs 5 — and nothing else above the
                                              threshold; both are under the five-character
                                              floor, so on THIS sample the rule's own
                                              contribution is zero and it exists for the
                                              longer case (`UUIDs`, `TODOs`, `JSONs`)

    Without a word of five letters or more this test says nothing about either guard: the
    floor refuses `OIDC` and `IDs` on its own. That is exactly how both guards came to be
    unheld — see the mutations in `knowledge/note/caedb7fba663…`.

    The control is in the SAME text: a real class name said six times, which must still fire.
    Without it this passes on a hook that counts nothing at all.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(
        [_say(f"{noise} {noise} {noise} снова ({n})") for n in range(10)]
        + [_say(f"а предмет — DefaultKeyManager ({n})") for n in range(6)],
    ))
    ANSWER.update(_found("Realm keys: how the key manager picks the signing key",
                         "proj::knowledge/note/cccc2222"))

    out = _run(session, base)

    assert "DefaultKeyManager" in out, (
        "the control did not fire — this test would then pass on a hook that counts nothing"
    )
    assert noise not in out
    assert not [path for path in ASKED if f"q={noise}&" in path or path.endswith(f"q={noise}")], (
        f"the base was asked about {noise}: a request spent on prose is the lamp that is "
        "always on, one request earlier"
    )


def test_two_spellings_of_one_acronym_name_count_together(
    session: tuple[str, str, Path], base: str,
) -> None:
    """`OIDCLoginProtocol` and `OidcLoginProtocol` are one subject and must reach the bar as one.

    The fold is `normalise`'s lower-casing, the same one every other form goes through. Counted
    apart, a subject an agent spells both ways sits below the threshold for ever — and which
    spelling it reaches for is a habit, not a statement about what it is thinking about.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(
        [_say(f"OIDCLoginProtocol ({n})") for n in range(3)]
        + [_say(f"OidcLoginProtocol ({n})") for n in range(3)],
    ))
    ANSWER.update(_found("Ticket #51712: Logout URL and OIDC parameters",
                         "proj::knowledge/note/eeee4444"))

    out = _run(session, base)

    assert "[Recall]" in out, "six uses of one subject in two spellings did not reach the bar"
    assert "6 times" in out, f"the two spellings were counted apart: {out}"
    assert "OIDCLoginProtocol" in out, "the line must quote the spelling the agent reached first"


@pytest.mark.parametrize("term", ["RESOURCES_VERSION", "DETECTED_IN", "HOOK_DEFS"])
def test_a_screaming_snake_constant_is_a_name(
    term: str, session: tuple[str, str, Path], base: str,
) -> None:
    """A constant is an identifier, and the snake branch could not see it (it starts lowercase).

    Decided by measurement rather than by taste (2026-10-15, 12 largest transcripts each):
    counting them adds 2 candidates on keycloak (`RESOURCES_VERSION` 13 own uses, `ATOMIC_MOVE` 5)
    and 34 on ai_council, where the bulk are this project's own subjects — graph edge types
    (`MAPS_TO` 21, `DETECTED_IN` 11, `APPLIES_TO` 8), settings (`AI_COUNCIL_SCAN_VM_BIND` 11) and
    registries (`HOOK_DEFS` 8). The bases answer for them: `DETECTED_IN` 3 entries, `HOOK_DEFS` 4,
    `RESOURCES_VERSION` 2 on keycloak.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"правлю {term} ({n})") for n in range(6)))
    ANSWER.update(_found("L8 Smell Detection — supported types", "proj::knowledge/note/ffff5555"))

    out = _run(session, base)

    assert "[Recall]" in out
    assert term in out


@pytest.mark.parametrize("status", ["INVALID_ARGUMENT", "NOT_FOUND", "FAILED_PRECONDITION"])
def test_a_grpc_status_is_the_language_of_the_work_not_its_subject(
    status: str, session: tuple[str, str, Path], base: str,
) -> None:
    """The loudest constants in this project are status codes, and they say nothing about WHAT.

    Measured with the rest of the group: `NOT_FOUND` 21 own uses, `INVALID_ARGUMENT` 14,
    `PERMISSION_DENIED` 7, `FAILED_PRECONDITION` 7 — the top of what SCREAMING_SNAKE adds here.
    They are furniture by the rule already applied to the MCP tool names and to Cypher builtins:
    the vocabulary a refusal is written in, not the thing being refused. The control fires in the
    same text, so this cannot pass on a hook that counts nothing.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(
        [_say(f"ответ {status} снова ({n})") for n in range(10)]
        + [_say(f"а предмет — DETECTED_IN ({n})") for n in range(6)],
    ))
    ANSWER.update(_found("L8 Smell Detection — supported types", "proj::knowledge/note/ffff5555"))

    out = _run(session, base)

    assert "DETECTED_IN" in out, "the control did not fire"
    assert status not in out


def test_the_line_quotes_the_term_as_the_agent_wrote_it(
    session: tuple[str, str, Path], base: str,
) -> None:
    """One key per subject is the counter's business; the agent's own spelling is the reader's.

    `normalise` folds a term to lower case so that two spellings cannot reach the threshold
    apart. That key must not reach the line: "you have used \"defaultkeymanager\" 6 times" names
    a word the agent never wrote, and the hook's one claim about the READER is then visibly
    false. The query goes out in the same spelling, which is also the form every probe in
    `knowledge/note/caedb7fba6634e5bb33fa7e6f13f7b38` was measured with.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"DefaultKeyManager ({n})") for n in range(6)))
    ANSWER.update(_found("Realm keys", "proj::knowledge/note/cccc2222"))

    out = _run(session, base)

    assert 'used "DefaultKeyManager"' in out
    assert "defaultkeymanager" not in out
    assert [path for path in ASKED if "q=DefaultKeyManager" in path], (
        f"the query carries the folded key rather than the agent's spelling: {ASKED}"
    )


def _known_there_too(tree: Path, project_name: str) -> None:
    """The project this session resolved from the repository, resolved from *tree* as well: the
    hooks keep a resolution per directory (`council-hooks place project-resolution`), and a test
    that moves the session to another tree would otherwise assert on a hook that found no project
    at all."""
    known = place("project-resolution", str(REPO), project_name)
    place("project-resolution", str(tree), project_name).write_text(known.read_text())


def test_the_branch_being_worked_on_is_an_address_not_a_subject(
    session: tuple[str, str, Path], base: str, tmp_path: Path,
) -> None:
    """Observed on the hook's own third kebab firing, live.

    It recalled an entry about knowledge binding because the session had said
    `associative-memory` five times — the name of the branch it was working on, repeated to
    colleagues in every message about where something had been stored. The agent was not thinking
    about that as a topic; it was saying where it put things.

    Derived from `.git/HEAD`, never a list: whatever branch this is, its segments are addresses.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(
        _say(f"записал на ветку research/associative-memory ({n})") for n in range(8)
    ))
    ANSWER.update(_found("Twenty-one patterns carry 60% of all knowledge binding",
                         "proj::knowledge/decision/bbbb2222"))

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/research/associative-memory\n")
    _known_there_too(repo, _project)

    assert _run(session, base, env={"CLAUDE_PROJECT_DIR": str(repo)}) == ""


def test_a_subject_that_merely_resembles_the_branch_still_counts(
    session: tuple[str, str, Path], base: str, tmp_path: Path,
) -> None:
    """Only the branch's own segments are muted — the rule must not swallow a neighbouring name.

    `associative-memory` is the branch; `pattern_bindings` is work. Muting by prefix or by
    substring would take both, and this project's whole subject vocabulary lives one word away
    from its branch names.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"разбираю pattern_bindings ({n})") for n in range(8)))
    ANSWER.update(_found("The rebind reached 8% of entries", "proj::knowledge/decision/cccc3333"))

    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/research/associative-memory\n")
    _known_there_too(repo, _project)

    out = _run(session, base, env={"CLAUDE_PROJECT_DIR": str(repo)})

    assert "[Recall]" in out
    assert "pattern_bindings" in out


def test_below_the_threshold_is_silence(session: tuple[str, str, Path], base: str) -> None:
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(4)))
    ANSWER.update(_found("Should never be reached", "proj::knowledge/decision/xxxx"))

    assert _run(session, base, env={"AI_COUNCIL_RECALL_THRESHOLD": "10"}) == ""


_DECLARES_FAMILIES = re.compile(r"^(?:pub(?:\([a-z]+\))?\s+)?const\s+TAG_FAMILIES\s*:[^=]+=")


def _tag_families() -> tuple[str, ...]:
    """The families the program itself declares (`recall_count.rs`) — enumerated, never restated here.

    Session f2 read the finished hook and objected that the tag list is hand-kept while this
    project's convention forbids depending on a hand-kept registry. They were right about the
    list and pointed one level too shallow: there were TWO lists (what counts as a tag, and what
    is exempt from the length floor), and a family in one but not the other fails SILENTLY — the
    same shape as the bug these tests already caught. The script now names them once; this reads
    that name, so a family added tomorrow is covered the day it is added.
    """
    source = COUNTING.read_text()
    line = next(x for x in source.splitlines() if _DECLARES_FAMILIES.match(x))
    return tuple(x.strip().strip('"') for x in
                 line.split("=", 1)[1].split("[", 1)[1].rsplit("]", 1)[0].split(",")
                 if x.strip())


def test_every_tag_family_the_script_declares_can_actually_fire() -> None:
    """Guards the sync, not one example — the list is only safe while it IS one list."""
    families = _tag_families()

    assert families, "the program declares no tag families at all"

    source = COUNTING.read_text()
    # Matched with the annotation optional (audit AF-172). `TAG_FAMILIES = ` was a
    # literal, and `TAG_FAMILIES: tuple[str, ...] = (…)` — 227 module constants in this
    # repository are written that way — would make this RED on a declaration that is
    # perfectly correct. A gate that fails what is right gets edited until it stops
    # failing anything.
    declarations = [x for x in source.splitlines() if _DECLARES_FAMILIES.match(x)]
    assert len(declarations) == 1, (
        f"the families are declared {len(declarations)} times, not once"
    )

    # Every use must be BUILT from the constant rather than spelled out beside it.
    #
    # This used to be `count('join(TAG_FAMILIES)') + count('for f in TAG_FAMILIES') == 3`
    # — a proxy, and one that breaks when the invariant is HONOURED (audit AF-172): a
    # fourth place deriving the families correctly would have failed it, so the number had
    # to be edited every time the rule was obeyed. It also said nothing about a hand-copied
    # list spelled some other way, which is the thing being forbidden.
    #
    # The property instead: no regex ALTERNATION spells the families out. A copy of the
    # list is only harmful where it acts as one — `(?:adr|am|af|t)` — and looking for
    # that shape rather than for the words keeps prose out of it. The first attempt here
    # flagged two comments that merely gave `am-6`, `af-1`, `t-12` as examples, which is
    # a gate failing what is correct, and those get edited until they stop failing at all.
    lowered = {family.lower() for family in families}
    copies = [
        f"line {number}: {line.strip()[:70]}"
        for number, line in enumerate(source.splitlines(), start=1)
        if "TAG_FAMILIES" not in line
        # A doc comment naming the regex a function ports is prose, not a copy that acts.
        and not line.lstrip().startswith("//")
        for group in [*re.findall(r"\((?:\?:)?([^()]*\|[^()]*)\)", line),
                      *re.findall(r'"[A-Za-z]+"(?:\s*\|\s*"[A-Za-z]+")+', line)]
        if len(parts := [p.strip().strip('"').lower() for p in group.split("|")]) >= 2
        and all(part in lowered for part in parts)
    ]
    assert not copies, (
        "a second hand-kept copy of the family list has reappeared — these alternations "
        "spell the families out instead of joining TAG_FAMILIES:\n  "
        + "\n  ".join(copies)
    )


@pytest.mark.parametrize("family", _tag_families())
def test_a_single_digit_tag_of_any_family_reaches_the_threshold(
    family: str, session: tuple[str, str, Path], base: str,
) -> None:
    """The regression that started this, generalised past the one example that found it.

    `normalise` folds `AM-6.1` and `AM-6.2` into `am-6` so two faces of one phase count together,
    and a flat `len(key) < 5` floor then discarded that key — every single-digit tag was
    unreachable. The first version of this test asserted `"am-6" in out` and would have said
    nothing about the next family.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(
        _say(f"{family}-6.{n % 4} needs another look") for n in range(12)
    ))
    ANSWER.update(_found(f"{family}-6 and what it cost", "proj::knowledge/decision/cccc"))

    out = _run(session, base)

    assert f"{family.lower()}-6" in out, (
        f"{family}-6 is declared as a tag family and cannot reach the threshold"
    )


def test_two_faces_of_one_phase_count_together(
    session: tuple[str, str, Path], base: str,
) -> None:
    """`AM-6.1` and `AM-6.2` are one subject at two depths.

    Counted apart, a phase and the decisions citing it would each sit below the threshold
    forever — the case where recall is most wanted is exactly the one where the agent has been
    circling a subject from several angles.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(
        _say(f"AM-6.{n % 4} needs another look") for n in range(12)
    ))
    ANSWER.update(_found("AM-6 and what it cost", "proj::knowledge/decision/cccc"))

    out = _run(session, base)

    assert "[Recall]" in out
    assert "am-6" in out


# ---------------------------------------------------------------------------
# What the line says
# ---------------------------------------------------------------------------


def test_the_line_says_why_it_arrived_and_how_to_read_it(
    session: tuple[str, str, Path], base: str,
) -> None:
    """The count is the only fact the agent cannot get from the entry itself.

    It is what makes the line about the AGENT rather than about the base — "you have been
    thinking about this" is an observation the reader can check, and it is the difference
    between a recall and an unsolicited advertisement.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(11)))
    ANSWER.update(_found("The provisional layer is not Draft Mode",
                         "proj::knowledge/decision/eaa3a75c"))

    out = _run(session, base)

    assert "11 times in your own reasoning" in out
    assert "The provisional layer is not Draft Mode" in out
    assert 'get_knowledge("knowledge/decision/eaa3a75c")' in out, (
        "the address must be the SHORT fqn every other surface prints — a line that hands the "
        "agent a form its own lookup rejects is worse than no line"
    )


def test_the_confirmation_filter_is_actually_asked_for(
    session: tuple[str, str, Path], base: str,
) -> None:
    """`must_mention` is what gives this hook the right to say nothing.

    A cosine search always returns a top result: "there is nothing about this" is inexpressible
    in it. Unfiltered, `delivery_reach` — a concept about knowledge binding — returned a runbook
    for shipping a release over VPN, matched on the English word "delivery". A surface that
    volunteers must be able to stay quiet, and this parameter is the only reason it can.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(11)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    _run(session, base)

    assert _searches(), "the base was never asked"
    assert "must_mention=provisional_until" in _searches()[0]
    assert "bar=relevance" in _searches()[0], (
        "the RELEVANCE bar, not the duplicate bar — the entry that would have ended a "
        "three-session night scored 0.680 on bge-small, below the 0.70 calibrated for 'is this "
        "the same entry?' and therefore invisible to it"
    )
    assert "min_score" not in _searches()[0], (
        "a cosine sent by the hook is read on no model's scale in particular (ADR-199) — the "
        "gateway refuses it"
    )


def test_it_searches_deeper_than_the_one_entry_it_will_show(
    session: tuple[str, str, Path], base: str,
) -> None:
    """Depth is how far `must_mention` may look, not how much gets shown.

    The endpoint over-fetches `min(limit * 4, 20)` candidates and keeps the ones whose BODY
    contains the term. At `limit=1` that examined four, so an entry sitting at rank six was
    invisible and the hook went quiet. Measured on ten terms this project had actually used:
    five were silent at depth 1 and answered at depth 5, including the two most-used terms of
    the session that built this.

    It costs no precision. The top confirmed result is the same whenever both depths find one,
    so depth converts silence into an answer and can never turn one answer into a worse one.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(11)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    _run(session, base)

    assert _searches(), "the base was never asked"
    assert "limit=5" in _searches()[0], (
        "the search must go deeper than the single entry it renders — at limit=1 only the top "
        "four candidates are ever examined for a body mention"
    )


def test_the_depth_is_configurable_without_editing_the_package(
    session: tuple[str, str, Path], base: str,
) -> None:
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(11)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    _run(session, base, env={"AI_COUNCIL_RECALL_DEPTH": "12"})

    assert "limit=12" in _searches()[0]


def test_a_deeper_search_still_shows_exactly_one_entry_per_term(
    session: tuple[str, str, Path], base: str,
) -> None:
    """The guard that makes depth safe to raise.

    Searching five deep and RENDERING five would turn a one-line nudge into a delivery, competing
    with the conventions that already ride this event inside a channel with a measured eviction
    ceiling. The hook renders `results[0]` and nothing else; this fails if that ever changes.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(11)))
    ANSWER["results"] = [
        {"title": f"Entry number {n}", "fqn": f"proj::knowledge/note/{n:08x}", "score": 0.9 - n / 100}
        for n in range(5)
    ]

    out = _run(session, base)

    assert out.count("[Recall]") == 1
    assert "Entry number 0" in out
    assert "Entry number 1" not in out, "a deeper search must not become a longer delivery"


def test_a_base_with_nothing_to_say_produces_no_line(
    session: tuple[str, str, Path], base: str,
) -> None:
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(11)))
    ANSWER["results"] = []

    assert _run(session, base) == ""
    assert ASKED, "silence must come from the base answering nothing, not from never asking"


def test_at_most_two_terms_in_one_line(session: tuple[str, str, Path], base: str) -> None:
    """A list is a delivery, and a delivery here competes with the conventions already riding
    this event inside a channel with a measured 10.4 KB eviction cliff."""
    _session, _project, transcript = session
    terms = ["provisional_until", "rebind_all_knowledge", "pattern_bindings", "delivery_budget"]
    transcript.write_text("\n".join(
        _say(" ".join(terms)) for _ in range(12)
    ))
    ANSWER.update(_found("Something", "proj::knowledge/note/dddd"))

    out = _run(session, base)

    assert out.count("[Recall]") <= 2


# ---------------------------------------------------------------------------
# Not saying it twice, and not re-reading the file
# ---------------------------------------------------------------------------


def test_a_term_is_shown_once_per_session(session: tuple[str, str, Path], base: str) -> None:
    """Said twice, it is nagging; and the agent has by then either read the entry or decided
    not to, which is its call rather than the hook's."""
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(12)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    assert "[Recall]" in _run(session, base)

    transcript.write_text(transcript.read_text() + "\n" +
                          "\n".join(_say(f"provisional_until still ({n})") for n in range(12)))
    assert _run(session, base) == ""


def _asked_about(term: str) -> bool:
    return any((parse_qs(urlsplit(path).query).get("q") or [""])[0] == term for path in ASKED)


def test_a_term_that_gave_nothing_steps_aside_for_the_next(
    session: tuple[str, str, Path], base: str,
) -> None:
    """Two slots, and a term that yields no line must not hold one for the rest of the session.

    Measured 2026-09-28 on the live hook log: one session ran 96 times in a row on the same two
    terms — both skipped as "session already met", 0 deliveries — and a neighbour ran 306 times
    on a pair the base says nothing about, 612 empty queries. A term entered `shown` only on a
    delivery, so a term that could not be delivered stayed the strongest candidate forever, and
    8 other terms over the threshold never got a turn.

    Here the strongest term names an entry the session has met, the second finds nothing, and
    the third has an entry: after one silent pass, the third must be the one asked about.
    """
    _session, _project, transcript = session
    lines = [_heard("see knowledge/decision/aaaa1111bbbb for the details")]
    lines += [_say(f"provisional_until ({n})") for n in range(12)]
    lines += [_say(f"rebind_all_knowledge ({n})") for n in range(11)]
    lines += [_say(f"pattern_bindings ({n})") for n in range(10)]
    transcript.write_text("\n".join(lines))
    ANSWER_BY_TERM["provisional_until"] = _found("Met already", "proj::knowledge/decision/aaaa1111bbbb")
    ANSWER_BY_TERM["rebind_all_knowledge"] = {"results": []}
    ANSWER_BY_TERM["pattern_bindings"] = _found("Bindings", "proj::knowledge/note/cccc2222dddd")

    assert _run(session, base) == "", "the first pass has nothing to show: one met, one empty"
    assert not _asked_about("pattern_bindings"), "only two slots — the third waits its turn"

    ASKED.clear()
    transcript.write_text(transcript.read_text() + "\n" + _say("moving on to something else"))
    out = _run(session, base)

    assert _asked_about("pattern_bindings"), (
        f"the third term never got a turn — asked instead: {ASKED}"
    )
    assert "pattern_bindings" in out and "cccc2222dddd" in out, out
    assert not _asked_about("rebind_all_knowledge"), (
        "a term the base had nothing on was asked again with nothing new said about it"
    )


def test_a_term_that_stepped_aside_returns_when_it_is_said_again(
    session: tuple[str, str, Path], base: str,
) -> None:
    """Stepping aside is not being forgotten: another threshold of uses asks again, because the
    base may have been written to meanwhile, and so does the end of the meeting window."""
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"rebind_all_knowledge ({n})") for n in range(6)))
    ANSWER_BY_TERM["rebind_all_knowledge"] = {"results": []}
    assert _run(session, base) == ""
    assert _asked_about("rebind_all_knowledge")

    ASKED.clear()
    transcript.write_text(transcript.read_text() + "\n" + _say("something unrelated"))
    _run(session, base)
    assert not _asked_about("rebind_all_knowledge"), "tried and silent: it must wait"

    ASKED.clear()
    transcript.write_text(transcript.read_text() + "\n" +
                          "\n".join(_say(f"rebind_all_knowledge again ({n})") for n in range(5)))
    _run(session, base)
    assert _asked_about("rebind_all_knowledge"), "said another threshold of times: ask again"

    ASKED.clear()
    transcript.write_text(transcript.read_text() + "\n" +
                          "\n".join(_say(f"unrelated turn ({n})") for n in range(3)))
    _run(session, base, env={"RECALL_MET_WINDOW": "2"})
    assert _asked_about("rebind_all_knowledge"), "the window ended: the term may be asked again"


def test_the_second_pass_reads_only_what_is_new(
    session: tuple[str, str, Path], base: str,
) -> None:
    """Incremental by byte offset, because these transcripts reach tens of megabytes.

    Verified by counting rather than by timing: if the offset were ignored, the first block's
    uses would be counted twice and the term would cross the threshold on words the agent said
    only nine times.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(9)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    assert _run(session, base, env={"AI_COUNCIL_RECALL_THRESHOLD": "10"}) == ""

    transcript.write_text(transcript.read_text() + "\n" + _say("one more provisional_until"))
    out = _run(session, base, env={"AI_COUNCIL_RECALL_THRESHOLD": "10"})

    assert "10 times in your own reasoning" in out, (
        "9 + 1 = 10; anything else means the first block was counted twice or dropped"
    )


def test_an_unchanged_transcript_is_skipped_before_any_work(
    session: tuple[str, str, Path], base: str,
) -> None:
    """28 % of tool calls follow another tool call, so more than a quarter of invocations have
    nothing new to read. The skip is a `stat` and a shell read with NO process at all — an
    earlier version spent a `python3` to save a `python3` and saved nothing."""
    session_id, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(12)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    _run(session, base)
    asked_after_first = len(ASKED)

    counts = next(_state_dir(session_id).glob("recall-counts-*"))
    counts.write_text("{}")  # would force a re-read if the skip did not fire first

    _run(session, base)

    assert len(ASKED) == asked_after_first, "the skip did not fire on an unchanged transcript"
    assert counts.read_text() == "{}", "the skipped run rewrote state it never read"


def test_a_restart_does_not_count_the_same_words_twice(
    session: tuple[str, str, Path], base: str,
) -> None:
    """The tally belongs to the bytes already read, so a reread must not land on top of it.

    Found in the wild by session a4 — not by any test here — comparing the hook's own state file
    against the same algorithm run independently over the same transcript. Early terms were
    inflated up to 3x while anything first spoken late agreed exactly, because early terms fall
    inside more rereads. The effect is worse than a wrong number: it lowers the effective
    threshold, and lowers it most for the terms that have been around longest, so the hook spoke
    at a threshold of 3 while its configuration said 5.

    Nine uses is below the threshold. If a restart re-counted them on top of the stored tally the
    term would reach eighteen and fire, which is exactly what was happening live.
    """
    _session, _project, transcript = session
    nine = "\n".join(_say(f"provisional_until ({n})") for n in range(9))
    transcript.write_text(nine)
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    assert _run(session, base, env={"AI_COUNCIL_RECALL_THRESHOLD": "10"}) == ""

    # A transcript replaced under the same path, shorter. The hook must reread from zero — and
    # the nine uses it already tallied must not be added to the six it is about to read.
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(6)))

    assert _run(session, base, env={"AI_COUNCIL_RECALL_THRESHOLD": "10"}) == "", (
        "six uses after a restart must stay six — a tally carried across the reread turns them "
        "into fifteen and fires below the configured threshold"
    )


def test_a_replaced_transcript_starts_over(session: tuple[str, str, Path], base: str) -> None:
    """A file replaced under the same path must not be read from the old offset.

    A byte offset that survives into a file whose bytes have moved lands mid-record, `json.loads`
    raises, and the hook goes quiet forever without anyone learning it stopped working. The size
    and the 64-byte anchor are what catch it. Compaction is NOT this case — the client appends a
    boundary (`test_a_compaction_starts_a_new_tally`); this guards a replaced file.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(12)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    _run(session, base)

    # The replacement: much shorter, and mentioning a DIFFERENT subject enough to fire.
    transcript.write_text("\n".join(_say(f"rebind_all_knowledge ({n})") for n in range(12)))
    ANSWER.update(_found("The rebind reached 8% of entries", "proj::knowledge/note/bbbb"))

    out = _run(session, base)

    assert "rebind_all_knowledge" in out, (
        "after a replacement the hook must read from the top; a stale offset would have it seek "
        "past the whole new file and go silent for the rest of the session"
    )


# ---------------------------------------------------------------------------
# A compaction ends the window the agent can see
# ---------------------------------------------------------------------------


def test_a_compaction_starts_a_new_tally(session: tuple[str, str, Path], base: str) -> None:
    """"You have used X N times" is a claim about what the agent can see, and after a compaction
    it sees the summary, not its earlier words.

    The hook believed compaction REWRITES the transcript. Measured 2026-10-14 on a 418 MB session
    with 47 compactions: the client appends a `compact_boundary` record and the file only grows,
    so none of the resets fired. Of 252 recalls, 241 named a count the current window did not
    hold and 183 a term the agent had not used in it at all — one quoted 13 uses, all of them
    fifteen days and 45 compactions earlier.

    Four uses before the boundary, three after: below the threshold of five. A tally carried
    across the boundary makes it seven and fires. Read in two passes, because the hook reads
    incrementally and the boundary arrives in bytes the previous pass never saw.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(4)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))
    assert _run(session, base) == ""

    transcript.write_text(
        transcript.read_text() + "\n"
        + _compacted("We worked on provisional_until " * 8) + "\n"
        + "\n".join(_say(f"provisional_until now ({n})") for n in range(3)),
    )

    assert _run(session, base) == "", (
        "the four uses before the compaction were counted into the new window — the agent "
        "cannot see them, so the line would name a count it cannot check"
    )
    assert ASKED == [], "three uses in the window is below the threshold: the base is not asked"


def test_a_term_shown_before_a_compaction_may_be_recalled_after_it(
    session: tuple[str, str, Path], base: str,
) -> None:
    """Shown once per WINDOW, not per session: the line it was shown in is compacted away with the
    rest, so "said twice is nagging" no longer holds once the agent cannot see the first time."""
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(6)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))
    assert "[Recall]" in _run(session, base)

    transcript.write_text(
        transcript.read_text() + "\n" + _compacted("summary") + "\n"
        + "\n".join(_say(f"provisional_until again ({n})") for n in range(6)),
    )
    out = _run(session, base)

    assert "[Recall]" in out and "6 times" in out, (
        f"a term shown in a window the agent no longer holds stayed silenced: {out!r}"
    )


def test_an_entry_met_before_a_compaction_is_not_met_after_it(
    session: tuple[str, str, Path], base: str,
) -> None:
    """An entry read before the compaction is not in the agent's context after it, so it is a
    recollection again — unless the summary itself names it, which puts it back in view."""
    _session, _project, transcript = session
    lines = [_heard("read knowledge/decision/aaaa1111bbbb in full")]
    lines += [_say(f"provisional_until ({n})") for n in range(2)]
    lines += [_compacted("summary that names no entry")]
    lines += [_say(f"provisional_until again ({n})") for n in range(6)]
    transcript.write_text("\n".join(lines))
    ANSWER.update(_found("Met before the compaction", "proj::knowledge/decision/aaaa1111bbbb"))

    out = _run(session, base)

    assert "aaaa1111bbbb" in out, (
        f"an entry met in a compacted-away window still suppressed the recall: {out!r}"
    )

    # Control: the summary names the entry, so it IS in view and stays a repetition.
    ASKED.clear()
    other = (session[0], session[1], transcript.with_name("other.jsonl"))
    lines[-7] = _compacted("we read knowledge/decision/aaaa1111bbbb earlier")
    other[2].write_text("\n".join(lines))
    shutil.rmtree(_state_dir(session[0]), ignore_errors=True)
    assert _run(other, base) == "", "an entry the summary names is in view: not a recollection"


# ---------------------------------------------------------------------------
# Being switchable off, and failing open
# ---------------------------------------------------------------------------


def test_it_can_be_switched_off_without_editing_the_package(
    session: tuple[str, str, Path], base: str,
) -> None:
    """Anything that can talk into every turn must have an off switch reachable by env var —
    the config file is shared between projects, the env var reaches one subprocess."""
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(12)))
    ANSWER.update(_found("The provisional layer", "proj::knowledge/decision/eaa3a75c"))

    assert _run(session, base, env={"AI_COUNCIL_RECALL_ENABLED": "false"}) == ""
    assert ASKED == []


def test_an_unreachable_base_is_silent_not_fatal(
    session: tuple[str, str, Path],
) -> None:
    """Fail open, on a `PreToolUse` hook, is not a preference.

    A non-zero exit here BLOCKS the agent's tool call. Every way of not knowing — no base, no
    token, a 5xx, an unparseable transcript — has to end in silence and exit 0.
    """
    _session, _project, transcript = session
    transcript.write_text("\n".join(_say(f"provisional_until ({n})") for n in range(12)))

    # Port 1 is reserved and nothing listens on it; `_run` asserts the exit code itself.
    assert _run(session, "http://127.0.0.1:1") == ""


def test_a_corrupt_transcript_is_silent_not_fatal(
    session: tuple[str, str, Path], base: str,
) -> None:
    _session, _project, transcript = session
    transcript.write_text("not json\n{\"half\": \n\x00\x00\n")

    assert _run(session, base) == ""


def test_a_missing_transcript_is_silent_not_fatal(
    session: tuple[str, str, Path], base: str,
) -> None:
    """The normal state of a session's first tool call, not an error."""
    assert _run(session, base) == ""


# ---------------------------------------------------------------------------
# The horizon has to survive a run
# ---------------------------------------------------------------------------
# `met` records "the agent has already been handed this entry", and the window exists so the
# suppression EXPIRES — a long session loses what it met, and permanent suppression would
# silence the mechanism exactly in the case it exists for. The hook's own comment says so.
#
# But the scale was per-RUN. `fresh` restarted at 0 on every invocation while `met` kept values
# written by an earlier one, and an incremental pass reads only the new bytes — so the current
# `fresh` is a handful while a value left by the first pass, which walks the whole transcript,
# is in the thousands:
#
#     fresh - v  ==  6 - 3140  ==  -3134  <=  50      ->  "recently met", for ever
#
# Hypothesis from a peer reading the file; confirmed by reading the code and pinned here.


def _turn(n: int) -> str:
    return _say(f"turn number {n} about the placement mechanism")


def test_a_meeting_recorded_by_an_earlier_run_still_expires(
    session: tuple[str, str, Path], base: str,
) -> None:
    """The discriminating input: the meeting and its expiry straddle a run boundary.

    Run 1 ends with the entry just INSIDE the window, so it is legitimately carried over. The
    turns that push it out then arrive in run 2 — where the old code compared a fresh base of
    ~55 against a value of ~58 from the first run, got a NEGATIVE distance, and called it
    recent for ever.
    """
    _, _, transcript = session
    fqn = "knowledge/decision/aaaaaa11bbbb22cc33dd44ee55ff6677"

    # Run 1: 60 of the agent's own turns, with the meeting near the end.
    lines = [_turn(n) for n in range(58)]
    lines.append(_heard(f"here is an entry: {fqn}"))
    lines += [_turn(n) for n in range(58, 60)]
    transcript.write_text("\n".join(lines) + "\n", encoding="utf-8")
    _run(session, base)

    met_file = _state_dir(session[0]) / f"recall-met-{os.environ.get('AI_COUNCIL_PROJECT_ID', '')}"
    carried = [p for p in _state_dir(session[0]).glob("recall-met-*")]
    assert carried, "the hook wrote no met file at all — the input never reached the mechanism"
    met_file = carried[0]
    # Read tolerantly, so what fails is the EXPIRY rather than the file's shape — the shape is
    # a consequence of the fix and gets its own assertion at the end.
    first = json.loads(met_file.read_text(encoding="utf-8"))
    assert fqn in first.get("met", first), "run 1 dropped a meeting still inside the window"

    # Run 2: 55 more turns. True distance is now (60 + 55) - 58 = 57 > 50 — expired.
    with transcript.open("a", encoding="utf-8") as handle:
        for n in range(60, 115):
            handle.write(_turn(n) + "\n")
    _run(session, base)

    second = json.loads(met_file.read_text(encoding="utf-8"))
    assert fqn not in second.get("met", second), (
        "a meeting 57 turns old is still suppressing — the horizon does not expire across runs, "
        "which is the permanent suppression the window exists to prevent"
    )
    assert "turns" in second, (
        "the total must be persisted with the values that use it, or the next run has no scale "
        f"to compare them on: {second}"
    )


def test_a_legacy_met_file_is_dropped_rather_than_reinterpreted(
    session: tuple[str, str, Path], base: str,
) -> None:
    """Its values sit on a base nobody can recover.

    Dropping un-suppresses and reinterpreting could suppress for ever, so of the two directions
    only one cannot silence the mechanism.
    """
    _, _, transcript = session
    transcript.write_text(_turn(1) + "\n", encoding="utf-8")
    state = _state_dir(session[0])
    state.mkdir(parents=True, exist_ok=True)
    legacy = state / "recall-met-legacy-probe"
    _run(session, base)  # let the hook create its real met file, then overwrite it flat

    files = [p for p in state.glob("recall-met-*") if p != legacy]
    assert files
    files[0].write_text(json.dumps({"knowledge/note/deadbeefdeadbeef": 3140}), encoding="utf-8")

    with transcript.open("a", encoding="utf-8") as handle:
        handle.write(_turn(2) + "\n")
    _run(session, base)

    after = json.loads(files[0].read_text(encoding="utf-8"))
    assert after.get("met") == {}, f"a flat legacy file was carried on an unknown base: {after}"
