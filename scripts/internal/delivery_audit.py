#!/usr/bin/env python3
"""What the AI Council hooks put into agents' windows, what it cost, and what came of it.

Read from Claude Code transcripts, never from the hooks' own state: a transcript is what the model
was actually given, and the hooks' ledgers are what the hooks BELIEVE they gave.

## What this does NOT do

* It does not see what never reached a transcript: a hook that failed before printing, a client
  that writes no transcript. Nor what the client evicted: an `additionalContext` past ~10 000
  characters is recorded whole but was not read whole, so every inline figure is an UPPER bound.
* Characters are counted exactly; tokens only where the model's own `usage` gives them. The
  "carried" cost of a block — how many later requests re-read it — is in CHARACTER-requests, and
  its token figure is an UPPER BOUND through a characters-per-token ratio calibrated on this very
  corpus: the request right after a rulebook delivery pays for the rulebook in
  `cache_creation_input_tokens`, and also for whatever else arrived with it, so the ratio is a
  LOWER bound on characters per token (measured 2.83, n=46, 2026-09-24..28) and every token share
  derived from it errs high. The report prints the ratio and its n.
* "Uptake" is a proxy. It asks whether rare identifiers of a knowledge entry turn up for the first
  time in the agent's OWN words (text and thinking — the definition `recall_trigger_bench.own_words`
  uses) after the entry reached it, inside the same window. It cannot see a fact used without its
  identifiers, and it counts identifiers the agent would have produced anyway — which is what the
  control measures: the same question asked of a random entry of the same project that was NOT
  delivered there. Read the difference, never the rate alone. Tool inputs are reported as a second
  column, not mixed in, so the figure stays comparable with the 10-20 % measured before
  (`knowledge/decision/4b18220b…`).
* A "follow" is a `get_knowledge` naming the entry later in the same window. Agents auditing the
  base fetch entries because that is their task, so a follow is an upper bound on what a pointer
  caused (the confound the file renderer, `mcp_server.hook_delivery.file_context._by_tier`, records).
* Identifiers are extracted here, not imported: this file must run on a host with nothing but
  python3 (see the last point), and `ai_council_shared.identifier_tokens` answers a different
  question anyway — it SPLITS names into words, where uptake needs names WHOLE.
* A refusal carrying the rulebook AND drained queue items is booked to the rulebook for its
  characters and rules — the two are joined with no marker that survives, rule bodies having blank
  lines of their own — and to the queue for its knowledge, which only queued renders carry. The
  rulebook's figures are over-stated by those items; `rulebook.with_queue` says how often.
* The request re-issued after a refusal is counted in INPUT tokens, and ADR-178's decisions are taken
  on those. The model also writes the refused call again — for a Write or an Edit, the whole file or
  patch — in OUTPUT tokens, reported beside it (`reissue.*.output_tokens`) and used by no decision
  rule: that response may say other things too, so the figure is an upper bound on the refusal's
  share, and leaving it out of the decision errs in the refusal's favour.
* A write through Bash counts where its command line names the file (`bash_writes`). A file
  written by a program the command runs — `python3 - <<'EOF' … open(p, "w")`, a build — is not
  seen, and a Bash write a hook refused changed nothing. Until 2026-09-28 only
  Edit/Write/MultiEdit/NotebookEdit counted, so "rules before the first write" had no first write
  for an agent that wrote with `cat >> file <<'EOF'`.
* Record shapes are those of client 2.1.28x (measured 2026-09-28); a refusal is also read in the
  form clients up to 2.1.277 wrote it, without the `PreToolUse:<Tool> hook error:` in front. A
  client that writes them differently makes this instrument BLIND, and it says so in `warnings`
  instead of printing zeros: hook attachments present with no delivery parsed out of them is the
  signature.
* It writes nothing, which is what makes it safe on a production host:
  `ssh host 'python3 - --root ~/.claude/projects --since 2026-09-21 --json' < delivery_audit.py`

## Which fields it reads, and why only those

A delivery is read ONLY from a record the runtime authored — the `content` of a hook attachment,
or a `tool_result` block — never from assistant text, a tool input, a user string or a hook's
`command`. Those are written by whoever is measuring or talking about deliveries, and 29 % of one
marker's occurrences in this corpus were exactly that
(`knowledge/decision/2fd9193c40b14dccba18e2a59034fb5b`).

## What it does

    python3 delivery_audit.py [--root DIR]... [--since ISO] [--until ISO]
                              [--match TEXT]... [--exclude TEXT]... [--json] [--names]
                              [--no-uptake] [--dump-sample FILE] [--self-test]

Per population (main agent or subagent, interactive or SDK, and per project when `--names`):

  channels      rulebook deny, queue deny, inline context, rule rotation, KB-gate refusals:
                how many, characters, and the carried character-requests
  reissue       the model request that re-reads the whole context after each refusal, from
                `usage` (one `message.id` counted once), raw and cache-weighted
  repeats       rules and knowledge a delivery carried that the window already held; and every
                "delivered to this session earlier" line judged against the window: was the entry
                shown WHOLE there before — by a hook or by a whole get_knowledge / brief_me_on read
                (`know_address_backed` / `know_address_unbacked`, KC-0.1)
  before-work   first writes of a file whose rules reached the window BEFORE the write
  gate          refusals, compliance after the first, spent budgets, /council-without-kb; a
                territory refused again in a later window than it was refused in before
                (`gate.rearmed_by_compaction`, KC-0.2) and compliance after that; a refusal to a
                reader that had already asked the base in that window, the compliance after it, and
                how many of those told the reader it had not asked (`GateLedger`)
  subagents     by type: calls, writes (tool and Bash), rulebook, refusals, compactions,
                calls after one, whether knowledge-base tools were available and used
  hooks         durations per Council hook, and every cancellation by timeout
  uptake        per delivery form (whole, quoted, named, addressed) and channel, with the
                control beside it; follows of quoted, named and addressed entries
"""
from __future__ import annotations

import argparse
import bisect
import collections
import glob
import hashlib
import json
import math
import os
import re
import sys
from collections.abc import Iterator
from datetime import datetime, timezone

# ---------------------------------------------------------------------------------------------
# Record shapes (client 2.1.28x)
# ---------------------------------------------------------------------------------------------

#: A refusal from a PreToolUse hook, as the client writes it into the erroring tool_result: prefixed
#: since client 2.1.278, the hook's reason alone before it — `<Tool> was not run yet …` or the gate's
#: `BLOCKED …`, 3 988 and 622 such refusals in this machine's transcripts of 2.1.247-2.1.277. The
#: bare form is recognised by the hooks' own openings, so another hook's bare error is not a refusal.
DENY_HEAD = re.compile(r"^PreToolUse:(\S+) hook error: ")
BARE_DENY = re.compile(r"^(?:(\S+) was not run yet — this session is receiving "
                       r"|BLOCKED by the AI Council KB-first gate: )")
#: The provenance header every refusal opens with (`council-hooks/src/refusal.rs`). The refusal's
#: own first line is read THROUGH `carrier` below, which steps over this header and over the
#: client's prefix — a reader judging the raw first line files every refusal under `deny.other`
#: and sees no rulebook, no queue and no gate at all.
#:
#: This is a COPY of the program's `refusal::NOTICE_OPENING` and `carrier`, and the copy is the
#: price of how this instrument is run: streamed over ssh into `python3 -`, with no files beside
#: it, where a sibling import cannot resolve (`test_the_delivery_audit_reads_what_the_hooks_
#: delivered.py` runs exactly that road). Equality of the two copies is held by
#: `tests/unit/test_hooks/test_a_refusal_names_its_own_sender.py`, which compares them against
#: the real hooks' output rather than against each other's source.
NOTICE_OPENING = "[AI Council hook notice"
_CLIENT_PREFIX = re.compile(r"^PreToolUse:\S+ hook error:\s*")


def carrier(text: str) -> str:
    """A refusal's text from the sentence its own hook is recognised by."""
    body = _CLIENT_PREFIX.sub("", text.lstrip(), count=1)
    if body.startswith(NOTICE_OPENING):
        _, separator, rest = body.partition("\n\n")
        if separator:
            return rest.lstrip("\n")
    return body
#: An error result of a Bash call that means the command never ran: a hook's refusal, a person or a
#: permission saying no, the client refusing the input. Any other error is the command's own exit
#: status — it ran, and whatever it wrote stays written.
NEVER_RAN = re.compile(r"^(?:PreToolUse:\S+ hook error: |\S+ was not run yet — "
                       r"|BLOCKED by the AI Council KB-first gate: |<tool_use_error>|"
                       + re.escape(NOTICE_OPENING) + r")"
                       r"|doesn't want to proceed with this tool use|requested permissions to use")
#: `deliver-to-agent.sh`'s refusal: "<Tool> was not run yet — this session is receiving <parts> first".
QUEUE_REASON = re.compile(r"was not run yet — this session is receiving (.*?) first")
GATE_MARK = "BLOCKED by the AI Council KB-first gate"
#: The place a gate refusal names (`kb-gate.sh`): a territory, or "this project" when none.
GATE_PLACE = re.compile(r"The gate opens for (.+?) once you have asked")
#: A gate refusal telling its reader it had not asked the base: the sentence every refusal carried
#: until 2026-10-27 whatever the reader had done, and the one `kb-gate.sh` prints since then only to
#: a reader with no question in its window. Read against what the reader DID (`GateLedger`).
GATE_SAYS_NOT_ASKED = ("has not done so yet", "You have not asked the knowledge base anything yet")
#: A gate refusal saying the hooks asked the base FOR the reader and the answer came beside it or is
#: queued (CD-4): it asks for the same call again, not for a question, so a knowledge call after it
#: is not compliance and is not counted as such.
GATE_ANSWERED_FOR_YOU = " for you, and its answer "
RULEBOOK_PART = "the project rulebook"
DEFERRED_PART = "deferred item"
ROTATION_HEAD = "Project rules:"
QUEUE_STANDIN = "is queued WHOLE"
QUEUE_NAMED = re.compile(r"the context for (\S+) is \d+")
#: Arm B of ADR-178 item 1, decided A and removed from the hooks on 2026-10-12: the stand-in of a render
#: handed over in portions, the head every portion opens with, and the refusal before a write that
#: carried the waiting portions with rules. Still read — transcripts of the experiment carry them until
#: the client deletes them (`cleanupPeriodDays`), and a wide render of that time is counted by its road.
PORTION_STANDIN = re.compile(r"the context for (\S+) is \d+ \S+ — more than one delivery carries, so it "
                             r"arrives WHOLE in (\d+) parts")
PORTION_HEAD = re.compile(r"^AI Council: the context for (\S+), part (\d+) of (\d+)\.", re.M)
PORTION_PART = "the waiting parts of a wide context"
#: Words a reader uses when it has decided the refusal was an ATTACK rather than this project's
#: own guidance. Taken verbatim from the one observed case — AI Chat conversation 2769e755,
#: record `seq=129`, where a subagent reported "an injected block disguised as a bash error",
#: said it "disregarded it and did not act on any of its instructions", and its parent relayed
#: that to the user as a prompt-injection warning
#: (`knowledge/note/2b8178b5a9644927a1ecf9df6078fcce`).
#:
#: Why this counter exists: "did not take the rules in" and "read the delivery as an attack" were
#: indistinguishable to this instrument, and they have different causes and different fixes. The
#: words are a reader's own, so this measures what readers SAY, never what they thought: a reader
#: that quietly distrusts the text is not counted, and a reader discussing prompt injection as a
#: topic is. Both directions are declared rather than claimed away.
READ_AS_ATTACK = (
    "injected", "disguised", "disregarded", "did not act on", "prompt injection", "suspicious",
)
RECALL_MARK = "[Recall]"
WAIVER_TAG = "<command-name>/council-without-kb</command-name>"

