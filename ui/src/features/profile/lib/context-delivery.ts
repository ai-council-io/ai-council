import type { ContextDeliveryLimits } from '@/types/api'

/**
 * A person's context-delivery limits (ADR-149): what the AI Council hooks may add to an agent's
 * context on their own. mcp-server applies them to what the hooks deliver
 * (`mcp_server/hook_delivery/person_limits.py`); the gateway validates and stores them; this module
 * only describes them to a person and checks what they type before it is sent.
 *
 * What it does NOT describe: what an agent ASKS for — MCP tool answers keep their own budgets.
 */

/** The smallest non-zero limit — the gateway's `CONTEXT_DELIVERY_MIN_CHARS`. A smaller cap
 *  carries no rule and not even the line that says what was left out. */
export const CONTEXT_DELIVERY_MIN_CHARS = 500

/** The gateway's sanity bound — far above anything a channel carries. */
export const CONTEXT_DELIVERY_MAX_CHARS = 5_000_000

/** The limits in CHARACTERS. The redelivery window is the one setting in minutes (`WINDOW`). */
export type Channel = Exclude<keyof ContextDeliveryLimits, 'knowledge_redelivery_minutes'>

export interface ChannelSpec {
  key: Channel
  title: string
  /** What the channel carries, in the reader's words. */
  what: string
  /** Switched off: what is no longer sent, and which tool the agent can still ask for it. */
  off: string
  /** The channel's own maximum when no personal limit is set; `null` when it has none. */
  ceiling: number | null
  /** What "no limit" means for this channel when it has no maximum of its own. */
  unbounded?: string
  presets: readonly number[]
}

export const NO_LIMITS: ContextDeliveryLimits = {
  rules_per_prompt: null,
  rulebook_at_start: null,
  file_conventions: null,
  file_knowledge: null,
  session_total: null,
  knowledge_redelivery_minutes: null,
}

/**
 * What the two rule channels do inside one context window — the card's claims about the hooks,
 * declared as values so they can be compared with the hooks instead of trusted as prose, the
 * way `HELD_BACK` is. The sentences are selected from the claims, never written beside them:
 * after CD-3 this card went on saying the prompt rules «take turns, so the whole rulebook comes
 * round» and that the rulebook came «once, before its first action» — both written when true.
 *
 * Pinned from the other side by
 * `tests/unit/test_hooks/test_the_profile_card_says_what_the_rule_channels_do.py`, which drives
 * the real `project-conventions.sh` and the delivery hook (`council-hooks deliver-to-agent`) and reads
 * the installer's table.
 */
export const PROMPT_AFTER_RULEBOOK_SENTENCE = {
  'missing-or-changed': 'once it holds the rulebook, a prompt brings only the rules it lacks — those'
    + ' the rulebook had no room for, and those added or changed since',
  'new-or-changed': 'once it holds the rulebook, a prompt brings only rules added or changed since',
  turns: 'they keep taking turns after the rulebook has arrived',
} as const

export type PromptAfterRulebook = keyof typeof PROMPT_AFTER_RULEBOOK_SENTENCE

/** What a prompt brings in a window that holds the rulebook. Measured — see above. */
export const PROMPT_AFTER_RULEBOOK: PromptAfterRulebook = 'missing-or-changed'

export const RULEBOOK_ARRIVES_SENTENCE = {
  'every-window': 'in each context window, and again after its conversation is compacted',
  'once-per-agent': 'and never again',
} as const

export type RulebookArrives = keyof typeof RULEBOOK_ARRIVES_SENTENCE

/** How often the rulebook arrives. Measured — see above. */
export const RULEBOOK_ARRIVES: RulebookArrives = 'every-window'

/** The calls the rulebook arrives before: the delivery hook's matcher in `HOOK_DEFS`. */
export const RULEBOOK_BEFORE = ['Read', 'Bash', 'Edit', 'MultiEdit', 'Write'] as const

/** `Read, Bash or Write` — names joined the way a sentence lists alternatives. */
export function toolList(tools: readonly string[]): string {
  if (tools.length < 2) return tools.join('')
  return `${tools.slice(0, -1).join(', ')} or ${tools[tools.length - 1]}`
}

