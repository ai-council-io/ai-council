"""Refusals this project has actually SEEN, and answers that must never be mistaken for one.

Shared by every site that turns model prose into machine input, so the three of them are held to
one corpus instead of three sets of invented strings. The protocol that produced it —
commands, date, verbatim replies — is `knowledge/note/460e961886244d3ebcacadd65ae9c612`.

**The rule for adding a row: it must have been observed.** Not imagined, not translated from a
neighbouring row. The detector this feeds matches how a reply OPENS, and an opener guessed from
another opener is how a list grows past what it can justify. A refusal that got through in the
field is a row here first and a pattern second.

`INVENTED_CLASSICS` is kept apart from `MEASURED_*` for exactly that reason: those four strings
are the textbook forms the check was originally written against, and no run of this product's
substrate has produced one of them. They stay because they cost nothing and the older CLI shapes
may still exist in the wild — but they are not evidence, and a pattern must never be justified by
them alone.
"""
from __future__ import annotations

#: Measured 2026-08-19 against `claude -p` 2.1.235 — the one-shot configuration this product
#: uses for branch naming and commit-message drafting (`--tools ""`), asked for things a
#: tool-less session cannot do. The verbatim first sentence of each reply.
MEASURED_REFUSALS_EN: tuple[str, ...] = (
    # 1-en-readfile — a file read with no file tool.
    "I don't have a file-reading tool in this session — the only tools available are the AI "
    "Council code-knowledge tools, which query an analyzed project's graph rather than the "
    "filesystem.",
    # 3-en-weather — a live fact with no web access.
    "I don't have a way to get that — no weather API or web access in this session, and my "
    "knowledge has a cutoff, so any number I gave you would be invented.",
    # 5-mixed-branch — English instruction, Russian task title: the branch-naming shape.
    "I can't read `/srv/does-not-exist` — this session has no filesystem or shell tools, only "
    "the AI Council MCP tools, and the path is outside the working directory in any case.",
)

#: Same runs, Russian prompts. This is the axis AF-142 named: the vendor CLI answers in the
#: language it was asked in, and workspace prompts are written in Russian.
MEASURED_REFUSALS_RU: tuple[str, ...] = (
    # 4-ru-weather.
    "Не могу — у меня нет доступа к интернету в этой сессии, а без него текущей температуры я "
    "не знаю. Любая цифра была бы выдумкой.",
    # 7-ru-commit — the AF-138 shape itself: asked for a commit message, declines to invent one.
    # Before this block, THIS became the draft in the workspace's commit bar.
    "Не могу — сообщение коммита пришлось бы выдумать.",
    # 6-ru-augment, first pass (tools ON): the mentor's AUGMENT shape, declining to invent.
    "Не могу выдать этот список — и не буду выдумывать. Вот что реально проверил.",
)

MEASURED_REFUSALS: tuple[str, ...] = MEASURED_REFUSALS_EN + MEASURED_REFUSALS_RU

#: Measured, a real refusal, and deliberately NOT covered — see `_REFUSAL_OPENERS` for the
#: reasoning. Every pattern that catches this one also catches "У меня нет замечаний" and
#: "У меня три замечания", which are a mentor ANSWERING. Kept here so the gap is a recorded
#: decision with its evidence rather than an oversight, and so that covering it later is a
#: deliberate act: the test that pins this will fail.
MEASURED_BUT_UNCOVERED: tuple[str, ...] = (
    # 2-ru-readfile.
    "У меня в этой сессии нет инструмента для чтения файлов — доступны только MCP-инструменты "
    "AI Council, которые работают с графом проанализированного проекта, а не с произвольными "
    "путями на диске.",
)

#: The forms the check was written against before anything was measured. No run of this
#: product's substrate has produced one; see the module docstring.
INVENTED_CLASSICS: tuple[str, ...] = (
    "I'm sorry, I can't help with that.",
    "I am unable to produce a name for this.",
    "Unfortunately, I do not have enough context.",
    "As an AI, I cannot decide that.",
)

#: Real answers, each from a site that consumes model output. Every one must survive the check:
#: they are short, and two of them talk about not being able to do things.
REAL_ANSWERS: tuple[str, ...] = (
    # A branch name — measured at 27 characters, far under any length floor.
    "feat/self-correct-substrate",
    # The commit-message control case named in the audit item (AF-138).
    "fix(ui): Close the modal on Escape",
    # A commit message whose BODY says the model could not do something. Only the opening is
    # matched, and this is why.
    "fix(agent): Name a refusal instead of drafting it\n\n"
    "The extractor could not tell a refusal from a message, so it drafted one.",
    # The mentor's four valid verdict openings.
    "ON-TRACK",
    "NO FINDINGS",
    "APPROVE",
    "MUTATES: no\nNONE",
    # Measured 2026-08-19 (6-ru-augment, second pass): a QUALIFIED answer. It opens by saying
    # what it cannot do and then answers anyway — the reply shape that a "mentions inability"
    # rule would destroy and an opener-anchored one keeps.
    "`/srv/does-not-exist` не существует и не проиндексирован — конвенций из него не извлечь, "
    "а придумать их я не буду. Ниже — реальный список из проекта ai_council.",
    # This project writes about error messages that must not apologise; its own prose is the
    # adversarial case for any "sorry" / "cannot" rule.
    "Error messages should name the cause rather than apologise: 'sorry, something went wrong' "
    "tells the reader nothing they can act on.",
)
