import { useState } from 'react'
import {
  CheckCircle2,
  ChevronRight,
  CircleHelp,
  CircleMinus,
  CircleX,
  ExternalLink,
  Send,
  type LucideIcon,
} from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { GrantName } from '@/components/common/PermissionNote'
import { grantLabel } from '@/features/admin/roles/catalog'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type {
  OpenMergeRequest,
  PostState,
  PublishedComment,
  PublishedFinding,
  usePublishFinding,
} from '../api/use-publish-review'
import type { ReviewFinding } from '../api/use-review-state'
import { findingTitle } from '../lib/finding-text'
import { noteForRefused, type PublishPlan, type ReadyPlan } from '../lib/publish-plan'
import { Notice } from './Notice'

/**
 * Publishing a branch's findings into its merge request — only the ones the
 * merge request does not already hold.
 *
 * ## Three pieces, one plan
 *
 * `usePublishPlan` (in `api/use-publish-review.ts`) decides what can go out and
 * where each finding goes; `PublishAction` is the button (or the link to the merge
 * request once everything is there) and the dialog; `PublishNote` is the sentence
 * that says why nothing is offered, or what is already there. The review panel puts
 * the button beside "Review again" and the sentence under it, so the plan is
 * computed once and read in both places.
 *
 * ## The preview IS what is sent (design B7 rule 1)
 *
 * The button opens a dialog showing every comment exactly as it will be posted:
 * one text per finding that goes on its line (ADR-162), and the note for the rest,
 * each finding in it saying why it is not on its line. Each text is one string from
 * `review-comment.ts`, rendered in the dialog and handed to the route unchanged;
 * review-service appends ONE line the forge does not render (the marker naming the
 * fingerprints) and nothing else. Nothing is posted on the first click, ever.
 *
 * ## The merge request is the journal (design B7 rule 5)
 *
 * Every note and line comment Council publishes names the fingerprints it carries;
 * the journal is read back from the merge request before anything is offered. A
 * journal that could not be read is shown as that, with its cause, and nothing is
 * offered — an empty answer there would offer to publish everything again.
 *
 * ## When it warns (design B7 rule 2; tracker step 10)
 *
 * A finding the second pass checked (`second_pass === 'performed'`) needs no
 * warning. If any finding about to go out was not checked, the dialog says which
 * and why, and its button reads "Publish anyway".
 *
 * ## After the forge answers
 *
 * Each comment has its own outcome. When all of them landed the dialog closes;
 * otherwise it stays open and says, per finding, what happened. A comment the forge
 * REFUSED — the one outcome that proves nothing was created — can go in a note, and
 * that note is previewed like any other before it is sent. An unconfirmed comment is
 * never offered again from here: it may have landed, and the journal, read again as
 * the dialog closes, is what says whether it did.
 *
 * ## What this does NOT do
 *
 * It does not choose where a line comment goes: it sends which finding and the text,
 * and review-service reads the place from the stored review. It does not remember a
 * refusal past the dialog — closing it and publishing again offers that finding on
 * its line again, and the forge refuses it again without creating anything; "Post it
 * in a note" in the dialog is the one road to the note. It does not recognise notes
 * published before 2026-09-23: those carry no marker, so their findings read as not
 * yet published. It does not retry: a repeat POST is a second comment in somebody
 * else's merge request.
 */

type Publish = ReturnType<typeof usePublishFinding>

/**
 * What the dialog shows. The preview reads the LIVE plan, so a journal read again
 * underneath it is what the dialog offers; the other two hold what was sent, so a
 * plan that moves on after publishing cannot rewrite the record of what happened.
 */
type Stage =
  | { kind: 'preview' }
  | { kind: 'outcome'; sent: ReadyPlan; outcome: PublishedComment }
  | { kind: 'refused-note'; sent: ReadyPlan; findings: ReviewFinding[]; body: string }

/**
 * The next step toward the merge request: publish what it does not hold, or — when
 * it holds everything, or the review found nothing — open it.
 */