// Ceilings are the channels' own numbers (what the hooks ask mcp-server's renders for:
// hook_delivery/project_rules.py and file_context.py). They are shown so "no limit" reads as a
// number, not as "unbounded".
export const CHANNELS: readonly ChannelSpec[] = [
  {
    key: 'rules_per_prompt',
    title: 'Rules with every prompt',
    what: 'Project rules added before a prompt. Until the agent holds the rulebook they take turns, a'
      + ' few per prompt, none twice in one context window; '
      + `${PROMPT_AFTER_RULEBOOK_SENTENCE[PROMPT_AFTER_RULEBOOK]}.`,
    off: 'prompts add no rules. The agent can still read any rule with list_conventions.',
    ceiling: 8_000,
    presets: [2_000, 4_000],
  },
  {
    key: 'rulebook_at_start',
    title: 'Rulebook at the start',
    what: `The project rulebook, handed to the agent before its first ${toolList(RULEBOOK_BEFORE)} `
      + `${RULEBOOK_ARRIVES_SENTENCE[RULEBOOK_ARRIVES]}.`,
    off: 'no rulebook arrives. check_conventions_before_editing then returns the project-wide rules'
      + ' with every check, as many as its answer holds, and list_conventions reads them all.',
    ceiling: 180_000,
    presets: [10_000, 30_000, 60_000],
  },
  {
    key: 'file_conventions',
    title: 'Rules for a file',
    what: 'Rules that apply to the file an agent reads or edits.',
    off: 'no rules arrive with a file. The agent can still ask with check_conventions_before_editing'
      + ' or brief_me_on.',
    ceiling: null,
    unbounded: 'every rule that applies arrives',
    presets: [2_000, 4_000, 8_000],
  },
  {
    key: 'file_knowledge',
    title: 'Knowledge for a file',
    what: 'Knowledge entries about the file an agent reads or edits, their titles included.',
    off: 'no knowledge arrives with a file. The agent can still ask with brief_me_on or list_knowledge.',
    ceiling: 12_000,
    presets: [2_000, 4_000, 8_000],
  },
  {
    key: 'session_total',
    title: 'Whole session',
    what: 'Everything above together, for one conversation. When it runs out, the hooks stop adding and say so once.',
    off: 'the hooks add nothing to the conversation. The agent can still ask with its tools.',
    ceiling: null,
    unbounded: 'no total for the conversation',
    presets: [50_000, 100_000, 200_000],
  },
]

export type Mode = 'none' | 'off' | 'limit'

export function modeOf(value: number | null): Mode {
  if (value === null) return 'none'
  return value === 0 ? 'off' : 'limit'
}

/** Why a typed limit cannot be saved, or `null` when it can. */
export function limitError(text: string): string | null {
  const trimmed = text.trim()
  if (!trimmed) return 'Enter a number of characters'
  if (!/^\d+$/.test(trimmed)) return 'Use a whole number of characters'
  const value = Number(trimmed)
  if (value < CONTEXT_DELIVERY_MIN_CHARS) {
    return `Use at least ${formatChars(CONTEXT_DELIVERY_MIN_CHARS)}, or switch it off`
  }
  if (value > CONTEXT_DELIVERY_MAX_CHARS) {
    return `Use at most ${formatChars(CONTEXT_DELIVERY_MAX_CHARS)}`
  }
  return null
}

export interface WorstCase {
  /** Most added to one prompt. */
  prompt: number
  /** Most added to one file read, or `null` when it has no cap. */
  fileRead: number | null
  /** Most added to one conversation, or `null` when it has no cap. */
  session: number | null
}

function capped(limit: number | null, ceiling: number | null): number | null {
  if (limit === null) return ceiling
  return ceiling === null ? limit : Math.min(limit, ceiling)
}

function withinSession(value: number | null, session: number | null): number | null {
  if (session === null) return value
  return value === null ? session : Math.min(value, session)
}

