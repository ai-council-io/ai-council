/**
 * Shared types + parser for the Mode-5 ``AskUserQuestion`` payload, used by both
 * the workspace task stream and the AI Chat. Kept separate from the component
 * (`AskUserQuestionCard.tsx`) so the component file only exports a component
 * (react-refresh / fast-refresh friendliness).
 */

export type QuestionOption = { label: string; description?: string }
export type StructuredQuestion = {
  question: string
  header?: string
  options?: QuestionOption[]
  multiSelect?: boolean
}

/** Sentinel option label for the free-text "Other…" escape hatch. */
export const OTHER_LABEL = '__other__'

/** Parse the structured ``kind:question`` payload carried as JSON in a
 *  ``question_raised`` event's ``question`` field. Returns the questions array,
 *  or ``null`` for a non-structured / legacy free-text question. */
export function parseStructuredQuestions(raw: string): StructuredQuestion[] | null {
  try {
    const parsed: unknown = JSON.parse(raw)
    if (parsed && typeof parsed === 'object') {
      const p = parsed as Record<string, unknown>
      if (p.kind === 'question' && Array.isArray(p.questions)) {
        return p.questions as StructuredQuestion[]
      }
    }
  } catch {
    // not JSON — a legacy free-text question, handled by the caller
  }
  return null
}
