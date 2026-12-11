import { useState } from 'react'
import { Check, Send } from 'lucide-react'
import { cn } from '@/lib/utils'
import { AnsweredQuestions } from './AnsweredQuestions'
import { OTHER_LABEL, type StructuredQuestion } from './ask-user-question'

/**
 * Shared renderer for a Mode-5 ``AskUserQuestion`` (structured ``kind:question``
 * payload). Used by BOTH the workspace task stream and the AI Chat so the human
 * Q&A surface looks and behaves identically across the two — the convergence the
 * bridge re-architecture is about. Pure presentation: the caller owns transport
 * (``onAnswer(questionId, answerJson)`` → the ``answer_question`` envelope).
 *
 * The submitted answer is ``JSON.stringify({ answers: { questionText: label } })``
 * — exactly the wire form ``can_use_tool_dispatch._parse_answers`` expects.
 */
export function AskUserQuestionCard({
  questionId,
  questions,
  resolution,
  onAnswer,
}: {
  questionId: string
  questions: StructuredQuestion[]
  /** Set once the user has answered — renders the resolved badge instead of
   *  the inputs (so a re-render / reload doesn't re-prompt). */
  resolution?: string
  onAnswer?: (questionId: string, answer: string) => void
}) {
  // Per-question selection: a set of chosen labels (+ optional free-text "other").
  const [selected, setSelected] = useState<Record<number, Set<string>>>({})
  const [other, setOther] = useState<Record<number, string>>({})
  const isResolved = resolution !== undefined

  function toggle(qi: number, label: string, multi: boolean) {
    setSelected((prev) => {
      const cur = new Set(prev[qi] ?? [])
      if (multi) {
        if (cur.has(label)) cur.delete(label)
        else cur.add(label)
      } else {
        cur.clear()
        cur.add(label)
      }
      return { ...prev, [qi]: cur }
    })
  }

  function buildAnswers(): Record<string, string> {
    const answers: Record<string, string> = {}
    questions.forEach((q, qi) => {
      const chosen = [...(selected[qi] ?? [])].filter((l) => l !== OTHER_LABEL)
      const otherText = (selected[qi]?.has(OTHER_LABEL) ? other[qi] : '')?.trim()
      const parts = [...chosen]
      if (otherText) parts.push(otherText)
      answers[q.question] = parts.join(', ')
    })
    return answers
  }

  const allAnswered = questions.every(
    (_, qi) =>
      (selected[qi]?.size ?? 0) > 0 &&
      (!selected[qi]?.has(OTHER_LABEL) || (other[qi] ?? '').trim().length > 0),
  )

  if (isResolved) {
    return <AnsweredQuestions questionId={questionId} questions={questions} resolution={resolution} />
  }

  return (
    <div className="space-y-4">
      {questions.map((q, qi) => {
        const multi = Boolean(q.multiSelect)
        const sel = selected[qi] ?? new Set<string>()
        return (
          <div key={qi} className="space-y-1.5" data-testid={`question-block-${qi}`}>
            {q.header ? (
              <div className="font-mono text-[10px] uppercase tracking-[0.18em] text-emerald-700/80 dark:text-emerald-300/80">
                {q.header}
              </div>
            ) : null}
            <p className="text-sm text-foreground/90">{q.question}</p>
            <div className="space-y-1 pt-0.5">
              {(q.options ?? []).map((opt) => {
                const active = sel.has(opt.label)
                return (
                  <button
                    key={opt.label}
                    type="button"
                    data-testid={`opt-${qi}-${opt.label}`}
                    onClick={() => toggle(qi, opt.label, multi)}
                    className={cn(
                      'w-full text-left flex items-start gap-2 px-2 py-1.5 rounded-sm border transition-colors',
                      active
                        ? 'border-emerald-500/70 bg-emerald-500/10'
                        : 'border-border/50 hover:border-emerald-500/40 hover:bg-emerald-500/5',
                    )}
                  >
                    <span
                      className={cn(
                        'mt-0.5 flex h-3.5 w-3.5 shrink-0 items-center justify-center border',
                        multi ? 'rounded-[2px]' : 'rounded-full',
                        active
                          ? 'border-emerald-500 bg-emerald-500 text-white'
                          : 'border-muted-foreground/40',
                      )}
                    >
                      {active ? <Check className="h-2.5 w-2.5" /> : null}
                    </span>
                    <span className="min-w-0">
                      <span className="block text-[13px] text-foreground/90">{opt.label}</span>
                      {opt.description ? (
                        <span className="block text-[11px] text-muted-foreground/70">
                          {opt.description}
                        </span>
                      ) : null}
                    </span>
                  </button>
                )
              })}
              {/* Other — free-text escape hatch */}
              <button
                type="button"
                data-testid={`opt-${qi}-other`}
                onClick={() => toggle(qi, OTHER_LABEL, multi)}
                className={cn(
                  'w-full text-left flex items-center gap-2 px-2 py-1.5 rounded-sm border transition-colors',
                  sel.has(OTHER_LABEL)
                    ? 'border-emerald-500/70 bg-emerald-500/10'
                    : 'border-border/50 hover:border-emerald-500/40 hover:bg-emerald-500/5',
                )}
              >
                <span
                  className={cn(
                    'flex h-3.5 w-3.5 shrink-0 items-center justify-center border',
                    multi ? 'rounded-[2px]' : 'rounded-full',
                    sel.has(OTHER_LABEL)
                      ? 'border-emerald-500 bg-emerald-500 text-white'
                      : 'border-muted-foreground/40',
                  )}
                >
                  {sel.has(OTHER_LABEL) ? <Check className="h-2.5 w-2.5" /> : null}
                </span>
                <span className="text-[13px] italic text-muted-foreground/80">Other…</span>
              </button>
              {sel.has(OTHER_LABEL) ? (
                <input
                  data-testid={`other-input-${qi}`}
                  value={other[qi] ?? ''}
                  onChange={(e) => setOther((p) => ({ ...p, [qi]: e.target.value }))}
                  placeholder="your answer…"
                  className={cn(
                    'w-full px-2 py-1 rounded-sm border border-border/60 bg-background',
                    'font-mono text-[12px] text-foreground/90',
                    'placeholder:text-muted-foreground/50 placeholder:italic',
                    'focus:outline-none focus:border-emerald-500/60',
                  )}
                />
              ) : null}
            </div>
          </div>
        )
      })}
      <div className="flex items-center justify-end">
        <button
          type="button"
          data-testid={`question-submit-${questionId}`}
          disabled={!allAnswered}
          onClick={() => onAnswer?.(questionId, JSON.stringify({ answers: buildAnswers() }))}
          className={cn(
            'inline-flex items-center gap-1 px-3 py-1 font-mono text-[10px] uppercase tracking-[0.22em] transition-colors',
            allAnswered
              ? 'border border-foreground/70 bg-foreground text-background hover:bg-foreground/90'
              : 'border border-border/50 text-muted-foreground/50 cursor-not-allowed',
          )}
        >
          <Send className="h-3 w-3" />
          submit
        </button>
      </div>
    </div>
  )
}
