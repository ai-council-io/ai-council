import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { Archive, ArrowRight } from 'lucide-react'

/** Recover a readable name from a convention FQN when the successor is not in
 *  the loaded list (filtered out, or on another page). Module-private: only
 *  this file's fallback needs it, and exporting a non-component here would
 *  break Fast Refresh. */
function nameFromFqn(fqn: string): string {
  const slug = fqn.split('/').pop() ?? fqn
  return slug.replace(/-/g, ' ')
}

/**
 * Marks a convention Council's default rule set has replaced.
 *
 * Distinct from the plain "disabled" badge on purpose: a rule an operator
 * switched off can be switched back on, whereas this one is off by policy and
 * returns to off on the next start. Showing both as "disabled" would make the
 * toggle look broken.
 */
export function RetiredBadge() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge
          variant="secondary"
          className="gap-1 border-muted-foreground/20 text-muted-foreground"
        >
          <Archive className="h-3 w-3" />
          retired
        </Badge>
      </TooltipTrigger>
      <TooltipContent>Replaced by a newer rule. Open it to see which.</TooltipContent>
    </Tooltip>
  )
}

interface RetiredNoticeProps {
  retiredBy: string
  supersededByFqn: string
  /** Successor's display name; falls back to its FQN slug when not loaded. */
  successorName?: string
  onOpenSuccessor?: (fqn: string) => void
}

/**
 * Explains a retired convention in the detail panel: what replaced it, and why
 * re-enabling it does not stick.
 */
export function RetiredNotice({
  retiredBy,
  supersededByFqn,
  successorName,
  onOpenSuccessor,
}: RetiredNoticeProps) {
  const label = successorName ?? nameFromFqn(supersededByFqn)

  return (
    <div className="rounded-md border border-muted-foreground/20 bg-muted/40 px-3 py-2 text-xs">
      <div className="flex flex-wrap items-center gap-x-1.5 gap-y-1">
        <Archive className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        <span className="font-medium text-foreground">Retired — superseded by</span>
        {onOpenSuccessor ? (
          <Button
            variant="link"
            className="h-auto gap-1 p-0 text-xs font-medium"
            onClick={() => onOpenSuccessor(supersededByFqn)}
          >
            {label}
            <ArrowRight className="h-3 w-3" />
          </Button>
        ) : (
          <span className="font-medium">{label}</span>
        )}
      </div>
      <p className="mt-1 text-muted-foreground">
        AI Council's default rules ({retiredBy}) turned this off. Turning it back on is
        undone the next time AI Council starts.
      </p>
    </div>
  )
}