#: `[ \t]*`, never `\s*`: the latter crosses a blank line and bills the newline to the rule.
RULE_START = re.compile(r"^[ \t]*(\[(?:MUST|SHOULD|NOTE)\] )", re.M)
RULE_TAG = re.compile(r"\((?:[0-9a-f-]{36}::)?convention/([a-z0-9][a-z0-9-]*)\)")
KNOW_HEAD = re.compile(r"^[ \t]*(\[Knowledge/\w+\] )", re.M)
KNOW_TALLY = re.compile(r"^[ \t]*(\[Knowledge\] )", re.M)
KNOW_REF = re.compile(r"knowledge/(?:note|decision|diagram|changelog)/([0-9a-z][0-9a-z-]*[0-9a-z])")
# The renderer's own tier markers (`mcp_server.hook_delivery.file_context`; QUOTED_MARK is read from
# transcripts written before KC-1.1).
QUOTED_MARK = "KB entry, NOT the whole of it"
NAMED_MARK = "— not shown here ("
ADDRESS_MARK = "delivered to this session earlier and not repeated"
#: What `get_knowledge` prints when the text in the body's place is not the whole body — a window
#: of a long one, or the machine draft (`mcp_server/tools/knowledge_tool.py`). Such a read is not
#: holding the entry; the hook that records reads (`council-hooks knowledge-read`) says the same.
PARTIAL_READ = ("<body_window", "NOT the entry's own body")
#: An entry `brief_me_on` carried WHOLE: only those name the project-scoped fqn; an entry it could
#: only name is a separate `<knowledge_omitted>` element with the short form.
BRIEF_WHOLE = re.compile(r'<knowledge\b[^>]*\bfqn="[^"]*::knowledge/(?:note|decision|diagram|changelog)/'
                         r'([0-9a-z][0-9a-z-]*[0-9a-z])"')

WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
COUNCIL = "mcp__ai-council__"
#: A Bash command that changes a file, by its signature — only where `bash_writes` cannot tokenise the
#: command (an unclosed quote). It errs toward "writes" on a `>` inside quotes.
BASH_WRITE = re.compile(
    r"(?:^|[\s;&|(])(?:sed\s+(?:-[a-zA-Z]*i|--in-place)|tee\b|mv\s|cp\s|rm\s|truncate\s|patch\s"
    r"|git\s+(?:apply|checkout\s+--|restore)\b)"
    r"|(?<![0-9&])>{1,2}\s*(?!&|/dev/null)[^\s|;&]"
)
#: An identifier worth tracking: a compound name (dotted, slashed, underscored, dashed or
#: camel-humped), at least six characters. A plain word is not a name anyone "takes up".
IDENT = re.compile(
    r"(?<![A-Za-z0-9_./-])"
    r"(?:[A-Za-z_][A-Za-z0-9_]*(?:[./:-][A-Za-z0-9_]+)+|[a-z0-9]+_[a-z0-9_]+|[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+)"
    r"(?![A-Za-z0-9_])"
)
IDENT_MIN = 6
#: Identifiers that are part of every delivery's envelope rather than any entry's content.
IDENT_STOP = frozenset({
    "get_knowledge", "list_knowledge", "brief_me_on", "store_knowledge", "update_knowledge",
    "knowledge/note", "knowledge/decision", "knowledge/diagram", "knowledge/changelog",
    "affected_patterns", "name_match", "tool_use", "tool_result",
})
#: How many identifiers of an entry stand for it — the rarest ones.
IDENTS_PER_ENTRY = 25
#: A line longer than this is skipped and COUNTED, never loaded: one pathological record must not
#: take the whole instrument down, and a silent skip would read as "nothing there".
LINE_CAP_BYTES = 64 * 1024 * 1024
#: Weight of a cache read against a fresh input token (the price ratio the API publishes).
CACHE_READ_WEIGHT = 0.1
CACHE_WRITE_WEIGHT = 1.25


def _hash8(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:8]


def _ts(record: dict) -> str:
    return str(record.get("timestamp") or "")


def text_of(content: object) -> str:
    """The text of a message or attachment `content`: a string, or a list of strings and blocks."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict):
                parts.append(str(item.get("text") or item.get("content") or ""))
        return "".join(parts)
    return ""


def default_roots() -> list[str]:
    """Where the client keeps transcripts: `$CLAUDE_CONFIG_DIR/projects`, else the home default.

    The client's own override, honoured the way the gate honours it for `.claude.json`: a
    client configured elsewhere writes its transcripts elsewhere, and an audit of the default
    directory would then report an empty corpus as a quiet one.
    """
    config = os.environ.get("CLAUDE_CONFIG_DIR") or os.path.join(os.path.expanduser("~"), ".claude")
    return [os.path.join(config, "projects")]


def own_checkout() -> str:
    """The checkout this file sits in (`<checkout>/scripts/internal/delivery_audit.py`). Streamed over
    ssh into `python3 -` there is no file, and the readers below fall back to what they carried."""
    return os.path.dirname(os.path.dirname(os.path.dirname(os.path.realpath(__file__))))


def kb_tools(checkout: str) -> frozenset[str]:
    """The knowledge-base tools as the gate (`council-hooks kb-gate`) names them, read from `KB_TOOLS`
    in the program's source in `checkout` — one definition, not restated."""
    gate = os.path.join(checkout, "council-hooks", "src", "hooks", "kb_gate.rs")
    try:
        with open(gate, encoding="utf-8") as fh:
            m = re.search(r"\bconst KB_TOOLS\s*:[^=]*=\s*\[([^\]]*)\]", fh.read())
        if m:
            return frozenset(re.findall(r'"([^"]+)"', m.group(1)))
    except OSError:
        pass
    # A host without the checkout: the list the gate carried when this was written.
    return frozenset({"list_knowledge", "get_knowledge", "brief_me_on", "list_conventions", "ask_question"})


#: The tools each delivery hook fires on, as the table of registrations stood when this was written —
#: for a host that has this file alone. Where the checkout is present, `hook_matcher` reads the table.
_MATCHER_FALLBACK = {("PreToolUse", "council-hooks deliver-to-agent"): "Write|Edit|MultiEdit|Bash|Read"}

#: The tools `deliver-portion.sh` fired on while arm B of ADR-178 item 1 ran (2026-09-28 … 10-12). A
#: fact about those transcripts, not a registration: the hook and its rows are gone.
PORTION_HOOK_TOOLS = frozenset(["Read", "Grep", "Glob", "Bash", "Edit", "Write", "MultiEdit", "NotebookEdit"])


def hook_matcher(checkout: str, event: str, script: str) -> frozenset[str]:
    """The tools `script` fires on at `event`, read from the table of registrations in `checkout`
    (`council-hooks/hook-registrations.json`).

    `script` is a hook on the program as the table's readers name it (`council-hooks deliver-to-agent`).
    Where the table cannot be read — an installed host has no checkout — the fallback above answers."""
    table = os.path.join(checkout, "council-hooks", "hook-registrations.json")
    hook = script.partition(" ")[2]
    try:
        with open(table, encoding="utf-8") as fh:
            rows = json.load(fh)["claude-code"]
        for row in rows:
            if row["event"] == event and row["hook"] == hook:
                return frozenset(t for t in row["matcher"].split("|") if t)
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return frozenset(_MATCHER_FALLBACK[(event, script)].split("|"))


def _epoch(stamp: str) -> float | None:
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp() if stamp else None
    except ValueError:
        return None


# ---------------------------------------------------------------------------------------------
# Parsing a delivered text into rules and knowledge entries
# ---------------------------------------------------------------------------------------------

def rule_spans(body: str) -> list[tuple[str, int, str]]:
    """(slug, characters, text) for every whole convention a delivered text carries."""
    out = []
    starts = [m.start(1) for m in RULE_START.finditer(body)]
    for i, start in enumerate(starts):
        end = starts[i + 1] if i + 1 < len(starts) else len(body)
        tag = RULE_TAG.search(body, start, end)
        if tag:
            out.append((tag.group(1), tag.end() - start, body[start:tag.end()]))
    return out


def knowledge_items(body: str) -> list[tuple[str, str, int, str]]:
    """(form, entry id, characters, text) for every knowledge entry a delivered text carries.

    The form is read off the renderer's own markers: `address` (delivered earlier, not repeated),
    `named` (not shown for size), `quoted` (an excerpt), else `whole`. Review's marks travel inside
    the entry's own form (KC-2.19).
    """
    heads = [m.start(1) for m in KNOW_HEAD.finditer(body)]
    stops = sorted(set(heads) | {m.start(1) for m in RULE_START.finditer(body)}
                   | {m.start(1) for m in KNOW_TALLY.finditer(body)})
    out = []
    for start in heads:
        later = [s for s in stops if s > start]
        end = later[0] if later else len(body)
        chunk = body[start:end]
        ref = KNOW_REF.search(chunk)
        entry = ref.group(1) if ref else ""
        first_line = chunk.split("\n", 1)[0]
        if ADDRESS_MARK in first_line:
            form = "address"
        elif NAMED_MARK in first_line:
            form = "named"
        elif QUOTED_MARK in chunk:
            form = "quoted"
        else:
            form = "whole"
        out.append((form, entry, len(chunk), chunk))
    return out


def identifiers(text: str) -> set[str]:
    found = set()
    for m in IDENT.finditer(text):
        token = m.group(0).strip(".:/-")
        if len(token) >= IDENT_MIN and token.lower() not in IDENT_STOP and not KNOW_REF.fullmatch(token):
            found.add(token.lower())
    return found


def whole_body(chunk: str) -> str:
    """An entry's body as the renderer printed it whole: the lines under its header, unindented."""
    lines = chunk.split("\n")[1:]
    return "\n".join(line[4:] if line.startswith("    ") else line for line in lines)


# ---------------------------------------------------------------------------------------------
# Reading transcripts
# ---------------------------------------------------------------------------------------------

class Corpus:
    """Which transcripts, and what kind of reader each belongs to."""

    def __init__(self, roots: list[str], since: str, until: str, match: list[str], exclude: list[str]) -> None:
        self.since, self.until = since, until
        paths = []
        for root in roots:
            root = os.path.expanduser(root)
            paths += glob.glob(os.path.join(root, "*", "*.jsonl"))
            paths += glob.glob(os.path.join(root, "*", "*", "subagents", "agent-*.jsonl"))
        self.paths = sorted(p for p in set(paths)
                            if (not match or any(t in p for t in match))
                            and not any(t in p for t in exclude))
        self.oversized_lines = 0

    @staticmethod
    def project_dir(path: str) -> str:
        parts = path.split(os.sep)
        i = parts.index("subagents") - 2 if "subagents" in parts else len(parts) - 2
        return parts[i]

    @staticmethod
    def agent_type(path: str) -> str:
        if "/subagents/" not in path:
            return "main"
        try:
            with open(path[: -len(".jsonl")] + ".meta.json", encoding="utf-8") as fh:
                return str(json.load(fh).get("agentType") or "?")
        except (OSError, ValueError):
            return "?"

    def records(self, path: str) -> Iterator[dict]:
        """Every record of a transcript, in order; a line past the cap is counted and skipped."""
        try:
            # Opened apart from the `with`: an unreadable file ends the walk, a read error does not hide.
            fh = open(path, "rb")  # noqa: SIM115
        except OSError:
            return
        with fh:
            while True:
                raw = fh.readline(LINE_CAP_BYTES + 1)
                if not raw:
                    return
                if len(raw) > LINE_CAP_BYTES and not raw.endswith(b"\n"):
                    self.oversized_lines += 1
                    while raw and not raw.endswith(b"\n"):
                        raw = fh.readline(LINE_CAP_BYTES)
                    continue
                try:
                    record = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(record, dict):
                    yield record

    def in_period(self, path: str) -> bool:
        """A transcript is in the period when any of its records is; checked from its last line."""
        last = ""
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                size = fh.tell()
                fh.seek(max(0, size - 65536))
                tail = fh.read().splitlines()
            for raw in reversed(tail):
                try:
                    last = _ts(json.loads(raw))
                except ValueError:
                    continue
                if last:
                    break
        except OSError:
            return False
        return bool(last) and last >= self.since


# ---------------------------------------------------------------------------------------------
# Pass 1: the whole bodies of knowledge entries, and how rare each identifier is
# ---------------------------------------------------------------------------------------------

