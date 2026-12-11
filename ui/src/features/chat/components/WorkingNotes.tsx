import { Markdown } from '@/components/common/Markdown'

interface WorkingNotesProps {
  /** What the model said between tool calls, in order. */
  notes?: string[]
}

/**
 * The model's notes while it worked — progress, findings, the reply to a message sent mid-turn.
 * Shown open, muted and apart from the answer: the answer is the bubble's own text below.
 */
export function WorkingNotes({ notes }: WorkingNotesProps) {
  if (!notes || notes.length === 0) return null
  return (
    <section
      aria-label="While working"
      data-testid="working-notes"
      className="mb-2 border-l-2 border-border pl-3 text-muted-foreground"
    >
      <p className="mb-1 text-[11px] leading-4 text-muted-foreground/80">While working</p>
      <div className="space-y-1.5">
        {notes.map((note, i) => (
          <Markdown
            key={`${i}-${note.slice(0, 40)}`}
            content={note}
            disableMermaid
            className="text-xs leading-5 text-muted-foreground prose-p:my-0 prose-strong:text-muted-foreground prose-code:text-muted-foreground break-words"
          />
        ))}
      </div>
    </section>
  )
}