export function PublishAction({
  projectId,
  repoId,
  provider,
  providerRepoId,
  plan,
  publish,
  mayPublish,
}: {
  projectId: string
  /** The repository whose stored review places the line comments. */
  repoId: string
  provider: string
  providerRepoId: string
  plan: PublishPlan
  publish: Publish
  /** `Code Review · Publish`. Without it the note names the grant instead of a button. */
  mayPublish: boolean
}) {
  const [open, setOpen] = useState(false)
  const [stage, setStage] = useState<Stage>({ kind: 'preview' })
  const offer = plan.kind === 'ready' && plan.fresh.length > 0 ? plan : null

  const settle = (sent: ReadyPlan, data: PublishedComment) => {
    if (!everythingLanded(data)) {
      setStage({ kind: 'outcome', sent, outcome: data })
      return
    }
    setOpen(false)
    const n = landedCount(data)
    toast.success(`Published ${n} ${n === 1 ? 'finding' : 'findings'} to !${sent.target.number}`)
  }

  const send = (
    sent: ReadyPlan,
    note: { body: string; findings: ReviewFinding[] },
    lines: ReadyPlan['onLines'],
  ) =>
    publish.mutate(
      {
        projectId,
        provider,
        provider_repo_id: providerRepoId,
        provider_mr_id: sent.target.provider_mr_id,
        // EXACTLY the strings the dialog showed, and no place: the server reads
        // where each line comment hangs from the stored review.
        body: note.body,
        fingerprints: note.findings.map((f) => f.fingerprint),
        line_comments: lines.map(({ finding, body }) => ({
          fingerprint: finding.fingerprint,
          body,
        })),
        repo_id: repoId,
        branch: sent.branch,
      },
      { onSuccess: (data) => settle(sent, data) },
    )

  const cancel = () => setOpen(false)
  let content: React.ReactNode = null
  if (open && stage.kind === 'outcome') {
    const again = noteForRefused(stage.sent, stage.outcome)
    content = (
      <OutcomeView
        sent={stage.sent}
        outcome={stage.outcome}
        onClose={cancel}
        onNote={
          again
            ? () => {
                // A new publication: the answer about the last one belongs to it.
                publish.reset()
                setStage({ kind: 'refused-note', sent: stage.sent, ...again })
              }
            : undefined
        }
      />
    )
  } else if (open && stage.kind === 'refused-note') {
    content = (
      <RefusedNotePreview
        target={stage.sent.target}
        findings={stage.findings}
        body={stage.body}
        publish={publish}
        onCancel={cancel}
        onSend={() => send(stage.sent, { body: stage.body, findings: stage.findings }, [])}
      />
    )
  } else if (open && offer) {
    content = (
      <PlanPreview
        plan={offer}
        publish={publish}
        onCancel={cancel}
        onSend={() =>
          send(offer, { body: offer.body, findings: offer.inNote.map((x) => x.finding) }, offer.onLines)
        }
      />
    )
  }

  let button: React.ReactNode = null
  if (plan.kind === 'nothing-found' || (plan.kind === 'ready' && plan.fresh.length === 0)) {
    button = (
      <Button asChild size="sm">
        <a href={plan.target.web_url} target="_blank" rel="noreferrer">
          Open !{plan.target.number}
          <ExternalLink className="ml-1.5 h-3.5 w-3.5" />
        </a>
      </Button>
    )
  } else if (offer && mayPublish) {
    button = (
      <Button
        size="sm"
        onClick={() => {
          // A refusal from an earlier attempt belongs to that attempt.
          publish.reset()
          setStage({ kind: 'preview' })
          setOpen(true)
        }}
      >
        <Send className="mr-1.5 h-3.5 w-3.5" />
        Publish {offer.fresh.length} to !{offer.target.number}
      </Button>
    )
  }

  return (
    <>
      {button}
      <Dialog
        open={content !== null}
        // Not closable mid-request: the answer says whether a comment now exists in
        // somebody's merge request, and it must land where the person can read it.
        onOpenChange={(next) => {
          if (!publish.isPending) setOpen(next)
        }}
      >
        <DialogContent className="max-h-[85vh] max-w-2xl grid-rows-[auto_minmax(0,1fr)_auto]">
          {content}
        </DialogContent>
      </Dialog>
    </>
  )
}

/** Whether every comment sent landed — the one answer after which the dialog closes. */
function everythingLanded(data: PublishedComment): boolean {
  return (
    data.line_comments.every((o) => o.state === 'posted') &&
    (data.note_state === '' || data.note_state === 'posted')
  )
}

/** Findings now on the merge request: each posted line comment, and the note's. */
function landedCount(data: PublishedComment): number {
  const lines = data.line_comments.filter((o) => o.state === 'posted').length
  return lines + (data.provider_note_id ? data.recorded.length : 0)
}