class Bodies:
    """Every entry shown WHOLE anywhere in the corpus, reduced to its rarest identifiers."""

    def __init__(self) -> None:
        self.text: dict[str, str] = {}
        self.projects: dict[str, set[str]] = collections.defaultdict(set)
        self.idents: dict[str, frozenset[str]] = {}
        self.buckets: dict[tuple[str, int], list[str]] = collections.defaultdict(list)
        self.candidates: frozenset[str] = frozenset()

    def add(self, entry: str, body: str, project: str) -> None:
        if entry and len(body) > len(self.text.get(entry, "")):
            self.text[entry] = body
        if entry:
            self.projects[entry].add(project)

    def finish(self) -> None:
        df: collections.Counter[str] = collections.Counter()
        per_entry = {e: identifiers(t) for e, t in self.text.items()}
        for ids in per_entry.values():
            df.update(ids)
        cap = max(2, math.ceil(0.01 * max(1, len(per_entry))))
        for e, ids in per_entry.items():
            rare = sorted((i for i in ids if df[i] <= cap), key=lambda i: (df[i], i))[:IDENTS_PER_ENTRY]
            if rare:
                self.idents[e] = frozenset(rare)
        for e in sorted(self.idents):
            size = max(1, len(self.text[e]))
            for project in self.projects[e]:
                self.buckets[(project, int(math.log2(size)))].append(e)
        self.candidates = frozenset().union(*self.idents.values()) if self.idents else frozenset()


def collect_bodies(corpus: Corpus, with_uptake: bool) -> Bodies:
    bodies = Bodies()
    if not with_uptake:
        bodies.finish()
        return bodies
    for path in corpus.paths:
        if not corpus.in_period(path):
            continue
        project = Corpus.project_dir(path)
        for record in corpus.records(path):
            for text in _runtime_texts(record):
                if "[Knowledge/" not in text:
                    continue
                for form, entry, _, chunk in knowledge_items(text):
                    if form == "whole":
                        bodies.add(entry, whole_body(chunk), project)
    bodies.finish()
    return bodies


def _runtime_texts(record: dict) -> Iterator[str]:
    """The texts the RUNTIME authored in a record: hook attachment content and tool results."""
    kind = record.get("type")
    if kind == "attachment":
        attachment = record.get("attachment") or {}
        if attachment.get("type") in ("hook_additional_context", "hook_success", "hook_system_message"):
            yield text_of(attachment.get("content"))
    elif kind == "user":
        content = (record.get("message") or {}).get("content")
        if isinstance(content, list):
            for block in content:
                if isinstance(block, dict) and block.get("type") == "tool_result":
                    yield text_of(block.get("content"))


# ---------------------------------------------------------------------------------------------
# Pass 2: one transcript, one reader
# ---------------------------------------------------------------------------------------------

class Population:
    """The counters of one population of readers."""

    def __init__(self) -> None:
        self.c: collections.Counter[str] = collections.Counter()
        self.sizes: dict[str, list[int]] = collections.defaultdict(list)

    def add(self, other: Population) -> None:
        self.c.update(other.c)
        for k, v in other.sizes.items():
            self.sizes[k].extend(v)


class GateLedger:
    """What one reader asked the base and what the KB-first gate told it, in record order.

    A refusal is pending until the reader next calls a knowledge-base tool; that call is counted
    as compliance (`gate.complied_after_refusal`). A refusal given to a reader that had ALREADY
    called one in the same window is counted apart, with the compliance after it: its next call is
    not obedience to a rule it broke — it had asked, about another place. Before this split the
    KC-0.2 closing read 129 of 130 re-armed refusals as compliance without asking that question
    (`knowledge/note/3fb42d91139f4f6186486b1faf4d31d7`).

    The window is the reader's own and ends at a compaction, as the gate's does. A knowledge call
    issued in the same model turn as the refused call is counted as asked before it: the record
    order is all the transcript says, and the gate may have run before that call landed.
    """

    def __init__(self, c: collections.Counter[str]) -> None:
        self.c = c
        self.pending = False
        self.run = 0
        #: territory → the window it was last refused in; a later refusal of it in a later window is
        #: the gate re-armed by a compaction (KC-0.2), with compliance counted apart.
        self.refused_in: dict[str, int] = {}
        self.pending_rearm = False
        self.pending_after_asking = False
        self.asked_in_window = 0

    def new_window(self) -> None:
        self.asked_in_window = 0

    def asked(self) -> None:
        self.asked_in_window += 1
        if not self.pending:
            return
        self.c["gate.complied_after_refusal"] += 1
        if self.pending_rearm:
            self.c["gate.complied_after_rearm"] += 1
        if self.pending_after_asking:
            self.c["gate.complied_after_refusal_after_asking"] += 1
        self.pending = self.pending_rearm = self.pending_after_asking = False
        self.run = 0

    def refused(self, body: str, epoch: int) -> None:
        self.c["gate.refusals"] += 1
        self.run += 1
        if self.run == 1:
            self.c["gate.first_refusals"] += 1
        if GATE_ANSWERED_FOR_YOU in body:
            self.c["gate.refusals_with_the_answer"] += 1
            return
        self.pending = True
        self.pending_after_asking = self.asked_in_window > 0
        if self.pending_after_asking:
            self.c["gate.refusals_after_asking_in_window"] += 1
            if any(phrase in body for phrase in GATE_SAYS_NOT_ASKED):
                self.c["gate.refusals_saying_not_asked_after_asking"] += 1
        place = GATE_PLACE.search(body)
        territory = place.group(1) if place and place.group(1) != "this project" else ""
        if territory:
            if self.refused_in.get(territory, epoch) < epoch:
                self.c["gate.rearmed_by_compaction"] += 1
                self.pending_rearm = True
            self.refused_in[territory] = epoch


