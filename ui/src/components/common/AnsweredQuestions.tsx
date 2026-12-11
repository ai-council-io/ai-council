import { Check } from 'lucide-react'
import type { StructuredQuestion } from './ask-user-question'

/**
 * The answer to an ``AskUserQuestion``, read back as the questions and what
 * was chosen for each.
 *
 * ``resolution`` is the wire form the card sends, ``{"answers": {questionText:
 * label}}``. An answer that does not parse into it — older rows, a free-text
 * reply — is shown as the text that was sent, never dropped.
 */
export function AnsweredQuestions({
  questionId,
  questions,
  resolution,
}: {
  questionId: string
  questions: StructuredQuestion[]
  resolution: string
}) {
  const answers = parseAnswers(resolution)
  return (
    <div className="space-y-2" data-testid={`question-answered-${questionId}`}>
      <div className="flex items-center gap-1.5 text-xs font-medium text-emerald-700 dark:text-emerald-400">
        <Check className="h-3.5 w-3.5 shrink-0" />
        <span>Answered</span>
      </div>
      {answers === null ? (
        <p className="text-sm text-foreground/90 wrap-anywhere">{resolution}</p>
      ) : (
        <AnswerList questions={questions} answers={answers} />
      )}
    </div>
  )
}

function AnswerList({
  questions,
  answers,
}: {
  questions: StructuredQuestion[]
  answers: Record<string, string>
}) {
  return (
    <dl className="space-y-2">
      {questions.map((q) => (
        <div key={q.question} className="space-y-0.5">
          <dt className="text-sm text-foreground/80">{q.question}</dt>
          <dd className="border-l-2 border-emerald-500/50 pl-3 text-sm text-foreground wrap-anywhere">
            {answers[q.question] || 'No answer'}
          </dd>
        </div>
      ))}
    </dl>
  )
}

function parseAnswers(resolution: string): Record<string, string> | null {
  try {
    const parsed: unknown = JSON.parse(resolution)
    const answers = (parsed as { answers?: unknown } | null)?.answers
    if (answers && typeof answers === 'object' && !Array.isArray(answers)) {
      return answers as Record<string, string>
    }
  } catch {
    // not the card's wire form — shown as sent
  }
  return null
}