function PlanPreview({
  plan,
  publish,
  onCancel,
  onSend,
}: {
  plan: ReadyPlan
  publish: Publish
  onCancel: () => void
  onSend: () => void
}) {
  const { target, fresh, unchecked, onLines, inNote, body } = plan
  return (
    <>
      <DialogHeader>
        <DialogTitle>
          Publish {fresh.length} {fresh.length === 1 ? 'finding' : 'findings'} to !{target.number}
        </DialogTitle>
        <DialogDescription>
          Posted to <MergeRequestLink target={target} />
          {whereTheyGo(onLines.length, inNote.length)} This is exactly what will be posted.
        </DialogDescription>
      </DialogHeader>
      <div className="min-w-0 space-y-5 overflow-y-auto">
        {unchecked.length > 0 && (
          <Notice tone="caution">{uncheckedSentence(unchecked, fresh.length)}</Notice>
        )}
        {onLines.length > 0 && (
          <section className="space-y-2">
            <h3 className="text-sm font-medium">
              On {onLines.length === 1 ? 'its line' : 'their lines'}
            </h3>
            <ul className="space-y-1.5">
              {onLines.map(({ finding, body: text }) => (
                <LineCommentPreview key={finding.fingerprint} finding={finding} body={text} />
              ))}
            </ul>
          </section>
        )}
        {body && (
          <section className="space-y-2">
            <h3 className="text-sm font-medium">In a note</h3>
            <CommentText testId="publish-preview">{body}</CommentText>
          </section>
        )}
        <NothingPublished publish={publish} />
      </div>
      <SendFooter
        target={target}
        publish={publish}
        anyway={unchecked.length > 0}
        onCancel={onCancel}
        onSend={onSend}
      />
    </>
  )
}

/**
 * Where the findings go, finishing the sentence "Posted to !12…". Counted in words,
 * because the dialog's two sections say the same thing in pictures.
 */
function whereTheyGo(onLines: number, inNote: number): string {
  const lines =
    onLines === 1 ? 'a comment on its line' : `${onLines} comments, each on its line`
  if (onLines === 0) return ' as one note.'
  if (inNote === 0) return ` as ${lines}.`
  return `: ${onLines === 1 ? lines : `${onLines} as comments on their lines`}, ${inNote} in one note.`
}

/**
 * One line comment: which finding, where, and — opened — its exact text. Folded,
 * because the reader decides on the list and reads a text only when unsure of it.
 */
function LineCommentPreview({ finding, body }: { finding: ReviewFinding; body: string }) {
  const place = finding.places[0]
  return (
    <li>
      <details className="group rounded-md border">
        <summary className="flex cursor-pointer list-none items-start gap-2 px-3 py-2 [&::-webkit-details-marker]:hidden">
          <ChevronRight className="mt-0.5 h-3.5 w-3.5 shrink-0 text-muted-foreground transition-transform group-open:rotate-90" />
          <span className="min-w-0 space-y-0.5">
            <span className="block text-sm">{findingTitle(finding) || 'Finding'}</span>
            {place && (
              <span className="block break-all font-mono text-xs text-muted-foreground">
                {place.line === null ? place.file_path : `${place.file_path}:${place.line}`}
              </span>
            )}
          </span>
        </summary>
        <div className="px-3 pb-3">
          <CommentText testId="line-comment-preview" fingerprint={finding.fingerprint}>
            {body}
          </CommentText>
        </div>
      </details>
    </li>
  )
}

/**
 * A comment's text as it will be posted. ONE text node: `textContent` concatenates
 * descendants with no separator, so a preview built from elements would lose the
 * newlines the payload has, and a comparison of the two would pass on a mangled pair.
 */
function CommentText({
  testId,
  fingerprint,
  children,
}: {
  testId: string
  fingerprint?: string
  children: string
}) {
  return (
    <pre
      data-testid={testId}
      data-fingerprint={fingerprint}
      className="whitespace-pre-wrap break-words rounded-md border bg-muted/40 p-3 font-mono text-xs"
    >
      {children}
    </pre>
  )
}

function MergeRequestLink({ target }: { target: OpenMergeRequest }) {
  return (
    <a href={target.web_url} target="_blank" rel="noreferrer" className="underline">
      !{target.number}
    </a>
  )
}

