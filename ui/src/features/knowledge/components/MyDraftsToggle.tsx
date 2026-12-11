import { FileEdit } from 'lucide-react'
import { Button } from '@/components/ui/button'

interface MyDraftsToggleProps {
  /** The viewer's drafts in this project, on every branch; `undefined` while not known yet. */
  count: number | undefined
  active: boolean
  onToggle: () => void
}

/**
 * "Show my drafts (N)" — the viewer's own Draft Mode drafts, from every branch (ADR-167).
 *
 * What this does NOT do: it shows neither machine-written drafts ("Show unreviewed" is that
 * layer) nor anybody else's drafts — only their author can see a draft, anywhere.
 *
 * Silent until there is something to show, so a person who never used draft mode is not offered
 * an empty view. Once active it stays whatever the count: approving the last draft empties the
 * list, and the control that left the ordinary listing must not vanish with it.
 *
 * Amber is the draft badge's colour on every card, at the -700 step in light theme: -600 on this
 * ground measured 2.94 against the 4.5 contrast floor (the Knowledge page audit, 2026-08-26).
 */
export function MyDraftsToggle({ count, active, onToggle }: Readonly<MyDraftsToggleProps>) {
  if (!active && !count) return null
  return (
    <Button
      variant={active ? 'secondary' : 'ghost'}
      size="sm"
      className="h-7 gap-1 text-xs text-amber-700 dark:text-amber-400"
      onClick={onToggle}
      aria-pressed={active}
    >
      <FileEdit className="h-3 w-3 shrink-0" />
      {active ? 'Hide my drafts' : `Show my drafts (${count})`}
    </Button>
  )
}
