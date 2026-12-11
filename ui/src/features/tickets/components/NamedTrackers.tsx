import { Fragment, type ReactNode } from 'react'
import { Loader2 } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { namedTrackers, useTicketProviders } from '../api/use-ticket-providers'
import type { TicketProviderSpec } from '../api/ticket-providers'

/**
 * One child per tracker the server says this installation reads, in its order (ADR-230).
 *
 * While the answer is on its way nothing is offered; when it does not come, the person reads
 * that, with a retry — never the whole mirror, which would offer trackers the build cannot read.
 */
export function NamedTrackers({ children }: { children: (spec: TicketProviderSpec) => ReactNode }) {
  const trackers = useTicketProviders()
  if (trackers.isPending) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin" /> Reading which trackers this installation reads…
      </p>
    )
  }
  if (trackers.isError) {
    return (
      <div role="alert" className="space-y-2 text-sm">
        <p>Could not learn which trackers this installation reads.</p>
        <Button variant="outline" size="sm" onClick={() => trackers.refetch()}>
          Try again
        </Button>
      </div>
    )
  }
  return (
    <>
      {namedTrackers(trackers.data).map((spec) => (
        <Fragment key={spec.key}>{children(spec)}</Fragment>
      ))}
    </>
  )
}
