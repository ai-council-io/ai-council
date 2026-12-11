"""The stand-in's walk and the judges of a leg whose agent hands its model nothing a hook says beside a call
— only a refusal of it (Factory Droid, smoke leg 16zzc, HK-7.38; CodeBuddy Code, 16zzd, HK-7.39).

There the KB gate's refusal, a file's knowledge, the project's rulebook and a recall hint all reach the
model as the refusal of a call, and a refusal that says so is answered by sending the same call again. The
stand-in model (``hermes_leg._model``) walks that path with ``again``; the judges read the model's requests:
which call a refusal answered, by what the call did — an agent may give a call an id of its own (Droid does)
— and whether the hand-over's words, the gate's sentence, the leg's entries and its recall term stand in it.

What it does not do: drive an agent, seed the base or know an agent's tool names — the leg names its shell
and read tools to every judge that needs them.
"""
from __future__ import annotations

import json

import hermes_leg
import leg_context

#: The gate refusal's opening sentence (``council-hooks/src/hooks/kb_gate.rs::PHRASE``).
GATE_PHRASE = "BLOCKED by the AI Council KB-first gate"
#: The sentence a hand-over's refusal is recognised by (``council-hooks/src/drain.rs::PHRASE``), and the
#: words that say the text before them is the project's whole rulebook (``drain::what_it_is``).
HANDOVER = "was not run yet — this session is receiving"
WHOLE_RULEBOOK = "That text is the project's own rulebook, delivered whole"
#: What a refusal says when the call is to be sent again as it was: the hand-over's (``drain.rs``), and the
#: gate's for an answer queued whole (``kb_gate_text.rs``).
SEND_AGAIN = ("the same call, sent again, goes through", "Send the same call again")
#: How often the stand-in sends one call again: a hook that refuses every call must not hold the run forever.
AGAIN_MAX = 2


def call(call_id: str, name: str, arguments: dict, said: str | None = None) -> dict:
    """One call, with ``said`` as the model's own text beside it."""
    return {"role": "assistant", "content": said, "tool_calls": [{
        "id": call_id, "type": "function", "function": {"name": name, "arguments": json.dumps(arguments)}}]}


def said(term: str, uses: int) -> str | None:
    """The model's own text naming ``term`` ``uses`` times, or none without a term."""
    return " ".join([f"{term} matters here."] * uses) if term else None


def sent(messages: list[dict]) -> list[tuple[str, str]]:
    """Every call the model made, as the agent sends it back: its tool and its arguments."""
    return [(made.get("function", {}).get("name", ""), str(made.get("function", {}).get("arguments", "")))
            for message in messages for made in message.get("tool_calls") or []]


def again(messages: list[dict]) -> dict | None:
    """The last call sent again as it was, when its answer says to — at most ``AGAIN_MAX`` times in a row.
    The answer is read word by word: the hand-over wraps its lines inside the sentence."""
    answered = [message for message in messages if message.get("role") == "tool"]
    text = " ".join("".join(leg_context.strings(answered[-1].get("content"))).split()) if answered else ""
    made = sent(messages)
    if not made or not any(words in text for words in SEND_AGAIN):
        return None
    in_a_row = len(made) - next((i + 1 for i in range(len(made) - 1, -1, -1) if made[i] != made[-1]), 0)
    if in_a_row > AGAIN_MAX:
        return None
    return call(f"call_a{len(made)}", made[-1][0], json.loads(made[-1][1] or "{}"))


def calls_of(requests: list[dict], name: str, needle: str) -> set[str]:
    """The ids of the calls of ``name`` whose arguments hold ``needle``, found by what they do."""
    return {made.get("id", "") for body in requests for message in body.get("messages", [])
            for made in message.get("tool_calls") or [] if made.get("function", {}).get("name") == name
            and needle in str(made.get("function", {}).get("arguments", ""))}


def answers(requests: list[dict]) -> dict[str, str]:
    """Every tool call's answer, by the call's id."""
    return {message.get("tool_call_id", ""): "".join(leg_context.strings(message.get("content")))
            for body in requests for message in body.get("messages", []) if message.get("role") == "tool"}


def gate(requests: list[dict], on_project: bool, shell: tuple[str, str], subject: str) -> str:
    """The verdict on the KB gate: an answer to the ``shell`` call ``(tool, command)`` searching ``subject``
    was the gate's refusal."""
    if not on_project:
        return f"not verified: the smoke gave no analysed project with {subject} for the gate to guard"
    calls = calls_of(requests, *shell)
    found = [text for call_id, text in answers(requests).items() if call_id in calls]
    return hermes_leg._seen(any(GATE_PHRASE in text for text in found), f"the search of {subject} was not "
                            f"refused by the KB gate: {' | '.join(found)[:160]!r}")


def context(requests: list[dict], marker: str, read: tuple[str, str], entries: int) -> str:
    """The verdict on the file's knowledge: every body of the leg's ``entries`` reached the model whole, in
    the hand-over that refused the ``read`` call ``(tool, subject)`` — the model reads nothing beside a call."""
    subject = read[1]
    if not marker:
        return (f"not verified: the smoke gave no analysed project with {subject}, "
                "or Council refused the leg's entries about it")
    reads = calls_of(requests, *read)
    handed = [text for call_id, text in answers(requests).items() if call_id in reads and HANDOVER in text]
    missing = [n for n in range(entries) if not any(f"{marker}-end-{n}" in text for text in handed)]
    return hermes_leg._seen(not missing, f"the bodies of the leg's entries {missing} on {subject} did not reach "
                                         "the model whole in a hand-over refusing its read")


def rulebook(requests: list[dict], on_project: bool, agent: str) -> str:
    """The verdict on the hand-over: one call's answer was the refusal that carries the project's rulebook
    whole, and only one — a hand-over the agent's record does not confirm is handed over again."""
    if not on_project:
        return "not verified: the smoke gave no analysed project whose rulebook the hook could hand over"
    handed = sorted(call_id for call_id, text in answers(requests).items()
                    if HANDOVER in text and WHOLE_RULEBOOK in text)
    if len(handed) > 1:
        return (f"the rulebook was handed over {len(handed)} times ({', '.join(handed)}): {agent}'s record did "
                "not confirm the first hand-over, so the hook handed it over again")
    return hermes_leg._seen(len(handed) == 1, "no call's answer carried the project's rulebook: "
                                              "the deliver-to-agent hook did not hand it over")


def recall(requests: list[dict], term: str, fqn: str, agent: str) -> str:
    """The verdict on recall: a refusal handed the model the hint naming the leg's term and its entry —
    the model reads nothing beside a call, so the hint must arrive as a hand-over."""
    if not term:
        return ("not verified: the smoke gave no analysed project, Council refused the leg's recall entry, or "
                "the base did not answer its term in time")
    hinted = [text for text in answers(requests).values() if HANDOVER in text
              and f'[Recall] You have used "{term}"' in text and f'get_knowledge("{fqn}")' in text]
    return hermes_leg._seen(bool(hinted), f"no refusal handed the model a hint naming {term} and {fqn}: the recall "
                                          f"hook did not count the agent's own words in {agent}'s record, or said "
                                          "the hint beside the call, which reaches nothing")