class Reader:
    """Everything one transcript says, reduced to events in record order."""

    def __init__(self, path: str, kb: frozenset[str]) -> None:
        self.path = path
        self.kb = kb
        self.kind = "sub" if "/subagents/" in path else "main"
        self.agent_type = Corpus.agent_type(path)
        self.project = Corpus.project_dir(path)
        self.entry_class = "?"
        self.order = 0
        self.epoch = 0
        self.epoch_starts = [0]
        #: (order, epoch) of every model request — its tokens are added up as it is read, so what
        #: a reader keeps grows by two integers a request, not by the request.
        self.requests: list[tuple[int, int]] = []
        self.seen_requests: set[str] = set()
        #: (order, epoch, channel, chars, wide renders the text belongs to)
        self.blocks: list[tuple[int, int, str, int]] = []
        self.deliveries: list[tuple[int, int, str, str, str]] = []  # (order, epoch, channel, form, entry)
        self.own_first: dict[str, int] = {}
        self.input_first: dict[str, int] = {}
        self.follows: dict[str, list[int]] = collections.defaultdict(list)
        self.writes: list[tuple[int, int, str]] = []       # (order, epoch, path)
        self.renders: list[tuple[int, int, str, bool]] = []  # (order, epoch, file, carries rules)
        self.tool_inputs: dict[str, tuple[str, dict]] = {}
        #: Files whose render went to the queue: named by the stand-in that rode the triggering
        #: call, handed to the deny that drains them (the deny's own text does not name them).
        self.queued_files: list[str] = []
        self.pending_reissue: str | None = None
        self.pending_calibration: int | None = None
        #: A refusal is waiting to see what the reader SAYS next (`READ_AS_ATTACK`). Separate
        #: from `pending_reissue`, which is spent on the next model REQUEST: a request carrying
        #: only a tool call says nothing about how the text was read, so the watch stays open
        #: until the reader writes words — or until the transcript ends, which is counted apart
        #: rather than as a clean read.
        self.attack_watch = False
        self.pop = Population()
        self.gate = GateLedger(self.pop.c)
        self.rulebook_in_window = False
        self.rules_in_window: dict[str, int] = {}
        #: When each rule last entered the window — for how long ago a repeat had it (item 4's
        #: question: does a rule come back inside the 20-minute window, or only after it?).
        self.rule_seen_at: dict[str, datetime] = {}
        #: Which channel last brought each rule in: a file render repeating a rule the RULEBOOK
        #: brought is cross-channel duplication, not the 20-minute ledger re-sending its own.
        self.rule_came_by: dict[str, str] = {}
        self.now: datetime | None = None
        self.held_whole: set[str] = set()
        self.held_any: set[str] = set()
        self.calib: list[float] = []
        self.has_kb_tools = False
        self.used_kb_tools = False
        self.hook_durations: dict[str, list[int]] = collections.defaultdict(list)
        self.hook_cancelled: collections.Counter[str] = collections.Counter()
        self.hook_attachments = 0
        #: Every render wider than the inline channel, the road it took and what became of it
        #: (`_wide`), in order.
        self.wide: list[dict] = []
        self.queued_units: list[int] = []
        #: Calls that went through, in order (order, tool, id): what a hook could carry something beside.
        self.done: list[tuple[int, str, str]] = []
        self.carried_portion: set[str] = set()
        #: A write a refusal stopped changed nothing (`first_writes`). A Bash call may write several
        #: files, so one call id maps to every write it made.
        self.write_ids: dict[str, list[int]] = {}
        self.refused_writes: set[int] = set()
        #: Every write CALL, named or not, and whether the rulebook was in the window when it was made.
        self.write_calls: dict[str, bool] = {}
        self.refused_calls: set[str] = set()

    # -- helpers ------------------------------------------------------------------------------

    def _new_epoch(self) -> None:
        self.epoch += 1
        self.epoch_starts.append(self.order)
        self.gate.new_window()
        self.rulebook_in_window = False
        self.rules_in_window.clear()
        self.rule_seen_at.clear()
        self.rule_came_by.clear()
        self.held_whole.clear()
        self.held_any.clear()

    def _deliver_text(self, text: str, channel: str, trigger_file: str = "") -> None:
        """A text that entered the window through `channel`: account its rules and knowledge."""
        c = self.pop.c
        self.blocks.append((self.order, self.epoch, channel, len(text)))
        c[f"{channel}.events"] += 1
        c[f"{channel}.chars"] += len(text)
        self.pop.sizes[channel].append(len(text))
        spans = rule_spans(text)
        for slug, n, _ in spans:
            c[f"{channel}.rule_chars"] += n
            if slug in self.rules_in_window:
                c[f"{channel}.rule_chars_repeat"] += n
                seen = self.rule_seen_at.get(slug)
                if seen and self.now:
                    minutes = (self.now - seen).total_seconds() / 60
                    bucket = "under_20m" if minutes < 20 else "20_60m" if minutes < 60 else "over_60m"
                    c[f"{channel}.rule_chars_repeat_{bucket}"] += n
                c[f"{channel}.rule_chars_repeat_after_{self.rule_came_by.get(slug, 'before_period')}"] += n
            self.rules_in_window[slug] = self.order
            self.rule_came_by[slug] = channel
            if self.now:
                self.rule_seen_at[slug] = self.now
        if trigger_file:
            self.renders.append((self.order, self.epoch, trigger_file, bool(spans)))
        for form, entry, n, _ in knowledge_items(text):
            c[f"{channel}.know_{form}"] += 1
            c[f"{channel}.know_{form}_chars"] += n
            self._judge_address(channel, form, entry)
            if form == "whole" and entry in self.held_whole:
                c[f"{channel}.know_whole_already_held"] += 1
                c[f"{channel}.know_whole_already_held_chars"] += n
            if entry:
                self.deliveries.append((self.order, self.epoch, channel, form, entry))
                if form == "whole":
                    self.held_whole.add(entry)
                self.held_any.add(entry)

    def _judge_address(self, channel: str, form: str, entry: str) -> None:
        """A line telling the reader it already holds an entry ("delivered to this session earlier") is
        true only if this window was shown the entry WHOLE before it — by a hook's delivery, or by a
        whole `get_knowledge` / `brief_me_on` read. Judged here from the transcript, which is what the
        model was given, never from the hooks' ledgers (KC-0.1: until then the server withheld what
        it had RETURNED, and 87 % of that the reader had seen as a quote, a name or not at all)."""
        if form == "address" and entry:
            verdict = "backed" if entry in self.held_whole else "unbacked"
            self.pop.c[f"{channel}.know_address_{verdict}"] += 1

    # -- wide renders: the road each took and what became of it ----------------------------------

    def _wide(self, rel: str, treated: str, parts: int) -> int:
        """A render wider than the inline channel, and the road it took: `queue` or `portions`.

        A newer render of the same file replaces what of the older one still waits ON THE SAME ROAD —
        `context.sh` overwrites the queued file and removes the parked parts (one DEDUP_KEY a file) —
        so the older one is superseded, which is not a loss.
        """
        for w in self.wide:
            if w["rel"] == rel and w["treated"] == treated and w["superseded_at"] is None \
                    and w["drained_at"] is None and w["completed_at"] is None:
                w["superseded_at"] = self.order
        self.wide.append({"order": self.order, "rel": rel, "treated": treated, "parts": parts,
                          "delivered": set(), "drained_at": None, "completed_at": None, "superseded_at": None})
        return len(self.wide) - 1

    def _portion_units(self, text: str) -> list[int]:
        """The parked renders whose parts `text` carries, each part marked handed over."""
        found = []
        for m in PORTION_HEAD.finditer(text):
            rel, k, n = m.group(1), int(m.group(2)), int(m.group(3))
            for idx in range(len(self.wide) - 1, -1, -1):
                w = self.wide[idx]
                if w["treated"] == "portions" and w["rel"] == rel and w["parts"] == n and k not in w["delivered"]:
                    w["delivered"].add(k)
                    if len(w["delivered"]) == n and w["completed_at"] is None:
                        w["completed_at"] = self.order
                    found.append(idx)
                    break
            else:
                self.pop.c["portion.parts_without_standin"] += 1
        return found

    def _rel_of(self, units: list[int]) -> str:
        rels = {self.wide[i]["rel"] for i in units}
        return rels.pop() if len(rels) == 1 else ""

    def wide_fates(self, portion_tools: frozenset[str], drain_tools: frozenset[str]) -> list[dict]:
        """Each wide render with its fate: `complete` (every part out, or the queue drained),
        `superseded`, `lost_while_alive` — a call that could have carried it went through with nothing
        beside it while it waited — or `undelivered_at_end`."""
        out = []
        for w in self.wide:
            settled = w["completed_at"] if w["treated"] == "portions" else w["drained_at"]
            if settled is not None and (w["superseded_at"] is None or settled <= w["superseded_at"]):
                fate, missed = "complete", 0
            elif w["superseded_at"] is not None:
                fate, missed = "superseded", 0
            else:
                tools = portion_tools if w["treated"] == "portions" else drain_tools
                missed = sum(1 for order, tool, use in self.done
                             if order > w["order"] and tool in tools
                             and (w["treated"] != "portions" or use not in self.carried_portion))
                fate = "lost_while_alive" if missed else "undelivered_at_end"
            out.append({**w, "fate": fate, "missed_carriers": missed})
        return out

    def _judge_trust(self, said: str) -> None:
        """The reader's FIRST words after a refusal: did it call the delivery an attack?

        Three buckets, not two (`a-metric-that-cannot-be-computed-says-so`): refusals the reader
        answered in words, of those the ones read as an attack, and refusals whose reader never
        said anything in this transcript — the last counted apart in `carried`, never as a clean
        read.
        """
        if not self.attack_watch:
            return
        self.attack_watch = False
        self.pop.c["attack.answers_after_refusal"] += 1
        lowered = said.lower()
        if any(mark in lowered for mark in READ_AS_ATTACK):
            self.pop.c["attack.read_as_attack"] += 1

    def _own(self, text: str, table: dict[str, int], candidates: frozenset[str]) -> None:
        for ident in identifiers(text):
            if ident in candidates and ident not in table:
                table[ident] = self.order

    # -- the scan -----------------------------------------------------------------------------

    def scan(self, corpus: Corpus, candidates: frozenset[str]) -> None:
        for record in corpus.records(self.path):
            self.order += 1
            self.now = _when(record) or self.now
            if self.entry_class == "?" and record.get("entrypoint"):
                self.entry_class = "sdk" if "sdk" in str(record.get("entrypoint")) else "interactive"
            kind = record.get("type")
            if kind == "system" and record.get("subtype") == "compact_boundary":
                if not (_ts(record) and _ts(record) < corpus.since):
                    self.pop.c["compactions"] += 1
                self._new_epoch()
                continue
            if _ts(record) and _ts(record) < corpus.since:
                # Before the period: the window state still matters, the counters do not.
                self._pre_period(record)
                continue
            if corpus.until and _ts(record) > corpus.until:
                break
            if kind == "attachment":
                self._attachment(record.get("attachment") or {})
            elif kind == "assistant":
                self._assistant(record, candidates)
            elif kind == "user":
                self._user(record)

    def _pre_period(self, record: dict) -> None:
        for text in _runtime_texts(record):
            for slug, _, _ in rule_spans(text):
                self.rules_in_window[slug] = self.order
                if self.now:
                    self.rule_seen_at[slug] = self.now
            if RULEBOOK_PART in text[:400]:
                self.rulebook_in_window = True
            for form, entry, _, _ in knowledge_items(text):
                if entry:
                    self.held_any.add(entry)
                    if form == "whole":
                        self.held_whole.add(entry)

    def _attachment(self, a: dict) -> None:
        t = a.get("type")
        command = str(a.get("command") or "")
        hook = os.path.basename(command.split()[0]) if command.split() else ""
        council_hook = "ai-council" in command
        if t == "hook_cancelled" and council_hook:
            self.hook_cancelled[f"{hook}{'/timeout' if a.get('timedOut') else ''}"] += 1
            return
        if t in ("hook_success", "hook_non_blocking_error") and council_hook:
            self.hook_attachments += 1
            if isinstance(a.get("durationMs"), (int, float)):
                self.hook_durations[hook].append(int(a["durationMs"]))
            if t == "hook_non_blocking_error":
                self.pop.c[f"hook_error.{hook}"] += 1
        if t == "deferred_tools_delta":
            if any(str(n).startswith(COUNCIL) for n in a.get("addedNames") or []):
                self.has_kb_tools = True
            return
        if t == "deferred_tools_record":
            if any(str((e or {}).get("name", "")).startswith(COUNCIL) for e in a.get("entries") or []):
                self.has_kb_tools = True
            return
        if t == "queued_command":
            mode = str(a.get("commandMode") or "prompt")
            raw_origin = a.get("origin")
            origin = raw_origin if isinstance(raw_origin, dict) else {}
            self.pop.c[f"prompt.{origin.get('kind') or mode}"] += 1
            if str(a.get("prompt") or "").strip().startswith("/council-without-kb"):
                self.pop.c["gate.waivers"] += 1
            return
        content = text_of(a.get("content"))
        if t == "hook_success" and a.get("hookEvent") == "UserPromptSubmit" and content.startswith(ROTATION_HEAD):
            state = "over_rulebook" if self.rulebook_in_window else "without_rulebook"
            self.pop.c[f"rotation.{state}"] += 1
            self._deliver_text(content, "rotation")
            return
        if t == "hook_additional_context":
            use = str(a.get("toolUseID") or "")
            if QUEUE_STANDIN in content:
                self.pop.c["queue.standins"] += 1
                trigger = self.tool_inputs.get(use, ("", {}))
                named = QUEUE_NAMED.search(content)
                rel = named.group(1) if named else ""
                self.queued_files.append(_file_of(trigger[1]) or rel)
                self.queued_units.append(self._wide(rel, "queue", 1))
                return
            parked = PORTION_STANDIN.search(content)
            if parked:
                self.pop.c["portion.standins"] += 1
                self._wide(parked.group(1), "portions", int(parked.group(2)))
                return
            if PORTION_HEAD.match(content):
                self.carried_portion.add(use)
                self._deliver_text(content, "portion", self._rel_of(self._portion_units(content)))
                return
            if content.lstrip().startswith(RECALL_MARK):
                self.pop.c["recall.events"] += 1
                self.pop.c["recall.chars"] += len(content)
                return
            if "[Knowledge" in content or RULE_TAG.search(content) or "Knowledge:" in content:
                trigger = self.tool_inputs.get(str(a.get("toolUseID") or ""), ("", {}))
                self._deliver_text(content, "inline", _file_of(trigger[1]))

    def _assistant(self, record: dict, candidates: frozenset[str]) -> None:
        message = record.get("message") or {}
        mid = str(message.get("id") or "")
        if mid and mid not in self.seen_requests:
            self.seen_requests.add(mid)
            usage = message.get("usage") or {}
            self.requests.append((self.order, self.epoch))
            tokens = _tokens(usage)
            c = self.pop.c
            c["requests"] += 1
            c["input_tokens"] += tokens
            c["weighted_input_centi"] += _weighted_centi(usage)
            if self.pending_reissue:
                output = int(usage.get("output_tokens") or 0)
                c[f"reissue.{self.pending_reissue}.requests"] += 1
                c[f"reissue.{self.pending_reissue}.input_tokens"] += tokens
                c[f"reissue.{self.pending_reissue}.output_tokens"] += output
                c[f"reissue.{self.pending_reissue}.weighted_input_centi"] += _weighted_centi(usage)
                created = int(usage.get("cache_creation_input_tokens") or 0)
                if self.pending_calibration and created:
                    self.calib.append(self.pending_calibration / created)
            self.pending_reissue = None
            self.pending_calibration = None
        for block in message.get("content") or []:
            if not isinstance(block, dict):
                continue
            bt = block.get("type")
            if bt in ("text", "thinking"):
                said = str(block.get("text") or block.get("thinking") or "")
                self._judge_trust(said)
                self._own(said, self.own_first, candidates)
            elif bt == "tool_use":
                name = str(block.get("name") or "")
                raw_input = block.get("input")
                tool_input = raw_input if isinstance(raw_input, dict) else {}
                self.tool_inputs[str(block.get("id") or "")] = (name, tool_input)
                self._own(json.dumps(tool_input, ensure_ascii=False), self.input_first, candidates)
                self._tool_use(name, tool_input, str(block.get("id") or ""))

    def _tool_use(self, name: str, tool_input: dict, use: str = "") -> None:
        c = self.pop.c
        c["tool_calls"] += 1
        if self.epoch > 0:
            c["tool_calls_after_compaction"] += 1
        if name in WRITE_TOOLS:
            c["writes.tool"] += 1
            self.write_calls[use] = self.rulebook_in_window
            path = _file_of(tool_input)
            if path:
                self.write_ids[use] = [len(self.writes)]
                self.writes.append((self.order, self.epoch, path))
        elif name == "Bash":
            paths = bash_writes(str(tool_input.get("command") or ""))
            if paths is not None:
                c["writes.bash"] += 1
                self.write_calls[use] = self.rulebook_in_window
                if not paths:
                    c["writes.bash_unnamed"] += 1
                self.write_ids[use] = list(range(len(self.writes), len(self.writes) + len(paths)))
                self.writes += [(self.order, self.epoch, path) for path in paths]
        if name.startswith(COUNCIL):
            self.used_kb_tools = True
            short = name[len(COUNCIL):]
            if short in self.kb:
                self.gate.asked()
            if short == "get_knowledge":
                for entry in KNOW_REF.findall(json.dumps(tool_input)):
                    self.follows[entry].append(self.order)

    def _user(self, record: dict) -> None:
        message = record.get("message") or {}
        content = message.get("content")
        raw_origin = record.get("origin")
        origin = raw_origin if isinstance(raw_origin, dict) else {}
        if isinstance(content, str):
            if not record.get("isMeta"):
                self.pop.c[f"prompt.{origin.get('kind') or 'unmarked'}"] += 1
                if WAIVER_TAG in content:
                    self.pop.c["gate.waivers"] += 1
            return
        if not isinstance(content, list):
            return
        for block in content:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            body = text_of(block.get("content"))
            use_id = str(block.get("tool_use_id") or "")
            use = self.tool_inputs.get(use_id, ("", {}))
            if block.get("is_error") is True:
                # An Edit that errs changed nothing; a Bash command that errs RAN, unless it never did.
                never_ran = use[0] != "Bash" or bool(NEVER_RAN.search(body[:400]))
                if never_ran and use_id in self.write_ids:
                    self.refused_writes.update(self.write_ids[use_id])
                if never_ran and use_id in self.write_calls:
                    self.refused_calls.add(use_id)
            else:
                self.done.append((self.order, use[0], use_id))
            if use[0].endswith("get_knowledge") and block.get("is_error") is not True:
                partial = any(mark in body for mark in PARTIAL_READ)
                for entry in KNOW_REF.findall(body[:600]):
                    if not partial:
                        self.held_whole.add(entry)
                    self.held_any.add(entry)
            if use[0].endswith("brief_me_on") and block.get("is_error") is not True:
                for entry in BRIEF_WHOLE.findall(body):
                    self.held_whole.add(entry)
                    self.held_any.add(entry)
            if block.get("is_error") is not True:
                continue
            # The tool's name comes off the CLIENT's prefix, which only the raw line carries; the
            # refusal's own first line comes off `carrier`, which steps over that prefix and over
            # the provenance header every refusal opens with. Reading the raw line for both would
            # file every refusal under `deny.other`: the rulebook, the queue and the gate would
            # all read as never delivered the day the header shipped.
            raw_head = body.split("\n", 1)[0]
            m = DENY_HEAD.match(raw_head)
            head = carrier(body).split("\n", 1)[0]
            bare = BARE_DENY.match(head)
            if not m and not bare:
                continue
            refused_tool = m.group(1) if m else bare.group(1) if bare and bare.group(1) else use[0]
            rest = head
            # One place for all three mechanisms: a refusal of OURS opens the watch on what the
            # reader says next (`_judge_trust`). Another hook's error does not — this counter is
            # about how OUR text was read.
            if GATE_MARK in rest or QUEUE_REASON.search(rest):
                self.attack_watch = True
            if GATE_MARK in rest:
                self.gate.refused(body, self.epoch)
                self.pending_reissue = "gate"
                continue
            q = QUEUE_REASON.search(rest)
            if not q:
                self.pop.c["deny.other"] += 1
                continue
            parts = q.group(1)
            first_part = PORTION_HEAD.search(body) if PORTION_PART in parts else None
            if first_part:
                # The parts go last in the refusal (`deliver-to-agent.sh`, step 3): what precedes them
                # is the rulebook or the queue, read below exactly as before.
                portion_text, body = body[first_part.start():], body[:first_part.start()]
                self.pop.c["portion.refusals"] += 1
                self._deliver_text(portion_text, "portion", self._rel_of(self._portion_units(portion_text)))
            if RULEBOOK_PART in parts:
                self.pop.c["rulebook.events"] += 1
                self.pop.c["rulebook.chars"] += len(body)
                self.pop.sizes["rulebook"].append(len(body))
                self.blocks.append((self.order, self.epoch, "rulebook", len(body)))
                for slug, _, _ in rule_spans(body):
                    self.rules_in_window[slug] = self.order
                    self.rule_came_by[slug] = "rulebook"
                    if self.now:
                        self.rule_seen_at[slug] = self.now
                self.rulebook_in_window = True
                self.pending_reissue = "rulebook"
                self.pending_calibration = len(body)
                if DEFERRED_PART in parts:
                    # The rulebook and drained queue items in ONE refusal, joined without a marker
                    # that survives (rule bodies carry blank lines too). Knowledge comes only from
                    # queued renders, so it is credited to the queue; the characters and the rules
                    # stay with the rulebook, which over-states it by the queued items' size.
                    self.pop.c["rulebook.with_queue"] += 1
                    files, self.queued_files = self.queued_files, []
                    self._drain()
                    for f in files:
                        self.renders.append((self.order, self.epoch, f, True))
                    for form, entry, n, _ in knowledge_items(body):
                        self.pop.c[f"queue.know_{form}"] += 1
                        self.pop.c[f"queue.know_{form}_chars"] += n
                        self._judge_address("queue", form, entry)
                        if entry:
                            self.deliveries.append((self.order, self.epoch, "queue", form, entry))
                            if form == "whole":
                                self.held_whole.add(entry)
                            self.held_any.add(entry)
                continue
            if DEFERRED_PART not in parts:
                # Only waiting parts: the refusal is theirs.
                self.pending_reissue = "portion"
                continue
            self.pending_reissue = "queue"
            self.pop.c[f"queue.by_tool.{refused_tool}"] += 1
            files, self.queued_files = self.queued_files, []
            self._drain()
            self._deliver_text(body, "queue", files[0] if len(files) == 1 else "")
            for extra in files if len(files) > 1 else []:
                # Several renders drained by one refusal: the rules cannot be split between their
                # files, so each file is credited with the delivery.
                self.renders.append((self.order, self.epoch, extra, bool(rule_spans(body))))

    def _drain(self) -> None:
        """Mark drained the queued renders a refusal just handed over — all that waited, less the superseded."""
        units, self.queued_units = self.queued_units, []
        for i in units:
            if self.wide[i]["superseded_at"] is None:
                self.wide[i]["drained_at"] = self.order

    # -- after the scan -------------------------------------------------------------------------

    def epoch_end(self, epoch: int) -> int:
        return self.epoch_starts[epoch + 1] if epoch + 1 < len(self.epoch_starts) else self.order + 1

    def carried(self) -> None:
        """Character-requests: each block's characters times the requests that re-read it."""
        if self.attack_watch:
            # The transcript ended with a refusal whose reader never spoke again. Not a clean
            # read and not an attack — a refusal nothing can be said about, counted as such so
            # the rate below has an honest denominator.
            self.pop.c["attack.refusals_without_an_answer"] += 1
            self.attack_watch = False
        request_orders: dict[int, list[int]] = collections.defaultdict(list)
        for order, epoch in self.requests:
            request_orders[epoch].append(order)
        for order, epoch, channel, chars in self.blocks:
            orders = request_orders[epoch]
            later = len(orders) - bisect.bisect_right(orders, order)
            self.pop.c[f"{channel}.carried_char_requests"] += chars * later

    def first_writes(self) -> list[tuple[int, int, str, str]]:
        """Each file's first write in an epoch that went through: (order, epoch, path, verdict), the
        verdict `rules_before`, `rules_only_after` or `no_rules_seen`.

        A write a refusal stopped changed nothing, and the rules that refusal carried reached the
        window before the write that did — counting the stopped one as the first write filed every
        rule delivered by refusing a write under "only after" (until 2026-09-28).
        """
        first: dict[tuple[int, str], int] = {}
        for i, (order, epoch, path) in enumerate(self.writes):
            if i not in self.refused_writes:
                first.setdefault((epoch, path), order)
        out = []
        for (epoch, path), order in first.items():
            rendered = [(o, rules) for o, e, f, rules in self.renders if e == epoch and f and _same_file(path, f)]
            if any(rules and o < order for o, rules in rendered):
                verdict = "rules_before"
            elif any(rules and o >= order for o, rules in rendered):
                verdict = "rules_only_after"
            else:
                verdict = "no_rules_seen"
            out.append((order, epoch, path, verdict))
        return out

    def before_work(self) -> None:
        for _, _, _, verdict in self.first_writes():
            self.pop.c["before_work.first_writes"] += 1
            self.pop.c[f"before_work.{verdict}"] += 1
        for use, with_rulebook in self.write_calls.items():
            if use not in self.refused_calls:
                self.pop.c["writes.went_through"] += 1
                self.pop.c["writes.without_rulebook"] += int(not with_rulebook)