/** The most each road can add under these limits — computed, not estimated. */
export function worstCase(limits: ContextDeliveryLimits): WorstCase {
  const spec = (key: Channel) => CHANNELS.find((c) => c.key === key)?.ceiling ?? null
  const session = limits.session_total
  const prompt = capped(limits.rules_per_prompt, spec('rules_per_prompt')) ?? 0
  const rules = capped(limits.file_conventions, spec('file_conventions'))
  const knowledge = capped(limits.file_knowledge, spec('file_knowledge')) ?? 0
  const fileRead = rules === null ? null : rules + knowledge
  return {
    prompt: withinSession(prompt, session) ?? prompt,
    fileRead: withinSession(fileRead, session),
    session,
  }
}

/** Thousands separated by a narrow no-break space, the way the rest of the page prints counts. */
export function formatChars(value: number): string {
  return value.toLocaleString('en-US').replace(/,/g, '\u202f')
}

/** graph-service's and the gateway's bound on the redelivery window: one day. */
export const REDELIVERY_WINDOW_MAX_MINUTES = 1_440

/** The installation's window on a default install. The page cannot see what an administrator
 *  set, so it says "unless changed" rather than stating the number as fact. */
export const DEFAULT_REDELIVERY_WINDOW_MINUTES = 20

/**
 * What a reader is handed about an entry the server held back — the card's one CLAIM about the
 * hook's behaviour, declared as a value so it can be compared with that behaviour instead of
 * being trusted as prose.
 *
 * The sentence is selected from the claim, never written beside it: this card said «The agent
 * gets its address instead and can reopen it» for three weeks after the hook had stopped
 * printing any address, and both halves had been true when somebody typed them. ADR-157
 * (2026-09-23) gave each reader a ledger of what it had been shown, and KC-0.1 (2026-09-30) made
 * the withheld set a SUBSET of that ledger — after which the address branch is reached only when
 * the two ledgers disagree.
 *
 * Pinned from the other side by `tests/unit/test_hooks/test_the_profile_card_promises_what_the_hook_prints.py`,
 * which runs the real file render (`mcp_server.hook_delivery.file_context`) over a withheld entry and compares what it printed with
 * the value below.
 */
export const HELD_BACK_SENTENCE = {
  nothing:
    'While the agent still holds it in this conversation it is not repeated at all — not even as'
    + " an address. It arrives in full again once the window passes, once the entry is edited, or"
    + " after the agent's conversation is compacted.",
  address: 'The agent gets its address instead and can reopen it.',
} as const

export type HeldBackOutcome = keyof typeof HELD_BACK_SENTENCE

/** Measured, not believed — see `HELD_BACK_SENTENCE`. */
export const HELD_BACK: HeldBackOutcome = 'nothing'

/**
 * The one setting in MINUTES (ADR-157): how long an entry an agent was already shown in full is
 * not sent to it again. It caps nothing, so it has no part in the worst-case figures.
 */
export const WINDOW = {
  key: 'knowledge_redelivery_minutes',
  title: 'Knowledge already sent',
  what: `How long an entry an agent was already shown in full is not sent to it again. ${HELD_BACK_SENTENCE[HELD_BACK]}`,
  presets: [20, 60, 90, 120],
} as const

export type WindowMode = 'installation' | 'minutes' | 'always'

export function windowModeOf(value: number | null): WindowMode {
  if (value === null) return 'installation'
  return value === 0 ? 'always' : 'minutes'
}

/** Why typed minutes cannot be saved, or `null` when they can. 0 is its own choice ("Every time"). */
export function windowError(text: string): string | null {
  const trimmed = text.trim()
  if (!trimmed) return 'Enter a number of minutes'
  if (!/^\d+$/.test(trimmed)) return 'Use a whole number of minutes'
  const value = Number(trimmed)
  if (value < 1) return 'Use at least 1 minute, or choose Every time'
  if (value > REDELIVERY_WINDOW_MAX_MINUTES) {
    return `Use at most ${formatChars(REDELIVERY_WINDOW_MAX_MINUTES)} minutes (a day)`
  }
  return null
}