/** A failed request, with the server's words. Every refusal precedes the first write. */
function NothingPublished({ publish }: { publish: Publish }) {
  if (!publish.error) return null
  return (
    <p className="text-sm text-destructive">
      Nothing was published — {extractApiError(publish.error)}.
    </p>
  )
}

function SendFooter({
  target,
  publish,
  anyway,
  onCancel,
  onSend,
}: {
  target: OpenMergeRequest
  publish: Publish
  anyway: boolean
  onCancel: () => void
  onSend: () => void
}) {
  const pending = publish.isPending
  return (
    <DialogFooter className="gap-2">
      <Button variant="outline" disabled={pending} onClick={onCancel}>
        Cancel
      </Button>
      <Button disabled={pending} onClick={onSend}>
        <Send className="mr-1.5 h-3.5 w-3.5" />
        {pending ? 'Publishing…' : anyway ? 'Publish anyway' : `Publish to !${target.number}`}
      </Button>
    </DialogFooter>
  )
}

/** The note for the findings the forge would not place: a preview of its own. */
function RefusedNotePreview({
  target,
  findings,
  body,
  publish,
  onCancel,
  onSend,
}: {
  target: OpenMergeRequest
  findings: ReviewFinding[]
  body: string
  publish: Publish
  onCancel: () => void
  onSend: () => void
}) {
  const one = findings.length === 1
  const unchecked = findings.filter((f) => f.second_pass !== 'performed')
  return (
    <>
      <DialogHeader>
        <DialogTitle>
          Post {one ? 'it' : `these ${findings.length}`} in a note on !{target.number}
        </DialogTitle>
        <DialogDescription>
          The forge would not place {one ? 'this finding on its line' : 'these findings on their lines'}
          , so {one ? 'it goes' : 'they go'} in one note on <MergeRequestLink target={target} />.
          This is exactly what will be posted.
        </DialogDescription>
      </DialogHeader>
      <div className="min-w-0 space-y-3 overflow-y-auto">
        {unchecked.length > 0 && (
          <Notice tone="caution">{uncheckedSentence(unchecked, findings.length)}</Notice>
        )}
        <CommentText testId="publish-preview">{body}</CommentText>
        <NothingPublished publish={publish} />
      </div>
      <SendFooter
        target={target}
        publish={publish}
        anyway={unchecked.length > 0}
        onCancel={onCancel}
        onSend={onSend}
      />
    </>
  )
}

/** How each outcome reads: its mark, its colour and its word. */
const OUTCOME: Record<PostState, { Icon: LucideIcon; ink: string; word: string }> = {
  posted: {
    Icon: CheckCircle2,
    ink: 'text-emerald-700 dark:text-emerald-400',
    word: 'Posted',
  },
  refused: { Icon: CircleX, ink: 'text-destructive', word: 'Refused by the forge' },
  unconfirmed: {
    Icon: CircleHelp,
    ink: 'text-amber-700 dark:text-amber-400',
    word: 'Not confirmed',
  },
  not_attempted: { Icon: CircleMinus, ink: 'text-muted-foreground', word: 'Not sent' },
}

/**
 * What the forge did with each comment, when not all of them landed.
 *
 * Every finding sent is listed with its own outcome, the ones that landed too: the
 * reader is deciding what to do about the rest, and "which of these are on the
 * merge request now" is the first thing that decision needs.
 */