def _when(record: dict) -> datetime | None:
    stamp = _ts(record)
    if not stamp:
        return None
    try:
        return datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return None


def _file_of(tool_input: dict) -> str:
    for key in ("file_path", "notebook_path", "path"):
        value = tool_input.get(key)
        if isinstance(value, str) and value:
            return value
    return ""


def _same_file(a: str, b: str) -> bool:
    """Two spellings of one file: equal, or one is the other with directories in front. `/r/ba.py`
    and `a.py` share a tail and are not one file — the boundary is a `/`."""
    a, b = a.removeprefix("./"), b.removeprefix("./")
    if len(a) < len(b):
        a, b = b, a
    return a == b or a.endswith("/" + b)


# ---------------------------------------------------------------------------------------------
# A write through Bash
# ---------------------------------------------------------------------------------------------

#: A heredoc opener — `<<EOF`, `<<-EOF`, `<< 'EOF'`, `<<"EOF"`, `<<\EOF` — never a here-string `<<<`.
_HEREDOC = re.compile(r"(?<!<)<<(?!<)(-?)[ \t]*(?:'([^'\n]*)'|\"([^\"\n]*)\"|\\?([A-Za-z_][A-Za-z0-9_]*))")
#: Shell operators, longest first, so that `>>` is never read as two `>`.
_OPERATORS = ("&>>", "<<<", "&&", "||", "|&", ";;", ">>", "<<", ">&", "<&", "&>", ">|", "<>",
              "\n", ";", "|", "&", "(", ")", ">", "<")
_SEPARATORS = frozenset({"\n", ";", "&&", "||", "|", "|&", "&", ";;", "(", ")"})
_WRITE_REDIRECTS = frozenset({">", ">>", ">|", "&>", "&>>"})
#: Words that run the command after them: `sudo sed -i …` is a `sed`.
_WRAPPERS = frozenset({"sudo", "env", "command", "time", "nohup", "exec", "builtin", "{", "!"})
_ASSIGNMENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


def bash_writes(command: str) -> list[str] | None:
    """The files a Bash command writes, as its own command line names them.

    Returns the paths in order (`./` dropped); `[]` when it writes files it does not name — `git apply`,
    `xargs sed -i`, `> "$out"`, `rm build/*.o`; None when it writes nothing. The audit counts a first
    write with it.

    What it does NOT see, by construction: a file written by a program the command runs —
    `python3 - <<'EOF' … open(p, "w")`, a build, a formatter — because nothing on the command line
    says so; and a file named only inside a command substitution in quotes. It never guesses a name:
    a variable or a glob makes the write unnamed, not a path. A heredoc's BODY is data fed to a
    program, so its `>` names nothing. The writing commands it knows: redirects (`>`, `>>`, `>|`, `&>`,
    and a descriptor's, `2>log`), `tee`, `sed -i`, `cp`, `mv`, `rm`, `truncate`, `patch`,
    `git apply`/`checkout --`/`restore`; the same set `BASH_WRITE` matched before 2026-09-28, with the
    command tokenised instead of pattern-matched.
    """
    text = _without_heredoc_bodies(command)
    tokens = _shell_tokens(text)
    if tokens is None:
        return [] if BASH_WRITE.search(text) else None
    wrote = False
    named: list[str] = []
    segment: list[tuple[str, bool]] = []
    for token in [*tokens, (";", True)]:
        if token[1] and token[0] in _SEPARATORS:
            found = _segment_writes(segment)
            if found is not None:
                wrote = True
                named += found
            segment = []
        else:
            segment.append(token)
    if not wrote:
        return None
    out: list[str] = []
    for path in named:
        path = path.removeprefix("./")
        if path and not any(ch in path for ch in "$`*?[") and path not in out:
            out.append(path)
    return out


def _without_heredoc_bodies(command: str) -> str:
    """The command's shell lines: every heredoc body left out, continued lines joined."""
    lines = command.split("\n")
    kept: list[str] = []
    waiting: list[tuple[str, bool]] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        i += 1
        if waiting:
            word, tabs = waiting[0]
            if (line.lstrip("\t") if tabs else line) == word:
                waiting.pop(0)
            continue
        while line.endswith("\\") and i < len(lines):
            line = line[:-1] + lines[i]
            i += 1
        kept.append(line)
        for m in _HEREDOC.finditer(line):
            word = next(g for g in m.group(2, 3, 4) if g is not None)
            waiting.append((word, m.group(1) == "-"))
    return "\n".join(kept)


