/**
 * A defect's body read for its panel (DF-8.2): the text a person wrote (symptom, observed, cause) and
 * the history of its status — the dated `## Status <date>: <before> → <after>` sections that
 * `update_defect` and the page append (`statusSection` in `defect-register.ts`). A section runs to the
 * next heading of its level; any other heading returns to the text.
 */

export interface StatusStep {
  date: string
  from: string
  to: string
  /** The note and the evidence written with the change, as markdown; `''` when none. */
  text: string
}

export interface DefectBody {
  text: string
  history: StatusStep[]
}

const STATUS_HEADING = /^## Status (\d{4}-\d{2}-\d{2}): (.+?) → (.+?)\s*$/
const SECTION_HEADING = /^## /

export function splitDefectBody(content: string): DefectBody {
  const text: string[] = []
  const history: { step: Omit<StatusStep, 'text'>; lines: string[] }[] = []
  let current: string[] = text
  for (const line of content.split('\n')) {
    const status = STATUS_HEADING.exec(line)
    if (status) {
      const lines: string[] = []
      history.push({ step: { date: status[1], from: status[2], to: status[3] }, lines })
      current = lines
    } else {
      if (SECTION_HEADING.test(line)) current = text
      current.push(line)
    }
  }
  return {
    text: text.join('\n').trim(),
    history: history.map(({ step, lines }) => ({ ...step, text: lines.join('\n').trim() })),
  }
}
