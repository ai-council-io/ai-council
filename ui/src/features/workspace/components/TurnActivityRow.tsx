import { useEffect, useState } from 'react'
import { cn } from '@/lib/utils'
import { activityLabel, formatElapsed, type TurnActivity } from '../lib/turn-activity'

/**
 * The line under the transcript that names who is working on the running turn.
 *
 * Motion is kept for work that is happening: a queued message gets still dots,
 * the agent amber ones, the mentor violet ones (the colour of its cards) and a
 * clock — a mentor phase streams nothing else for minutes, and the clock is
 * what tells a long read from a stuck one.
 */
export function TurnActivityRow({ activity }: { activity: TurnActivity }) {
  if (activity.actor === 'queued') {
    return (
      <div data-testid="chat-waiting-indicator" className="px-4 py-3 flex items-center gap-2.5">
        <Dots className="bg-muted-foreground/40" />
        <span aria-live="polite" className="text-xs text-muted-foreground">
          {activityLabel(activity)}
        </span>
      </div>
    )
  }
  const mentor = activity.actor === 'mentor'
  return (
    <div
      data-testid="chat-working-indicator"
      data-actor={activity.actor}
      className="px-4 py-3 flex items-center gap-2.5"
    >
      <Dots moving className={mentor ? 'bg-violet-500/80' : 'bg-amber-500/80'} />
      <span
        aria-live="polite"
        className={cn('text-xs', mentor ? 'text-violet-700 dark:text-violet-400' : 'text-muted-foreground')}
      >
        {activityLabel(activity)}
      </span>
      {mentor ? <Elapsed since={activity.since} /> : null}
    </div>
  )
}

function Dots({ className, moving = false }: { className: string; moving?: boolean }) {
  const dot = cn('h-1.5 w-1.5 rounded-full', className, moving && 'motion-safe:animate-bounce')
  return (
    <span aria-hidden className="flex items-center gap-1">
      <span className={cn(dot, moving && '[animation-delay:-0.3s]')} />
      <span className={cn(dot, moving && '[animation-delay:-0.15s]')} />
      <span className={dot} />
    </span>
  )
}

function Elapsed({ since }: { since?: number }) {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (since === undefined) return
    const timer = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(timer)
  }, [since])
  const text = formatElapsed(since, now)
  return text === null ? null : (
    <span data-testid="chat-activity-elapsed" className="text-xs tabular-nums text-muted-foreground">
      {text}
    </span>
  )
}