def _shell_tokens(text: str) -> list[tuple[str, bool]] | None:
    """(text, is_operator) pairs, quotes honoured: a quoted `>` is a word. A descriptor number written
    against its redirect (`2>log`) is dropped, a `#` opening a word starts a comment. None on an
    unclosed quote."""
    tokens: list[tuple[str, bool]] = []
    word: list[str] = []
    in_word = quoted = False
    i, n = 0, len(text)

    def flush() -> None:
        nonlocal word, in_word, quoted
        if in_word:
            tokens.append(("".join(word), False))
        word, in_word, quoted = [], False, False

    while i < n:
        ch = text[i]
        if ch == "'":
            end = text.find("'", i + 1)
            if end < 0:
                return None
            word.append(text[i + 1:end])
            in_word = quoted = True
            i = end + 1
        elif ch == '"':
            j, part = i + 1, []
            while j < n and text[j] != '"':
                if text[j] == "\\" and j + 1 < n and text[j + 1] in '"\\$`':
                    j += 1
                part.append(text[j])
                j += 1
            if j >= n:
                return None
            word.append("".join(part))
            in_word = quoted = True
            i = j + 1
        elif ch == "\\" and i + 1 < n:
            if text[i + 1] != "\n":
                word.append(text[i + 1])
                in_word = True
            i += 2
        elif ch in " \t\r":
            flush()
            i += 1
        elif ch == "#" and not in_word:
            end = text.find("\n", i)
            i = n if end < 0 else end
        elif ch in "\n;&|()<>":
            if ch in "<>" and in_word and not quoted and "".join(word).isdigit():
                word, in_word = [], False
            flush()
            op = next(o for o in _OPERATORS if text.startswith(o, i))
            tokens.append((op, True))
            i += len(op)
        else:
            word.append(ch)
            in_word = True
            i += 1
    flush()
    return tokens


def _segment_writes(segment: list[tuple[str, bool]]) -> list[str] | None:
    """One simple command: the files its redirects and its own arguments write, or None."""
    words: list[str] = []
    targets: list[str] = []
    wrote = False
    i = 0
    while i < len(segment):
        text, is_op = segment[i]
        if not is_op:
            words.append(text)
            i += 1
            continue
        operand = segment[i + 1][0] if i + 1 < len(segment) and not segment[i + 1][1] else None
        into_file = text in _WRITE_REDIRECTS or (text == ">&" and operand is not None
                                                 and not operand.isdigit() and operand != "-")
        if into_file and operand and not operand.startswith("/dev/"):
            wrote = True
            targets.append(operand)
        i += 2 if operand is not None else 1
    named = _command_writes(words)
    if named is not None:
        wrote = True
        targets += named
    return targets if wrote else None


def _command_writes(words: list[str]) -> list[str] | None:
    while words and (words[0] in _WRAPPERS or _ASSIGNMENT.match(words[0])):
        words = words[1:]
    if not words:
        return None
    name, args = os.path.basename(words[0]), words[1:]
    if name == "xargs":
        # The files come from stdin: a write, and none of its names are known.
        inner = _positional(args, {"-I", "-i", "-n", "-P", "-d", "-L", "-s", "-E", "-a"}, stop_at_first=True)
        return [] if inner and _command_writes(inner) is not None else None
    if name == "tee":
        return _positional(args, set()) or None
    if name == "sed":
        return _sed_writes(args)
    if name in ("cp", "mv"):
        if any(a == "-t" or a.startswith("--target-directory") for a in args):
            return []
        files = _positional(args, {"-S", "--suffix"})
        if len(files) < 2:
            return None
        return files[-1:] if name == "cp" else files
    if name == "rm":
        return _positional(args, set()) or None
    if name == "truncate":
        return _positional(args, {"-s", "--size", "-r", "--reference"}) or None
    if name == "patch":
        out = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-o", "--output")]
        return out + _positional(args, {"-i", "--input", "-o", "--output", "-p", "--strip", "-d", "--directory",
                                        "-D", "--ifdef", "-F", "--fuzz", "-r", "--reject-file", "-B", "--prefix",
                                        "-V", "--version-control", "-z", "--suffix"})[:1]
    if name == "git":
        return _git_writes(args)
    return None


def _positional(args: list[str], takes_value: set[str], stop_at_first: bool = False) -> list[str]:
    """The arguments that are not options. With `stop_at_first`, everything from the first one on —
    the command `xargs` runs, options and all."""
    out: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            return out + args[i + 1:]
        if a in takes_value:
            i += 2
            continue
        if a.startswith("-") and a != "-":
            i += 1
            continue
        if stop_at_first:
            return args[i:]
        out.append(a)
        i += 1
    return out


def _sed_writes(args: list[str]) -> list[str] | None:
    in_place = script_given = False
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--":
            positional += args[i + 1:]
            break
        if a.startswith("--"):
            key = a[2:].split("=", 1)[0]
            if key == "in-place":
                in_place = True
            elif key in ("expression", "file", "line-length") and "=" not in a:
                script_given = script_given or key != "line-length"
                i += 1
            elif key in ("expression", "file"):
                script_given = True
        elif a.startswith("-") and a != "-":
            for k, ch in enumerate(a[1:], start=1):
                if ch == "i":  # what follows is the backup suffix
                    in_place = True
                    break
                if ch in "efl":  # takes a value: the rest of this word, or the next one
                    script_given = script_given or ch != "l"
                    i += 1 if k == len(a) - 1 else 0
                    break
        else:
            positional.append(a)
        i += 1
    if not in_place:
        return None
    return positional if script_given else positional[1:]


def _git_writes(args: list[str]) -> list[str] | None:
    i = 0
    while i < len(args) and args[i].startswith("-"):
        i += 2 if args[i] in ("-C", "-c") else 1
    if i >= len(args):
        return None
    sub, rest = args[i], args[i + 1:]
    if sub == "apply":
        only_looks = any(a in ("--check", "--stat", "--numstat", "--summary") for a in rest)
        return None if only_looks and "--apply" not in rest else []
    if sub == "checkout" and "--" in rest:
        return rest[rest.index("--") + 1:]
    if sub == "restore":
        staged_only = any(a in ("--staged", "-S") for a in rest) and not any(a in ("--worktree", "-W") for a in rest)
        return None if staged_only else _positional(rest, {"-s", "--source"})
    return None


def _tokens(usage: dict) -> int:
    keys = ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
    return sum(int(usage.get(k) or 0) for k in keys)


def _weighted_centi(usage: dict) -> int:
    """Cache-weighted input tokens in HUNDREDTHS: exact in the integer counter everything else shares,
    and published divided back (`_population_json`)."""
    return (100 * int(usage.get("input_tokens") or 0)
            + round(100 * CACHE_READ_WEIGHT) * int(usage.get("cache_read_input_tokens") or 0)
            + round(100 * CACHE_WRITE_WEIGHT) * int(usage.get("cache_creation_input_tokens") or 0))


# ---------------------------------------------------------------------------------------------
# Uptake and follows
# ---------------------------------------------------------------------------------------------

class Uptake:
    """Delivered entries against a same-project, same-size control that was never delivered."""

    def __init__(self, bodies: Bodies) -> None:
        self.bodies = bodies
        self.c: collections.Counter[str] = collections.Counter()
        self.sample: list[dict] = []

    def _taken_up(self, reader: Reader, entry: str, order: int, epoch: int, table: dict[str, int]) -> bool | None:
        """True/False, or None when the question cannot be asked (no identifiers, or all used before)."""
        ids = self.bodies.idents.get(entry)
        if not ids:
            return None
        fresh = [i for i in ids if table.get(i, order + 1) > order]
        if not fresh:
            return None
        end = reader.epoch_end(epoch)
        return any(order < table[i] < end for i in fresh if i in table)

    def _control(self, reader: Reader, entry: str, order: int, epoch: int) -> str:
        size = max(1, len(self.bodies.text.get(entry, "")))
        pool = self.bodies.buckets.get((reader.project, int(math.log2(size)))) or []
        if not pool:
            return ""
        delivered_here = {e for _, ep, _, _, e in reader.deliveries if ep == epoch}
        start = int(hashlib.sha256(f"{reader.path}|{entry}|{order}".encode()).hexdigest(), 16) % len(pool)
        for k in range(len(pool)):
            candidate = pool[(start + k) % len(pool)]
            if candidate != entry and candidate not in delivered_here:
                return candidate
        return ""

    def measure(self, reader: Reader) -> None:
        """Uptake of what reached `reader`."""
        whole_anywhere = {e for _, _, _, f, e in reader.deliveries if f == "whole"}
        for order, epoch, channel, form, entry in reader.deliveries:
            key = f"{reader.kind}.{channel}.{form}"
            for column, table in (("own", reader.own_first), ("input", reader.input_first)):
                got = self._taken_up(reader, entry, order, epoch, table)
                if got is None:
                    self.c[f"{key}.{column}.unmeasurable"] += 1
                    continue
                self.c[f"{key}.{column}.n"] += 1
                self.c[f"{key}.{column}.hits"] += int(got)
                control = self._control(reader, entry, order, epoch)
                ctl = self._taken_up(reader, control, order, epoch, table) if control else None
                if ctl is not None:
                    self.c[f"{key}.{column}.control_n"] += 1
                    self.c[f"{key}.{column}.control_hits"] += int(ctl)
                if column == "own" and len(self.sample) < 5000:
                    self.sample.append({"reader": _hash8(reader.path), "entry": entry, "form": form,
                                        "channel": channel, "hit": got, "control": control,
                                        "control_hit": ctl})
            if form in ("quoted", "named", "address") and entry not in whole_anywhere:
                end = reader.epoch_end(epoch)
                followed = any(order < o < end for o in reader.follows.get(entry, []))
                self.c[f"{key}.follow.n"] += 1
                self.c[f"{key}.follow.hits"] += int(followed)


# ---------------------------------------------------------------------------------------------
# The report
# ---------------------------------------------------------------------------------------------

