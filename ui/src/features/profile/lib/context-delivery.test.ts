import { describe, expect, it } from 'vitest'
import {
  CHANNELS,
  CONTEXT_DELIVERY_MIN_CHARS,
  HELD_BACK,
  HELD_BACK_SENTENCE,
  NO_LIMITS,
  PROMPT_AFTER_RULEBOOK,
  PROMPT_AFTER_RULEBOOK_SENTENCE,
  REDELIVERY_WINDOW_MAX_MINUTES,
  RULEBOOK_ARRIVES,
  RULEBOOK_ARRIVES_SENTENCE,
  RULEBOOK_BEFORE,
  WINDOW,
  limitError,
  modeOf,
  toolList,
  windowError,
  windowModeOf,
  worstCase,
} from './context-delivery'

describe('context-delivery limits (ADR-149)', () => {
  it('describes every limit the server stores, once', () => {
    expect([...CHANNELS.map((c) => c.key), WINDOW.key].sort()).toEqual(Object.keys(NO_LIMITS).sort())
  })

  it('reads null as no limit, zero as off, anything else as a limit', () => {
    expect(modeOf(null)).toBe('none')
    expect(modeOf(0)).toBe('off')
    expect(modeOf(2000)).toBe('limit')
  })

  it('refuses what no channel can honour, and nothing else', () => {
    expect(limitError('')).toMatch(/number/)
    expect(limitError('12.5')).toMatch(/whole number/)
    expect(limitError(String(CONTEXT_DELIVERY_MIN_CHARS - 1))).toMatch(/at least 500/)
    expect(limitError('9999999')).toMatch(/at most/)
    expect(limitError(String(CONTEXT_DELIVERY_MIN_CHARS))).toBeNull()
    expect(limitError('8000')).toBeNull()
  })

  it('without limits a file read has no cap, while a prompt keeps its channel maximum', () => {
    expect(worstCase(NO_LIMITS)).toEqual({ prompt: 8000, fileRead: null, session: null })
  })

  it('adds the two file channels, and caps every figure by the session total', () => {
    const limits = {
      ...NO_LIMITS, rules_per_prompt: 2000, file_conventions: 3000, file_knowledge: 4000,
    }
    expect(worstCase(limits)).toEqual({ prompt: 2000, fileRead: 7000, session: null })
    expect(worstCase({ ...limits, session_total: 5000 })).toEqual({
      prompt: 2000, fileRead: 5000, session: 5000,
    })
  })

  it('knowledge without a limit still counts at its channel maximum', () => {
    expect(worstCase({ ...NO_LIMITS, file_conventions: 1000 }).fileRead).toBe(13000)
  })

  it('off means nothing on that road', () => {
    expect(worstCase({ ...NO_LIMITS, rules_per_prompt: 0 }).prompt).toBe(0)
    expect(
      worstCase({ ...NO_LIMITS, file_conventions: 0, file_knowledge: 0 }).fileRead,
    ).toBe(0)
  })
})

/*
  The sentence half of two pairs. `test_the_profile_card_says_what_the_rule_channels_do.py` holds
  `PROMPT_AFTER_RULEBOOK`, `RULEBOOK_ARRIVES` and `RULEBOOK_BEFORE` against what the real hooks
  do; nothing there can see whether a channel's `what` is the sentence those claims select. Every
  expectation is read off the map a claim indexes, so none restates the wording.
*/
describe('what the two rule channels do in one context window (CD-3)', () => {
  const channel = (key: string) => CHANNELS.find((c) => c.key === key)!

  it('says what a prompt brings once the rulebook has arrived, as its claim selects', () => {
    const { what } = channel('rules_per_prompt')
    expect(what).toContain(PROMPT_AFTER_RULEBOOK_SENTENCE[PROMPT_AFTER_RULEBOOK])
    for (const [claim, sentence] of Object.entries(PROMPT_AFTER_RULEBOOK_SENTENCE)) {
      if (claim !== PROMPT_AFTER_RULEBOOK) expect(what).not.toContain(sentence)
    }
  })

  it('says how often the rulebook arrives, as its claim selects, and before which calls', () => {
    const { what } = channel('rulebook_at_start')
    expect(what).toContain(RULEBOOK_ARRIVES_SENTENCE[RULEBOOK_ARRIVES])
    for (const [claim, sentence] of Object.entries(RULEBOOK_ARRIVES_SENTENCE)) {
      if (claim !== RULEBOOK_ARRIVES) expect(what).not.toContain(sentence)
    }
    expect(what).toContain(toolList(RULEBOOK_BEFORE))
  })

  it('names, for each channel switched off, a tool that still reaches what it carried', () => {
    expect(channel('rulebook_at_start').off).toContain('check_conventions_before_editing')
    expect(channel('rules_per_prompt').off).toContain('list_conventions')
    expect(channel('file_conventions').off).toContain('check_conventions_before_editing')
    expect(channel('file_knowledge').off).toContain('brief_me_on')
    for (const spec of CHANNELS) {
      expect(spec.off, `${spec.key} sends the reader to a tool that does not carry its text`)
        .not.toMatch(spec.key === 'file_knowledge' ? /list_conventions/ : /list_knowledge/)
    }
  })

  it('lists tool names the way a sentence does', () => {
    expect(toolList(['Read'])).toBe('Read')
    expect(toolList(['Read', 'Write'])).toBe('Read or Write')
    expect(toolList(['Read', 'Bash', 'Write'])).toBe('Read, Bash or Write')
  })
})

describe('the redelivery window (ADR-157)', () => {
  it('reads null as the installation, zero as every time, anything else as minutes', () => {
    expect(windowModeOf(null)).toBe('installation')
    expect(windowModeOf(0)).toBe('always')
    expect(windowModeOf(60)).toBe('minutes')
  })

  it('takes whole minutes from one to a day, and nothing else', () => {
    expect(windowError('')).toMatch(/minutes/)
    expect(windowError('1.5')).toMatch(/whole number/)
    expect(windowError('0')).toMatch(/Every time/)
    expect(windowError(String(REDELIVERY_WINDOW_MAX_MINUTES + 1))).toMatch(/at most/)
    expect(windowError('1')).toBeNull()
    expect(windowError(String(REDELIVERY_WINDOW_MAX_MINUTES))).toBeNull()
  })

  it('caps nothing, so it leaves every worst-case figure alone', () => {
    expect(worstCase({ ...NO_LIMITS, knowledge_redelivery_minutes: 0 })).toEqual(worstCase(NO_LIMITS))
  })

  /*
    The other half of the pair. `test_the_profile_card_promises_what_the_hook_prints.py` holds
    `HELD_BACK` against what the hook actually prints; nothing there can see whether the card's
    SENTENCE is the one that claim selects — so a `what` rewritten as a literal would promise an
    address again under a flag that says otherwise. Both expectations are read off the map the
    flag indexes, so neither restates the wording.
  */
  it('says about a held-back entry what its own claim selects, and not the other answer', () => {
    expect(WINDOW.what).toContain(HELD_BACK_SENTENCE[HELD_BACK])
    const other = HELD_BACK === 'nothing' ? 'address' : 'nothing'
    expect(WINDOW.what).not.toContain(HELD_BACK_SENTENCE[other])
  })
})
