import { Info } from 'lucide-react'
import type { SearchNote } from '../lib/search-explanation'

interface SearchNoticeProps {
  notes: SearchNote[]
  /** Clicking an offered tag puts it in the search box — the next step, taken. */
  onPickTag?: (tag: string) => void
}

/**
 * What the search actually did, in the words the server used (AF-118).
 *
 * Deliberately the page's own visual language — muted text, the same rounded
 * border and `text-xs` as its siblings — rather than an alert. It is not a
 * failure; it is the answer, continued. A second visual language on one page
 * costs more than it buys.
 *
 * The tags are BUTTONS because every value here is one the tag filter answers
 * for. An offer the reader has to retype is an offer they take one time in six;
 * an offer they can click is the next step already taken.
 */
export function SearchNotice({ notes, onPickTag }: SearchNoticeProps) {
  if (notes.length === 0) return null
  return (
    <div
      data-testid="search-notice"
      className="rounded-md border border-border/60 bg-muted/40 px-3 py-2 text-xs text-muted-foreground"
    >
      <div className="flex gap-2">
        <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" />
        <div className="min-w-0 space-y-1">
          {notes.map((note) => (
            <div key={note.kind} className="leading-relaxed">
              <span>{note.text}</span>
              {note.tags && note.tags.length > 0 && (
                <span className="ml-1 inline-flex flex-wrap gap-1 align-middle">
                  {note.tags.map((tag) => (
                    <button
                      key={tag}
                      type="button"
                      onClick={() => onPickTag?.(tag)}
                      className="rounded border border-border/60 bg-background px-1.5 py-0.5 font-mono text-[11px] text-foreground transition-colors hover:bg-accent"
                    >
                      {tag}
                    </button>
                  ))}
                </span>
              )}
            </div>
          ))}
        </div>
      </div>
    </div>
  )
}
