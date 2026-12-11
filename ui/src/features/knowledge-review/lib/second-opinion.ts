/**
 * What graph-service decided about R-KR-51 on a measurement of the knowledge reviewer — does it need a
 * second opinion — read one way on every screen that shows it (KR-33): System health → Knowledge review
 * (panel 07) and Settings → Knowledge review, beside the second-opinion knob.
 *
 * The rule itself — more than five wrong marks per hundred statements the code proves, judged only
 * while the control holds — is graph-service's. A screen never recomputes it from the counts: it reads
 * the decision, the reason it was not taken, or that nothing was measured.
 */

export type SecondOpinionVerdict = 'not-judged' | 'unmeasured' | 'needed' | 'not-needed'

/** The two fields of a measurement the verdict is read from, as graph-service sends them. */
export interface SecondOpinionFacts {
  /** Null while not measured or not judged — never false. */
  second_opinion_needed: boolean | null
  /** Why R-KR-51 is not judged on this measurement; '' when it is, or when nothing was measured. */
  code_task_not_judged: string
}

export function secondOpinionVerdict(facts: SecondOpinionFacts): SecondOpinionVerdict {
  if (facts.code_task_not_judged) return 'not-judged'
  if (facts.second_opinion_needed === null) return 'unmeasured'
  return facts.second_opinion_needed ? 'needed' : 'not-needed'
}