function OutcomeView({
  sent,
  outcome,
  onClose,
  onNote,
}: {
  sent: ReadyPlan
  outcome: PublishedComment
  onClose: () => void
  /** Offered only when the forge refused a line comment. */
  onNote: (() => void) | undefined
}) {
  const byFingerprint = new Map(outcome.line_comments.map((o) => [o.fingerprint, o]))
  const total = sent.onLines.length + sent.inNote.length
  const refused = outcome.line_comments.filter((o) => o.state === 'refused').length
  const unknown =
    outcome.line_comments.some((o) => o.state === 'unconfirmed') ||
    outcome.note_state === 'unconfirmed'
  return (
    <>
      <DialogHeader>
        <DialogTitle>
          {landedCount(outcome)} of {total} published to !{sent.target.number}
        </DialogTitle>
        <DialogDescription>{outcomeSentence(refused, unknown)}</DialogDescription>
      </DialogHeader>
      <div className="min-w-0 overflow-y-auto">
        <ul className="divide-y rounded-md border">
          {sent.onLines.map(({ finding }) => {
            const o = byFingerprint.get(finding.fingerprint)
            const place = finding.places[0]
            return (
              <OutcomeRow
                key={finding.fingerprint}
                label={findingTitle(finding) || 'Finding'}
                place={place ? `${place.file_path}:${place.line ?? ''}` : ''}
                state={o?.state}
                detail={
                  !o
                    ? 'the answer did not mention this comment'
                    : o.state === 'posted'
                      ? `on its line, note ${o.provider_note_id}`
                      : o.reason
                }
              />
            )
          })}
          {sent.inNote.length > 0 && (
            <OutcomeRow
              label={`The note, with ${sent.inNote.length} ${sent.inNote.length === 1 ? 'finding' : 'findings'}`}
              place=""
              state={outcome.note_state || undefined}
              detail={
                outcome.note_state === 'posted'
                  ? `note ${outcome.provider_note_id}`
                  : outcome.note_reason || 'the answer did not say what happened to the note'
              }
            />
          )}
        </ul>
      </div>
      <DialogFooter className="gap-2">
        <Button variant={onNote ? 'outline' : 'default'} onClick={onClose}>
          Close
        </Button>
        {onNote && (
          <Button onClick={onNote}>
            <Send className="mr-1.5 h-3.5 w-3.5" />
            Post {refused === 1 ? 'it' : 'them'} in a note
          </Button>
        )}
      </DialogFooter>
    </>
  )
}

function outcomeSentence(refused: number, unknown: boolean): string {
  const parts: string[] = []
  if (refused > 0) {
    parts.push(
      refused === 1
        ? 'The forge would not place one comment on its line, and nothing was created for it — it can go in a note instead.'
        : `The forge would not place ${refused} comments on their lines, and nothing was created for them — they can go in a note instead.`,
    )
  }
  if (unknown) {
    parts.push(
      'Not every comment could be confirmed. When this closes, the merge request is read again, and what it does not hold is offered again.',
    )
  }
  if (parts.length === 0) parts.push('Each row says what happened.')
  return parts.join(' ')
}

function OutcomeRow({
  label,
  place,
  state,
  detail,
}: {
  label: string
  place: string
  /** Undefined when the answer did not say — shown as not confirmed. */
  state: PostState | undefined
  detail: string
}) {
  const look = OUTCOME[state ?? 'unconfirmed']
  return (
    <li className="flex items-start gap-2.5 px-3 py-2.5">
      <look.Icon className={cn('mt-0.5 h-4 w-4 shrink-0', look.ink)} aria-hidden />
      <div className="min-w-0 space-y-0.5">
        <p className="text-sm">{label}</p>
        {place && (
          <p className="break-all font-mono text-xs text-muted-foreground">{place}</p>
        )}
        <p className={cn('text-xs', state === 'posted' ? 'text-muted-foreground' : look.ink)}>
          {look.word}
          {detail ? ` — ${detail}` : ''}
        </p>
      </div>
    </li>
  )
}

/**
 * Why nothing is offered, or what the merge request already holds — one sentence
 * per fact, under the buttons.
 */
export function PublishNote({
  branch,
  plan,
  publish,
  mayPublish,
}: {
  branch: string
  plan: PublishPlan
  publish: Publish
  mayPublish: boolean
}) {
  switch (plan.kind) {
    case 'no-forge':
      return (
        <Note>This repository has no forge, so there is no merge request to publish into.</Note>
      )
    case 'looking':
      return <Note>Looking for this branch&rsquo;s merge request&hellip;</Note>
    case 'forge-error':
      return (
        <Note>
          The forge could not be asked which merge requests are open —{' '}
          {extractApiError(plan.error)}
        </Note>
      )
    case 'no-merge-request':
      return (
        <Note>
          No open merge request has <code className="font-mono">{branch}</code> as its source
          branch. Open one and this will find it.
        </Note>
      )
    case 'nothing-found':
      return null
    case 'reading-journal':
      return <Note>Checking what !{plan.target.number} already holds&hellip;</Note>
    case 'journal-error':
      return (
        <Note>
          Could not read what !{plan.target.number} already holds —{' '}
          {plan.error ? extractApiError(plan.error) : 'no answer'}. Nothing is offered until it
          can be read: publishing now could repeat what is already there.
        </Note>
      )
    case 'ready':
      return <ReadyNote plan={plan} publish={publish} mayPublish={mayPublish} />
  }
}