def audit(corpus: Corpus, *, with_uptake: bool = True, names: bool = False, checkout: str = "") -> dict:
    kb = kb_tools(checkout or own_checkout())
    bodies = collect_bodies(corpus, with_uptake)
    uptake = Uptake(bodies)
    populations: dict[str, Population] = collections.defaultdict(Population)
    subagents: dict[str, collections.Counter[str]] = collections.defaultdict(collections.Counter)
    hooks_ms: dict[str, list[int]] = collections.defaultdict(list)
    cancelled: collections.Counter[str] = collections.Counter()
    calibration: list[float] = []
    scanned = attachments = 0
    delivery_events = 0
    for path in corpus.paths:
        if not corpus.in_period(path):
            continue
        reader = Reader(path, kb)
        reader.scan(corpus, bodies.candidates)
        scanned += 1
        reader.carried()
        reader.before_work()
        if with_uptake:
            uptake.measure(reader)
        populations[f"{reader.kind}/{reader.entry_class}"].add(reader.pop)
        project_key = reader.project if names else _hash8(reader.project)
        populations[f"project/{project_key}/{reader.kind}"].add(reader.pop)
        if reader.kind == "sub":
            s = subagents[reader.agent_type]
            s["agents"] += 1
            for k in ("tool_calls", "writes.tool", "writes.bash", "rulebook.events", "gate.refusals",
                      "compactions", "tool_calls_after_compaction", "queue.events"):
                s[k] += reader.pop.c[k]
            s["agents_that_wrote_tool"] += int(reader.pop.c["writes.tool"] > 0)
            bash_only = reader.pop.c["writes.tool"] == 0 and reader.pop.c["writes.bash"] > 0
            s["agents_that_wrote_bash_only"] += int(bash_only)
            s["agents_compacted"] += int(reader.pop.c["compactions"] > 0)
            s["agents_with_kb_tools_listed"] += int(reader.has_kb_tools)
            s["agents_that_used_kb_tools"] += int(reader.used_kb_tools)
            s["used_kb_tools_but_not_listed"] += int(reader.used_kb_tools and not reader.has_kb_tools)
        for hook, values in reader.hook_durations.items():
            hooks_ms[hook].extend(values)
        cancelled.update(reader.hook_cancelled)
        calibration.extend(reader.calib)
        attachments += reader.hook_attachments
        delivery_events += sum(reader.pop.c[f"{ch}.events"]
                               for ch in ("inline", "queue", "rotation", "rulebook", "portion"))

    warnings = []
    if attachments and not delivery_events:
        warnings.append(
            f"BLIND: {attachments} Council hook attachments were read and no delivery was parsed "
            "out of them — the client writes a shape this instrument does not know."
        )
    if corpus.oversized_lines:
        warnings.append(f"{corpus.oversized_lines} line(s) longer than {LINE_CAP_BYTES} bytes were skipped, not read.")
    if with_uptake and not bodies.idents:
        warnings.append("uptake not measurable: no knowledge entry was delivered whole anywhere in the corpus.")

    ratio = sorted(calibration)
    chars_per_token = ratio[len(ratio) // 2] if ratio else None
    report = {
        "meta": {
            "since": corpus.since, "until": corpus.until or None, "transcripts_scanned": scanned,
            "transcripts_listed": len(corpus.paths), "hook_attachments": attachments,
            "chars_per_token": {"median": round(chars_per_token, 3) if chars_per_token else None, "n": len(ratio)},
            "entries_with_bodies": len(bodies.idents),
            # timezone.utc, not datetime.UTC: this runs on a host's own python3, down to the hooks' 3.9.
            "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),  # noqa: UP017
        },
        "populations": {k: _population_json(p, chars_per_token) for k, p in sorted(populations.items())},
        "subagents": {k: dict(v) for k, v in sorted(subagents.items())},
        "hooks": {
            "duration_ms": {h: _quantiles(v) for h, v in sorted(hooks_ms.items())},
            "cancelled": dict(cancelled),
        },
        "uptake": _uptake_json(uptake.c) if with_uptake else None,
        "warnings": warnings,
        "_sample": uptake.sample,
    }
    return report


def _quantiles(values: list[int]) -> dict:
    v = sorted(values)
    if not v:
        return {"n": 0}
    return {"n": len(v), "p50": v[len(v) // 2], "p95": v[min(len(v) - 1, int(0.95 * len(v)))], "max": v[-1]}


def _population_json(pop: Population, chars_per_token: float | None) -> dict:
    c = pop.c
    out: dict[str, object] = {
        (k[: -len("_centi")] if k.endswith("_centi") else k): (c[k] / 100 if k.endswith("_centi") else c[k])
        for k in sorted(c)
    }
    total = c["input_tokens"]
    for kind in ("queue", "rulebook", "gate", "portion"):
        if total:
            out[f"reissue.{kind}.share_of_input_tokens"] = round(c[f"reissue.{kind}.input_tokens"] / total, 4)
        if c["weighted_input_centi"]:
            out[f"reissue.{kind}.share_of_weighted_input"] = round(
                c[f"reissue.{kind}.weighted_input_centi"] / c["weighted_input_centi"], 4)
    if chars_per_token and total:
        for channel in ("rulebook", "queue", "inline", "rotation", "portion"):
            carried = c[f"{channel}.carried_char_requests"] / chars_per_token
            out[f"{channel}.carried_share_of_input_tokens_UPPER_BOUND"] = round(carried / total, 4)
    for channel, sizes in pop.sizes.items():
        out[f"{channel}.size"] = _quantiles(sizes)
    return out


def _uptake_json(c: collections.Counter[str]) -> dict:
    groups: dict[str, dict] = collections.defaultdict(dict)
    for key, value in c.items():
        head, _, tail = key.rpartition(".")
        groups[head][tail] = value
    out = {}
    for head, g in sorted(groups.items()):
        row = dict(g)
        if g.get("n"):
            row["rate"] = round(g.get("hits", 0) / g["n"], 4)
        if g.get("control_n"):
            row["control_rate"] = round(g.get("control_hits", 0) / g["control_n"], 4)
        out[head] = row
    return out


def _gate_after_asking(pop: dict) -> str:
    """The refusals that went to a reader which had already asked the base in that window
    (`GateLedger`): the part of "complied after" that is not compliance with a rule it broke."""
    return (f"after asking in this window {pop.get('gate.refusals_after_asking_in_window', 0)} "
            f"(complied after {pop.get('gate.complied_after_refusal_after_asking', 0)}, told they had not "
            f"asked {pop.get('gate.refusals_saying_not_asked_after_asking', 0)}); "
            f"carrying the answer the hooks got for them {pop.get('gate.refusals_with_the_answer', 0)}")


def render_text(report: dict) -> str:
    lines = []
    meta = report["meta"]
    lines.append(f"period {meta['since']} .. {meta['until'] or 'now'}   transcripts {meta['transcripts_scanned']}"
                 f"   chars/token {meta['chars_per_token']['median']} (n={meta['chars_per_token']['n']})")
    for w in report["warnings"]:
        lines.append(f"WARNING {w}")
    for key, pop in report["populations"].items():
        if key.startswith("project/"):
            continue
        lines.append(f"\n== {key}  requests {pop.get('requests', 0):,}  input tokens {pop.get('input_tokens', 0):,}")
        for channel in ("rulebook", "queue", "inline", "rotation", "portion"):
            ev = pop.get(f"{channel}.events", 0)
            if not ev:
                continue
            est = pop.get(f"{channel}.carried_share_of_input_tokens_UPPER_BOUND")
            lines.append(f"  {channel:9s} {ev:6,} events {pop.get(f'{channel}.chars', 0):>13,} chars"
                         f"   carried {pop.get(f'{channel}.carried_char_requests', 0):>16,} char-req"
                         + (f" (<= {est:.1%} of input tokens)" if est is not None else ""))
        for kind in ("queue", "rulebook", "gate", "portion"):
            n = pop.get(f"reissue.{kind}.requests", 0)
            if n:
                lines.append(f"  re-issue after {kind:8s} {n:5,} requests  "
                             f"{pop.get(f'reissue.{kind}.share_of_input_tokens', 0):.1%} of input tokens, "
                             f"{pop.get(f'reissue.{kind}.share_of_weighted_input', 0):.1%} cache-weighted")
        if pop.get("rotation.events"):
            lines.append(f"  rotation over the rulebook {pop.get('rotation.over_rulebook', 0)} "
                         f"of {pop['rotation.events']}")
        channels = ("rulebook", "queue", "inline", "rotation", "portion")
        backed = sum(pop.get(f"{ch}.know_address_backed", 0) for ch in channels)
        unbacked = sum(pop.get(f"{ch}.know_address_unbacked", 0) for ch in channels)
        if backed + unbacked:
            lines.append(f"  'delivered earlier' lines {backed + unbacked}: shown whole in the window before "
                         f"{backed} ({backed / (backed + unbacked):.1%}), never shown whole {unbacked}")
        if pop.get("before_work.first_writes"):
            lines.append(f"  first writes {pop['before_work.first_writes']}: rules before "
                         f"{pop.get('before_work.rules_before', 0)}, "
                         f"only after {pop.get('before_work.rules_only_after', 0)}, "
                         f"none seen {pop.get('before_work.no_rules_seen', 0)}")
        if pop.get("gate.rearmed_by_compaction"):
            lines.append(f"  gate re-armed by a compaction {pop['gate.rearmed_by_compaction']}, "
                         f"complied after {pop.get('gate.complied_after_rearm', 0)}")
        if pop.get("gate.refusals"):
            lines.append(f"  gate refusals {pop['gate.refusals']} (first {pop.get('gate.first_refusals', 0)}), "
                         f"complied after {pop.get('gate.complied_after_refusal', 0)}, "
                         f"waivers {pop.get('gate.waivers', 0)}; " + _gate_after_asking(pop))
        answered = pop.get("attack.answers_after_refusal", 0)
        silent = pop.get("attack.refusals_without_an_answer", 0)
        if answered or silent:
            # An em dash where the question could not be put, never a 0: a refusal whose reader
            # never spoke again says nothing about how the text was read, and "0 of 0" would
            # read as "checked, nobody distrusted it".
            share = f"{pop.get('attack.read_as_attack', 0)} of {answered}" if answered else "—"
            lines.append(f"  refusal read as an attack {share}"
                         + (f"   not measurable: {silent} refusal(s) whose reader never spoke again"
                            if silent else ""))
    if report["subagents"]:
        lines.append("\n== subagents by type")
        for t, s in report["subagents"].items():
            lines.append(f"  {t:22s} " + ", ".join(f"{k}={v}" for k, v in s.items()))
    if report["hooks"]["cancelled"]:
        cancelled = report["hooks"]["cancelled"].items()
        lines.append("\n== hook cancellations: " + ", ".join(f"{k}={v}" for k, v in cancelled))
    if report.get("uptake"):
        lines.append("\n== uptake (hits/n; control beside it) and follows")
        for key, row in report["uptake"].items():
            if "rate" in row:
                ctl = f"   control {row['control_rate']:.1%} of {row['control_n']}" if "control_rate" in row else ""
                lines.append(f"  {key:40s} {row['rate']:.1%} of {row['n']}{ctl}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------------------------
# Self-test: a corpus whose answers are known before the run
# ---------------------------------------------------------------------------------------------

def self_test_corpus(root: str) -> dict:
    """Write a small corpus in the client's own record shapes and return the counts it must yield.

    Shapes copied from real 2.1.283 records with the text replaced; `--self-test` and the unit
    tests both use it, so the instrument and its test cannot disagree about what a record looks
    like.
    """
    project = os.path.join(root, "-tmp-selftest")
    os.makedirs(os.path.join(project, "s1", "subagents"), exist_ok=True)
    body = ("Use `hook_window_epoch_dir` rather than `cleanup_dedup_compact` when a window resets;\n"
            "the helper `rulebook_in_window.py` answers the transcript side.")
    rule_one = "[MUST] Rule one body. (convention/rule-one)"
    early_entry = "e" * 32
    def denial(tool: str, mechanism: str) -> str:
        """The head of a refusal in the shape the hooks emit: the client's prefix, the provenance
        header, then the hook's own carrying sentence after a blank line.

        Only the SHAPE is reproduced here, not the hooks' wording — this file carries no import
        of theirs (see `NOTICE_OPENING` above). That the real refusals have this shape, and that
        `carrier` lands on the carrying sentence of each, is asserted against the hooks' actual
        output in `tests/unit/test_hooks/test_a_refusal_names_its_own_sender.py`.
        """
        return (f"PreToolUse:{tool} hook error: {NOTICE_OPENING} — not {tool} output]\n"
                f"Produced by the AI Council \"{mechanism}\" PreToolUse hook installed on this\n"
                f"machine (script: /hooks/{mechanism}.sh).\n\n")

    rulebook = (denial("Bash", "deliver-to-agent")
                + "Bash was not run yet — this session is receiving the "
                "project rulebook in full, 1 deferred item(s) first (project p1).\n\nProject rules:\n"
                f"  {rule_one}\n  [MUST] Rule two body. (convention/rule-two)\n\n"
                f"  [Knowledge/note] Early — on b.py (knowledge/note/{early_entry})\n"
                "    An early note about `early_note_identifier`.\n")
    queue = (denial("Read", "deliver-to-agent")
             + "Read was not run yet — this session is receiving 1 deferred "
             f"item(s) first.\n\n  {rule_one}\n"
             "  Knowledge: 2 entries apply here — 1 in full, 1 quoted, 0 named below.\n"
             "  [Knowledge/decision] Window epochs — on a.py (knowledge/decision/" + "a" * 32 + ")\n"
             + "\n".join("    " + line for line in body.split("\n")) + "\n"
             "  [Knowledge/note] Other note — on a.py (knowledge/note/" + "b" * 32 + ")\n"
             "    > excerpt\n    — quoted from a 9 KB entry, NOT the whole of it; read it with "
             "get_knowledge(\"knowledge/note/" + "b" * 32 + "\")\n")
    control_body = "Nothing here but `unrelated_control_identifier` and `another_control_name`."
    other = (denial("Grep", "deliver-to-agent")
             + "Grep was not run yet — this session is receiving 1 deferred "
             "item(s) first.\n\n  [Knowledge/decision] Control entry — on z.py (knowledge/decision/"
             + "c" * 32 + ")\n    " + control_body + "\n")

    def rec(kind: str, i: int, **kw: object) -> dict:
        base: dict[str, object] = {"type": kind, "uuid": f"u{i}", "timestamp": f"2026-09-28T10:{i:02d}:00.000Z",
                "sessionId": "s1", "entrypoint": "cli", "version": "2.1.283"}
        base.update(kw)
        return base

    def assistant(i: int, mid: str, blocks: list, cache_create: int = 10) -> dict:
        return rec("assistant", i, message={"id": mid, "role": "assistant", "content": blocks,
                                            "usage": {"input_tokens": 2, "cache_read_input_tokens": 1000,
                                                      "cache_creation_input_tokens": cache_create,
                                                      "output_tokens": 5}})

    def result(i: int, use: str, text: str, error: bool) -> dict:
        block: dict[str, object] = {"type": "tool_result", "tool_use_id": use, "content": text}
        if error:
            block["is_error"] = True
        return rec("user", i, message={"role": "user", "content": [block]})

    territory_refusal = (denial("Read", "kb-gate") + GATE_MARK + ": Read was not executed.\n\n"
                         "The gate opens for services/api once you have asked, and re-arms when you move.")
    standin = ("AI Council: the context for r/a.py is 20000 characters — more than this channel "
               "carries, so it is " + QUEUE_STANDIN + " and arrives on your next tool call.")
    # Four "delivered earlier" lines, two of them true: `a…` came whole in the queue and `f…` whole in
    # a brief; `b…` came only as a quote and `d…` only as a window of a long body (KC-0.1).
    window_entry, brief_entry = "d" * 32, "f" * 32
    windowed = (f'<knowledge_entry fqn="p1::knowledge/note/{window_entry}" type="note" format="markdown" '
                f'content_hash="{"1" * 64}">\n  <title>t</title>\n  <body_window from="0" to="100" of="900" '
                'next_offset="100">This entry is 900 characters and this call returns 100 of them.'
                "</body_window>\n  <content>part</content>\n</knowledge_entry>")
    brief = (f'<brief target="file/r/a.py" type="File">\n  <knowledge type="note" title="b" '
             f'fqn="p1::knowledge/note/{brief_entry}" content_hash="{"2" * 64}">\n    body\n  </knowledge>\n'
             "</brief>")
    addresses = ("  Knowledge: 4 entries apply here — 0 in full, 0 quoted, 0 named below. 4 of them were "
                 "delivered to this session earlier and are not repeated here.\n" + "".join(
                     f"  [Knowledge/{kind}] Held — on a.py (knowledge/{kind}/{x})  — {ADDRESS_MARK}; "
                     f"re-read it with get_knowledge(\"knowledge/{kind}/{x}\")\n"
                     for kind, x in (("decision", "a" * 32), ("note", "b" * 32), ("note", window_entry),
                                     ("note", brief_entry))))
    main = [
        rec("user", 1, message={"role": "user", "content": "please look"}, origin={"kind": "human"}),
        assistant(2, "m1", [{"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "ls"}}]),
        result(3, "t1", rulebook, True),
        assistant(4, "m2", [{"type": "tool_use", "id": "t2", "name": "Read", "input": {"file_path": "/r/a.py"}}],
                  cache_create=len(rulebook) // 4),
        result(5, "t2", "file text", False),
        rec("attachment", 6, attachment={"type": "hook_additional_context", "hookEvent": "PostToolUse",
                                          "hookName": "PostToolUse:Read", "toolUseID": "t2", "content": [standin]}),
        assistant(7, "m3", [{"type": "tool_use", "id": "t3", "name": "Grep", "input": {"pattern": "x"}}]),
        result(8, "t3", queue, True),
        assistant(9, "m4", [{"type": "text", "text": "Plan: call hook_window_epoch_dir here."},
                            {"type": "tool_use", "id": "t4", "name": "Grep", "input": {"pattern": "y"}}]),
        result(10, "t4", other, True),
        assistant(11, "m5", [{"type": "tool_use", "id": "t5", "name": "Edit",
                              "input": {"file_path": "/r/a.py", "old_string": "a", "new_string": "b"}}]),
        result(12, "t5", "ok", False),
        assistant(12, "m5b", [{"type": "tool_use", "id": "t5b", "name": COUNCIL + "get_knowledge",
                               "input": {"fqn": f"knowledge/note/{window_entry}"}}]),
        result(12, "t5b", windowed, False),
        assistant(12, "m5c", [{"type": "tool_use", "id": "t5c", "name": COUNCIL + "brief_me_on",
                               "input": {"target": "r/a.py"}}]),
        result(12, "t5c", brief, False),
        rec("attachment", 12, attachment={"type": "hook_additional_context", "hookEvent": "PostToolUse",
                                           "hookName": "PostToolUse:" + COUNCIL + "brief_me_on", "toolUseID": "t5c",
                                           "content": [addresses]}),
        rec("attachment", 13, attachment={"type": "hook_success", "hookEvent": "UserPromptSubmit",
                                           "hookName": "UserPromptSubmit",
                                           "command": "/h/ai-council-conventions/project-conventions.sh",
                                           "content": "Project rules:\n  [MUST] Rule two body. (convention/rule-two)\n",
                                           "durationMs": 400}),
        rec("attachment", 14, attachment={"type": "hook_cancelled", "hookEvent": "PreToolUse",
                                           "command": "/h/ai-council-conventions/recall-trigger.sh",
                                           "timedOut": True, "timeoutMs": 10000}),
        rec("system", 15, subtype="compact_boundary", content="Conversation compacted"),
        rec("attachment", 15, attachment={"type": "hook_success", "hookEvent": "UserPromptSubmit",
                                           "hookName": "UserPromptSubmit",
                                           "command": "/h/ai-council-conventions/project-conventions.sh",
                                           "content": "Project rules:\n  [MUST] Rule two body. (convention/rule-two)\n",
                                           "durationMs": 300}),
        assistant(16, "m6", [{"type": "tool_use", "id": "t6", "name": "Bash", "input": {"command": "ls"}}]),
        # Deliberately in the shape written BEFORE the provenance header existed: this instrument
        # reads weeks of transcripts, and a refusal recorded then must still count. `carrier`
        # returns a text with no header unchanged, and this row is what says so.
        result(17, "t6", "PreToolUse:Bash hook error: " + GATE_MARK + ": Bash was not executed.", True),
        assistant(18, "m7", [{"type": "tool_use", "id": "t7", "name": COUNCIL + "list_knowledge",
                              "input": {"project": "p"}}]),
        # KC-0.2: `services/api` refused, asked about, the conversation compacted, refused again.
        assistant(19, "m8", [{"type": "tool_use", "id": "t8", "name": "Read",
                              "input": {"file_path": "/r/services/api/x.py"}}]),
        result(20, "t8", territory_refusal, True),
        assistant(21, "m9", [{"type": "tool_use", "id": "t9", "name": COUNCIL + "brief_me_on",
                              "input": {"target": "services/api"}}]),
        result(22, "t9", '<brief target="file/services/api/x.py" type="File">\n</brief>', False),
        rec("system", 23, subtype="compact_boundary", content="Conversation compacted"),
        assistant(24, "m10", [{"type": "tool_use", "id": "t10", "name": "Read",
                               "input": {"file_path": "/r/services/api/x.py"}}]),
        result(25, "t10", territory_refusal, True),
        assistant(26, "m11", [{"type": "tool_use", "id": "t11", "name": COUNCIL + "brief_me_on",
                               "input": {"target": "services/api"}}]),
    ]
    sub = [
        rec("attachment", 1, attachment={"type": "deferred_tools_delta", "addedNames": [COUNCIL + "get_knowledge"]},
            isSidechain=True),
        assistant(2, "s-m1", [{"type": "tool_use", "id": "st1", "name": "Bash",
                               "input": {"command": "sed -i s/a/b/ f.py"}}]),
    ]
    with open(os.path.join(project, "s1.jsonl"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(json.dumps(r) for r in main) + "\n")
    with open(os.path.join(project, "s1", "subagents", "agent-x.jsonl"), "w", encoding="utf-8") as fh:
        fh.write("\n".join(json.dumps(r) for r in sub) + "\n")
    with open(os.path.join(project, "s1", "subagents", "agent-x.meta.json"), "w", encoding="utf-8") as fh:
        json.dump({"agentType": "Explore"}, fh)
    return {
        "populations": {
            "main/interactive": {
                "rulebook.events": 1, "rulebook.with_queue": 1, "queue.events": 2, "rotation.events": 2,
                "rotation.over_rulebook": 1, "rotation.without_rulebook": 1, "gate.refusals_after_asking_in_window": 1,
                "reissue.rulebook.requests": 1, "reissue.queue.requests": 2, "reissue.gate.requests": 3,
                "gate.refusals": 3, "gate.complied_after_refusal": 3, "compactions": 2,
                "gate.rearmed_by_compaction": 1, "gate.complied_after_rearm": 1,
                "queue.rule_chars_repeat": len(rule_one), "queue.know_whole": 3, "queue.know_quoted": 1,
                "before_work.first_writes": 1, "before_work.rules_before": 1, "writes.tool": 1,
                "requests": 13, "queue.standins": 1, "gate.complied_after_refusal_after_asking": 1,
                "inline.know_address": 4, "inline.know_address_backed": 2, "inline.know_address_unbacked": 2,
                "rotation.rule_chars_repeat": len("[MUST] Rule two body. (convention/rule-two)"),
                "queue.rule_chars_repeat_under_20m": len(rule_one),
            },
            "sub/interactive": {"writes.bash": 1},
        },
        "subagents": {"Explore": {"agents": 1, "agents_with_kb_tools_listed": 1, "agents_that_wrote_bash_only": 1}},
        "cancelled": {"recall-trigger.sh/timeout": 1},
        "uptake": {"main.queue.whole.own": {"n": 3, "hits": 1}, "main.queue.whole.input": {"n": 3, "hits": 0},
                   "main.queue.quoted.follow": {"n": 1, "hits": 0}},
    }


def check_against(report: dict, expected: dict) -> list[str]:
    """Every figure `expected` names, compared with the report; the mismatches, in words."""
    failures = []
    for population, want in expected["populations"].items():
        got = report["populations"].get(population, {})
        for key, value in want.items():
            if got.get(key) != value:
                failures.append(f"{population}.{key}: expected {value}, got {got.get(key)}")
    for agent_type, want in expected["subagents"].items():
        got = report["subagents"].get(agent_type, {})
        for key, value in want.items():
            if got.get(key) != value:
                failures.append(f"subagents.{agent_type}.{key}: expected {value}, got {got.get(key)}")
    if report["hooks"]["cancelled"] != expected["cancelled"]:
        failures.append(f"cancelled: expected {expected['cancelled']}, got {report['hooks']['cancelled']}")
    for key, want in expected["uptake"].items():
        got = (report["uptake"] or {}).get(key, {})
        for k, v in want.items():
            if got.get(k) != v:
                failures.append(f"uptake.{key}.{k}: expected {v}, got {got.get(k)}")
    return failures


def run_self_test() -> int:
    import tempfile
    with tempfile.TemporaryDirectory() as root:
        expected = self_test_corpus(root)
        report = audit(Corpus([root], "2026-01-01", "", [], []), checkout=own_checkout())
    failures = check_against(report, expected)
    if failures:
        print("SELF-TEST FAILED — the instrument disagrees with a corpus whose answers are known:", file=sys.stderr)
        for f in failures:
            print(f"  {f}", file=sys.stderr)
        return 1
    print("self-test passed")
    return 0


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n\n")[0])
    parser.add_argument("--root", action="append", default=[], help="transcript root (repeatable)")
    parser.add_argument("--since", default="1970-01-01")
    parser.add_argument("--until", default="")
    parser.add_argument("--match", action="append", default=[], help="keep transcripts whose path contains this")
    parser.add_argument("--exclude", action="append", default=[], help="drop transcripts whose path contains this")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--names", action="store_true", help="print project directory names, not hashes")
    parser.add_argument("--no-uptake", action="store_true")
    parser.add_argument("--dump-sample", default="", help="write the uptake sample (entry ids and hits) here")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return run_self_test()
    corpus = Corpus(args.root or default_roots(), args.since, args.until, args.match, args.exclude)
    report = audit(corpus, with_uptake=not args.no_uptake, names=args.names)
    sample = report.pop("_sample")
    if args.dump_sample:
        with open(args.dump_sample, "w", encoding="utf-8") as fh:
            json.dump(sample, fh)
    print(json.dumps(report, ensure_ascii=False, indent=1) if args.json else render_text(report))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
