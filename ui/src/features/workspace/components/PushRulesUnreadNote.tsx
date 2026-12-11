import { Info } from 'lucide-react'

import { rulesUnread } from '@/features/workspace/lib/push-rules'
import type { PushTaskResponse } from '@/types/api'

function sentence(text: string): string {
  return /[.!?]$/.test(text) ? text : `${text}.`
}

/**
 * Said after a push the forge took without showing Council the branch's rules. Not a warning: the
 * push landed and the forge enforced its rules — the person learns that Council judged nothing.
 *
 * `result` is the push mutation's `data`, passed as it is: TanStack Query clears `data` while a new
 * push is pending and when one fails, so a result here always belongs to the push that landed last.
 */
export function PushRulesUnreadNote({ result }: { result: PushTaskResponse | undefined }) {
  const unread = rulesUnread(result)
  if (unread.length === 0) return null
  return (
    <div
      data-testid="push-rules-unread"
      role="status"
      className="flex min-w-0 items-start gap-1.5 px-3 pb-2 text-xs text-muted-foreground"
    >
      <Info className="mt-0.5 h-3.5 w-3.5 shrink-0" aria-hidden />
      <div className="min-w-0 space-y-0.5">
        <p className="font-medium text-foreground">AI Council did not check this branch's rules</p>
        {unread.map(({ repo, because }) => (
          <p key={repo || 'repository'} className="break-words">
            {repo ? `${repo}: ` : ''}
            {sentence(because)}
          </p>
        ))}
      </div>
    </div>
  )
}
