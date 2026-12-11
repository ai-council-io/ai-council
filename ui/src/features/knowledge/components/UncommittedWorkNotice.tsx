import { GitCommitHorizontal } from 'lucide-react'

import { cn } from '@/lib/utils'
import type { UncommittedWork } from '@/types/api'
import { shortCommit } from '../lib/uncommitted-work'

/** How many files a notice lists before it says how many more there are. */
const FILES_SHOWN = 12

/** R-KR-55 above the body: work the entry was written over that its writer had not committed. */
export function UncommittedWorkNotice({ mark }: { mark: UncommittedWork | null | undefined }) {
  if (!mark) return null
  if (mark.state === 'unknown') return <UnreadTreeNotice writtenAt={mark.written_at} />
  return <WaitingWorkNotice mark={mark} />
}

function UnreadTreeNotice({ writtenAt }: { writtenAt: string }) {
  return (
    <div className="rounded-md border-l-2 border-l-foreground/40 bg-muted/40 px-3 py-2 text-sm">
      <p className="flex items-center gap-1.5 font-medium">
        <GitCommitHorizontal className="h-4 w-4 shrink-0" />
        Whether this describes uncommitted work is unknown
      </p>
      <p className="mt-1 text-muted-foreground">
        Its writer&apos;s working tree could not be read when it was written
        {writtenAt ? ` (${writtenAt})` : ''}.
      </p>
    </div>
  )
}

function WaitingWorkNotice({ mark }: { mark: UncommittedWork }) {
  const overdue = mark.state === 'overdue'
  return (
    <div
      className={cn(
        'rounded-md border-l-2 px-3 py-2 text-sm',
        overdue ? 'border-l-amber-500 bg-amber-500/5' : 'border-l-foreground/40 bg-muted/40',
      )}
    >
      <p className={cn('flex items-center gap-1.5 font-medium', overdue && 'text-amber-700 dark:text-amber-300')}>
        <GitCommitHorizontal className="h-4 w-4 shrink-0" />
        {overdue ? 'The work it describes is still not on this line' : 'Describes work not on this line yet'}
      </p>
      <WaitingWorkSentence mark={mark} overdue={overdue} />
      <WaitingFiles files={mark.files ?? []} />
    </div>
  )
}

function WaitingWorkSentence({ mark, overdue }: { mark: UncommittedWork; overdue: boolean }) {
  const files = mark.files ?? []
  return (
    <p className="mt-1 text-muted-foreground">
      Written{mark.written_at ? ` ${mark.written_at}` : ''}
      {mark.over ? (
        <>
          {' '}on top of commit <code className="font-mono text-xs">{shortCommit(mark)}</code>
        </>
      ) : null}{' '}
      while {files.length === 1 ? 'this file was' : 'these files were'} not committed.{' '}
      {overdue
        ? 'Seven days on they have not reached this line, and review was asked whether the entry holds at its code.'
        : 'Until they reach this line, its code may not show what the entry describes, and review does not check it.'}
    </p>
  )
}

function WaitingFiles({ files }: { files: string[] }) {
  return (
    <ul className="mt-1 space-y-0.5 font-mono text-xs [overflow-wrap:anywhere]">
      {files.slice(0, FILES_SHOWN).map((path) => (
        <li key={path}>{path}</li>
      ))}
      {files.length > FILES_SHOWN && (
        <li className="font-sans text-muted-foreground">and {files.length - FILES_SHOWN} more</li>
      )}
    </ul>
  )
}