function ReadyNote({
  plan,
  publish,
  mayPublish,
}: {
  plan: ReadyPlan
  publish: Publish
  mayPublish: boolean
}) {
  const { target, fresh, alreadyOn, unidentified, held } = plan
  return (
    <div className="space-y-1">
      {publish.isSuccess && landedCount(publish.data) > 0 ? (
        <Published data={publish.data} target={target} />
      ) : null}
      {alreadyOn.length > 0 ? (
        <Note>
          {fresh.length === 0
            ? `Every finding of this review is already on !${target.number}`
            : `${alreadyOn.length} of these findings ${alreadyOn.length === 1 ? 'is' : 'are'} already on !${target.number} and ${alreadyOn.length === 1 ? 'is' : 'are'} not published again`}{' '}
          ({heldNotes(alreadyOn, held)}).
        </Note>
      ) : null}
      {unidentified > 0 ? (
        <Note>
          {unidentified} {unidentified === 1 ? 'finding carries' : 'findings carry'} no identity,
          so {unidentified === 1 ? 'it is' : 'they are'} not published: the merge request could
          not tell {unidentified === 1 ? 'it' : 'them'} from a new finding next time.
        </Note>
      ) : null}
      {fresh.length > 0 && !mayPublish ? (
        <Note>
          Publishing to the merge request needs{' '}
          <GrantName>{grantLabel('project_feature', 'review', 'publish')}</GrantName>.
        </Note>
      ) : null}
    </div>
  )
}

/**
 * What the last publication put on the merge request — only what landed. A comment
 * that did not is the dialog's to explain; here the journal, read again, offers it.
 */
function Published({ data, target }: { data: PublishedComment; target: OpenMergeRequest }) {
  const lines = data.line_comments.filter((o) => o.state === 'posted').length
  const inNote = data.provider_note_id ? data.recorded.length : 0
  const when =
    data.created_at_seconds !== null
      ? ` on ${new Date(data.created_at_seconds * 1000).toLocaleString()}`
      : ''
  const note = <span className="font-mono text-xs">{data.provider_note_id}</span>
  return (
    <p className="text-sm">
      Published {lines + inNote} to <MergeRequestLink target={target} />
      {lines === 0 ? (
        <>
          {' '}as note {note}
          {when}.
        </>
      ) : inNote === 0 ? (
        <> — {lines === 1 ? 'on its line' : 'each on its line'}.</>
      ) : (
        <>
          {' '}— {lines} on {lines === 1 ? 'its line' : 'their lines'}, {inNote} in note {note}
          {when}.
        </>
      )}
    </p>
  )
}

/**
 * Why a person is warned before these go out, by the reason each was not checked.
 *
 * Three different facts, each named: a pass nobody configured, a pass that was
 * asked and did not answer, and a finding stored before the pass was recorded at
 * all. One sentence for all three would send the person to the wrong place.
 */
function uncheckedSentence(unchecked: ReviewFinding[], total: number): string {
  const why = [...new Set(unchecked.map((f) => f.second_pass))]
    .map((stamp) =>
      stamp === 'not_performed'
        ? 'the check was asked for and did not answer'
        : stamp === 'skipped'
          ? 'no second pass is configured here'
          : stamp === ''
            ? 'they were stored before the check was recorded'
            : `the check reads "${stamp}"`,
    )
    .join('; ')
  const scope =
    unchecked.length === total
      ? total === 1
        ? 'This finding was'
        : `None of these ${total} findings were`
      : `${unchecked.length} of these ${total} findings were`
  const verb = unchecked.length === total && total > 1 ? '' : ' not'
  return `${scope}${verb} checked by the second pass — ${why}.`
}

function heldNotes(
  alreadyOn: ReviewFinding[],
  held: ReadonlyMap<string, PublishedFinding>,
): string {
  const notes = [
    ...new Set(alreadyOn.map((f) => held.get(f.fingerprint)?.provider_note_id ?? '')),
  ].filter((id) => id !== '')
  return `${notes.length === 1 ? 'note' : 'notes'} ${notes.join(', ')}`
}

function Note({ children }: { children: React.ReactNode }) {
  return <p className="text-xs text-muted-foreground">{children}</p>
}
