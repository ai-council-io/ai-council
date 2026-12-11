import { Badge } from '@/components/ui/badge'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import { PenLine } from 'lucide-react'

/**
 * Marks a rule that sits in the slot of one of Council's default conventions
 * but no longer matches the text Council ships there — because someone reworded
 * it, or wrote their own rule under the same name.
 *
 * Council refuses to overwrite human work, so this rule is now frozen: every
 * future update to the default set passes it by. That is the intended behaviour,
 * but it is invisible — the admin just sees an old wording and no reason for it.
 * Hence the badge: it is the ONLY place that answers "why didn't my rule update?"
 * without digging through container logs.
 *
 * Deliberately not styled as an error: nothing is broken. It is a statement of
 * ownership — this rule is yours now, not Council's.
 */
export function OverridesDefaultBadge() {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Badge
          variant="secondary"
          className="gap-1 border-sky-500/30 bg-sky-500/10 text-sky-700 dark:text-sky-300"
        >
          <PenLine className="h-3 w-3" />
          overrides default
        </Badge>
      </TooltipTrigger>
      <TooltipContent>
        Your wording replaced AI Council's default. Updates to the default set no
        longer reach this rule.
      </TooltipContent>
    </Tooltip>
  )
}

/**
 * The same fact, spelled out in the detail panel — including how to get the
 * default text back, which the badge has no room to say.
 */
export function OverridesDefaultNotice() {
  return (
    <div className="rounded-md border border-sky-500/25 bg-sky-500/5 px-3 py-2 text-xs">
      <div className="flex items-center gap-1.5">
        <PenLine className="h-3.5 w-3.5 shrink-0 text-sky-600 dark:text-sky-400" />
        <span className="font-medium text-foreground">
          This rule overrides an AI Council default
        </span>
      </div>
      <p className="mt-1 text-muted-foreground">
        Its text differs from the default AI Council ships under this name, so
        AI Council leaves it alone — your wording is never overwritten. The trade-off:
        future improvements to the default rule will not reach this project. Delete
        this convention to let the default take the slot back on the next restart.
      </p>
    </div>
  )
}
