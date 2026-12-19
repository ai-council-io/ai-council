import { useId, useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardHeader } from '@/components/ui/card'
import { Separator } from '@/components/ui/separator'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { Markdown } from '@/components/common/Markdown'
import { MermaidDiagram } from '@/components/common/MermaidDiagram'
import { Tooltip, TooltipTrigger, TooltipContent } from '@/components/ui/tooltip'
import {
  ArrowLeft,
  X,
  Pencil,
  Trash2,
  RotateCcw,
  Link2,
  Clock,
  Code2,
  AlertTriangle,
  HelpCircle,
  GitBranch,
} from 'lucide-react'
import { AuthorBadges } from '@/components/common/AuthorBadges'
import { formatAbsoluteDate } from '@/lib/format-date'
import { copyText } from '@/lib/diagram/files'
import { cn } from '@/lib/utils'
import { KnowledgeForm, type KnowledgeFormValues } from './KnowledgeForm'
import { branchesOf, ON_BRANCH_SHORT, onBranchReason } from '../lib/anchor-on-branch'
import { shownText, type ShownText } from '../lib/revision-marks'
import { EntryNotices } from './EntryNotices'
import { LineRevisionBadge } from './RevisionMarks'
import type {
  KnowledgeDetail,
  KnowledgeUpdateInput,
  PatternBinding,
} from '@/types/api'

/**
 * Is this body markdown carrying mermaid fences, or a bare chart?
 *
 * The fence has to be a LINE that opens with ```mermaid. A substring test would
 * also match a chart whose label merely mentions the marker — that body would be
 * handed to Markdown, which finds no fence to render, and the diagram would come
 * out as a wall of prose. Keep this rule identical to the one the validator uses
 * (services/diagram-validator/src/lint.mjs), or the two disagree about what they
 * are even looking at.
 */
function hasMermaidFence(content: string): boolean {
  return /^[ \t]*```mermaid[ \t]*$/m.test(content)
}

const TYPE_COLORS: Record<string, string> = {
  decision: 'bg-purple-500/10 text-purple-600 dark:text-purple-400 border-purple-500/30',
  diagram: 'bg-green-500/10 text-green-600 dark:text-green-400 border-green-500/30',
  note: 'bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/30',
  changelog: 'bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/30',
}


/**
 * What each anchor is doing, and — when it is doing nothing — what to do about it (AF-39).
 *
 * Measured on this project's base 2026-08-20: 412 of 919 entries with patterns carry at
 * least one anchor that reaches no code, while the entry as a whole still reports links. A
 * flat list of badges said nothing about any of them, so the person who could fix it in the
 * form two clicks away had no way to know which one to touch.
 *
 * The repair differs by verdict, which is why they are not one "broken" colour: a topic word
 * must be NARROWED, a stale path CORRECTED, a malformed string REMOVED, and a severed edge
 * merely re-linked — and telling that last author to fix their pattern would send them to
 * correct text that was never wrong.
 *
 * `unknown` is the fifth state and the one that is NOT a defect: nothing has measured this
 * anchor, so nothing is claimed about it. It carries a badge anyway — muted, unstruck, apart
 * from the four repair colours — because the alternative is rendering it exactly like a
 * healthy anchor, and "not checked" must never read as "checked and clean". A read never
 * measures an anchor (see `resolve_pattern_bindings`), so on an entry written before verdicts
 * were recorded this is what every anchor says until a save or the next analysis reaches it.
 */
const ANCHOR_STATE: Record<
  PatternBinding['verdict'],
  {
    className: string
    short: string
    /** Counts toward the "reaches no code" warning, and strikes the pattern through. */
    dead: boolean
    label: (b: PatternBinding) => string
  } | null
> = {
  linked: null,
  unknown: {
    className: 'border-dashed border-muted-foreground/40 text-muted-foreground',
    short: 'not evaluated',
    dead: false,
    label: () =>
      'Nothing has measured this anchor yet, so it is neither known to reach code nor ' +
      'known to be broken. Saving this entry evaluates it now; otherwise the next ' +
      'analysis does.',
  },
  topic_word: {
    className:
      'bg-amber-500/10 text-amber-700 dark:text-amber-400 border-amber-500/40',
    short: 'too broad',
    dead: true,
    label: (b) =>
      `Matches ${b.matched} entities — too many to be a reference, so it was dropped. ` +
      'Name the module, class or file instead of the subsystem.',
  },
  no_match: {
    className: 'bg-red-500/10 text-red-700 dark:text-red-400 border-red-500/40',
    short: 'no match',
    dead: true,
    label: () =>
      'Matches nothing in this project. Check the path or name — or re-run the analysis, ' +
      'if the entities should exist but the graph is stale.',
  },
  invalid_pattern: {
    className: 'bg-red-500/10 text-red-700 dark:text-red-400 border-red-500/40',
    short: 'not a pattern',
    dead: true,
    label: () =>
      'Not a usable pattern at all, so it can never link. Remove it — a comma inside a ' +
      'pattern splits it, so pasted prose arrives here as several.',
  },
  severed: {
    className: 'bg-sky-500/10 text-sky-700 dark:text-sky-400 border-sky-500/40',
    short: 'edges lost',
    // The pattern is right — it bound when written — so it is neither struck through nor
    // counted among anchors to edit: graph-service's `PatternBinding.is_dead` agrees.
    dead: false,
    label: (b) =>
      `Linked to ${b.matched} entities when it was written, and its edges are gone — a ` +
      're-analysis recreated them. Saving this entry unchanged re-links it.',
  },
}

/** A `no_match` found on a branch is its own state — see `anchor-on-branch.ts`. */
const ON_BRANCH_STATE = {
  className: 'bg-sky-500/10 text-sky-700 dark:text-sky-400 border-sky-500/40',
  short: ON_BRANCH_SHORT,
  dead: false,
  label: (b: PatternBinding) => onBranchReason(branchesOf(b)),
}

function stateOf(binding: PatternBinding) {
  return branchesOf(binding).length > 0 ? ON_BRANCH_STATE : ANCHOR_STATE[binding.verdict]
}

/**
 * Where a file of a dead path anchor's name lies — the one fact that makes "no match" a one-line
 * fix (defect eb3d62c3: the anchor named the wrong module, and its author read the miss as "a path
 * cannot anchor this kind of file"). Rendered only for anchors graph-service found a place for.
 */
function DeadPathWhereabouts({ bindings }: { readonly bindings: PatternBinding[] }) {
  const placed = bindings.filter((b) => (b.elsewhere ?? []).length > 0)
  if (placed.length === 0) return null
  return (
    <ul className="space-y-1 text-xs text-muted-foreground">
      {placed.map((b) => (
        <li key={b.pattern} className="min-w-0">
          <code className="font-mono break-all">{b.pattern}</code>
          <span> — no file at this path; a file of this name is at </span>
          {(b.elsewhere ?? []).map((path, i) => (
            <span key={path}>
              {i > 0 && ', '}
              <code className="font-mono break-all text-foreground">{path}</code>
            </span>
          ))}
        </li>
      ))}
    </ul>
  )
}

function PatternBadges({
  patterns,
  bindings,
}: {
  readonly patterns: string[]
  readonly bindings?: PatternBinding[]
}) {
  const byPattern = new Map((bindings ?? []).map((b) => [b.pattern, b]))
  // Separate counts, not one: "reaches no code" is a measurement and "nobody looked" is the
  // absence of one. Summing them would put an unevaluated anchor in a warning that claims
  // to know where it points. Two more deliver nothing and have nothing to edit: a `no_match`
  // whose file exists only on a branch, and a `severed` anchor whose edges a re-analysis took
  // — "edit the patterns to fix it" is exactly wrong for both.
  const onBranch = (bindings ?? []).filter((b) => branchesOf(b).length > 0)
  const severed = (bindings ?? []).filter((b) => b.verdict === 'severed')
  const dead = (bindings ?? []).filter((b) => stateOf(b)?.dead)
  const unevaluated = (bindings ?? []).filter((b) => b.verdict === 'unknown')
  const branchNames = [...new Set(onBranch.flatMap(branchesOf))]

  return (
    <div className="space-y-1.5">
      <div className="flex items-center gap-1.5 flex-wrap">
        <span className="text-xs text-muted-foreground font-medium flex items-center gap-1">
          <Link2 className="h-3 w-3" />
          Patterns:
        </span>
        {patterns.map((p) => {
          const binding = byPattern.get(p)
          const state = binding ? stateOf(binding) : null
          const badge = (
            <Badge
              key={p}
              variant="outline"
              // A pattern is one unbroken identifier (`graph_service.domain.claim_delivery`): it wraps
              // inside its badge rather than pushing the panel wider than a phone screen.
              className={cn('max-w-full text-xs font-mono', state?.className)}
            >
              <span className={cn('min-w-0 [overflow-wrap:anywhere]', state?.dead && 'line-through')}>{p}</span>
              {/*
                The verdict inline, not only in the tooltip. Which anchor is broken and
                roughly why is the load-bearing fact here, and a fact that requires hovering
                is a fact most readers never see. The tooltip carries the full repair.
              */}
              {state && (
                <span className="ml-1.5 font-sans opacity-70">{state.short}</span>
              )}
            </Badge>
          )
          if (!state || !binding) return badge
          return (
            <Tooltip key={p}>
              <TooltipTrigger asChild>{badge}</TooltipTrigger>
              <TooltipContent className="max-w-xs">{state.label(binding)}</TooltipContent>
            </Tooltip>
          )
        })}
      </div>
      {dead.length > 0 && (
        <p className="text-xs text-muted-foreground flex items-start gap-1">
          <AlertTriangle className="h-3 w-3 mt-0.5 shrink-0 text-amber-500" />
          <span>
            {dead.length} of {patterns.length} anchors reach no code, so this entry is not
            delivered where they point. Edit the patterns to fix it — hover one for why.
          </span>
        </p>
      )}
      <DeadPathWhereabouts bindings={dead} />
      {onBranch.length > 0 && (
        <p className="text-xs text-muted-foreground flex items-start gap-1">
          <GitBranch className="h-3 w-3 mt-0.5 shrink-0 text-sky-500" />
          <span>
            {onBranch.length} of {patterns.length} anchors point at code that exists only on a
            branch ({branchNames.join(', ')}) — they start delivering once it is merged and the
            base is analysed again. Nothing to edit.
          </span>
        </p>
      )}
      {severed.length > 0 && (
        <p className="text-xs text-muted-foreground flex items-start gap-1">
          <RotateCcw className="h-3 w-3 mt-0.5 shrink-0 text-sky-500" />
          <span>
            {severed.length} of {patterns.length} anchors lost their edges when a re-analysis
            recreated the code they point at — saving this entry unchanged re-links them.
            Nothing to edit.
          </span>
        </p>
      )}
      {unevaluated.length > 0 && (
        <p className="text-xs text-muted-foreground flex items-start gap-1">
          <HelpCircle className="h-3 w-3 mt-0.5 shrink-0" />
          <span>
            {unevaluated.length} of {patterns.length} anchors have not been evaluated — the
            line above says nothing about them either way. Saving this entry evaluates them.
          </span>
        </p>
      )}
    </div>
  )
}



interface DetailPanelProps {
  detail: KnowledgeDetail | undefined
  isLoading: boolean
  /** The clicked entry's title, shown while its body is on the way. */
  pendingTitle?: string
  isDeleted: boolean
  editing: boolean
  readOnly?: boolean
  isSaving: boolean
  /** Why the server refused the last save — e.g. the line of mermaid that will not parse. */
  saveError?: string | null
  /**
   * Why the entry could not be opened at all — the server's own sentence. A shared link can name
   * an address this reader cannot read, and an empty panel would report that as "nothing here".
   */
  error?: string | null
  /** The address the panel was asked for, so a refused link names what was refused. */
  address?: string
  onClose: () => void
  onStartEdit: () => void
  onCancelEdit: () => void
  onSave: (fqn: string, data: KnowledgeUpdateInput) => void
  onDelete: () => void
  onRestore: () => void
}

/**
 * Detail panel for a selected knowledge entry.
 *
 * Shows view mode (rendered content + metadata) or inline edit mode (KnowledgeForm),
 * controlled by `editing` prop. Edit happens in-place — no modal — so users keep
 * the list context.
 */
export function DetailPanel(props: DetailPanelProps) {
  // One wrapper in every state, so "the panel is up" has one answer — the e2e instrument and a
  // person both see it the moment an entry is clicked, before its body arrives.
  return (
    <div className="flex h-full min-h-0 flex-col" data-testid="knowledge-detail">
      {/* Not while editing: leaving would drop what was typed — Cancel comes first. */}
      {!props.editing && <BackToEntries onBack={props.onClose} />}
      <div className="min-h-0 flex-1">
        <DetailPanelBody {...props} />
      </div>
    </div>
  )
}

/**
 * The phone's way from an open entry back to the list (KR-43). Below `lg` the page shows the entry
 * alone; from `lg` the list stands beside it and this row is not drawn. It closes the entry — the
 * page then writes the list's own address — rather than going back in history, so a link opened
 * cold returns to the list too.
 */
function BackToEntries({ onBack }: { onBack: () => void }) {
  return (
    <div className="shrink-0 pb-2 lg:hidden">
      <button
        type="button"
        onClick={onBack}
        data-list-back
        aria-label="Back to entries"
        className="-ml-1.5 flex items-center gap-1 rounded-md px-1.5 py-1 text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
      >
        <ArrowLeft aria-hidden="true" className="h-4 w-4" />
        Entries
      </button>
    </div>
  )
}

function DetailPanelBody({
  detail,
  isLoading,
  pendingTitle,
  isDeleted,
  editing, readOnly,
  isSaving,
  saveError,
  error,
  address,
  onClose,
  onStartEdit,
  onCancelEdit,
  onSave,
  onDelete,
  onRestore,
}: DetailPanelProps) {
  if (isLoading) {
    // The title is already on the clicked card, so it is shown at once; only the body waits.
    return (
      <Card className="flex h-full flex-col overflow-y-auto overscroll-contain">
        {pendingTitle && (
          <CardHeader className="shrink-0 pb-3">
            <h2 className="text-lg font-semibold break-words">{pendingTitle}</h2>
          </CardHeader>
        )}
        <CardContent className="flex flex-1 items-center justify-center py-16">
          <LoadingSpinner />
        </CardContent>
      </Card>
    )
  }

  if (!detail && error) {
    // A link named an address the server refused (a 404, or a write refused for this reader).
    // Saying nothing leaves an empty column, which reads as "this entry has no content".
    return (
      <Card className="flex h-full flex-col overflow-y-auto overscroll-contain">
        <CardHeader className="shrink-0 pb-3">
          <div className="flex items-start justify-between gap-2">
            <div className="min-w-0">
              <h2 className="text-lg font-semibold break-words">This entry could not be opened</h2>
              {address && (
                <p className="mt-1 break-all font-mono text-xs text-muted-foreground">{address}</p>
              )}
            </div>
            <Button
              variant="ghost"
              size="sm"
              className="h-8 w-8 shrink-0 p-0"
              onClick={onClose}
              aria-label="Close panel"
            >
              <X className="h-4 w-4" />
            </Button>
          </div>
        </CardHeader>
        <CardContent className="text-sm text-muted-foreground">{error}</CardContent>
      </Card>
    )
  }

  if (!detail) return null

  return editing ? (
    <EditMode
      key={detail.fqn}
      detail={detail}
      isSaving={isSaving}
      saveError={saveError}
      onCancel={onCancelEdit}
      onSave={onSave}
    />
  ) : (
    <ViewMode key={address ?? detail.fqn}
      detail={detail} shown={shownText(detail, address)}
      isDeleted={isDeleted} readOnly={readOnly}
      onClose={onClose}
      onEdit={onStartEdit}
      onDelete={onDelete}
      onRestore={onRestore}
    />
  )
}

const READING_PROSE = '[&_p]:mb-2.5 [&_p]:leading-relaxed [&_strong]:text-foreground [&_li]:leading-relaxed'

// The reading scrollport anchors positioned screen-reader text (ADR-210).
function ViewMode({
  detail, shown, readOnly,
  isDeleted,
  onClose,
  onEdit,
  onDelete,
  onRestore,
}: EntryActionHandlers & {
  detail: KnowledgeDetail; shown: ShownText
  isDeleted: boolean; readOnly?: boolean
}) {
  const [detailsOpen, setDetailsOpen] = useState(false)
  const detailsId = useId()
  const readingRef = useRef<HTMLDivElement>(null)
  return (
    <Card className="flex h-full flex-col overflow-hidden">
      <ReaderTools detail={detail} id={detailsId} open={detailsOpen} readOnly={!!readOnly || shown.kind === 'own-address'}
        isDeleted={isDeleted} actions={{ onClose, onEdit, onDelete, onRestore }}
        onToggle={() => {
          if (!detailsOpen && readingRef.current) readingRef.current.scrollTop = 0
          setDetailsOpen(!detailsOpen)
        }} />
      <CardContent ref={readingRef} className="relative min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain px-4 py-4 lg:px-5">
        <EntryBadges detail={detail} shown={shown} isDeleted={isDeleted} />
        <ReadingTitle title={detail.title} />
        <div id={detailsId} hidden={!detailsOpen}>
          {detailsOpen && <EntryProperties detail={detail} />}
        </div>
        <EntryNotices detail={detail} shown={shown} />
        <EntryArticle detail={detail} />
      </CardContent>
    </Card>
  )
}

function EntryArticle({ detail }: { detail: KnowledgeDetail }) {
  return (
    <div className="relative min-w-0 overflow-x-auto [&_p]:[overflow-wrap:anywhere] [&_td_p]:[overflow-wrap:normal]">
      {detail.format === 'mermaid' ? (
        <MermaidArticle detail={detail} />
      ) : detail.format === 'markdown' ? (
        <Markdown content={detail.content} className={READING_PROSE} />
      ) : (
        <pre className="whitespace-pre-wrap font-mono text-sm [overflow-wrap:anywhere]">{detail.content}</pre>
      )}
    </div>
  )
}

function MermaidArticle({ detail }: { detail: KnowledgeDetail }) {
  const [showSource, setShowSource] = useState(false)
  return (
    <div>
      {hasMermaidFence(detail.content) ? (
        <Markdown content={detail.content} className={READING_PROSE} />
      ) : (
        <MermaidDiagram chart={detail.content} framed={false} title={detail.title} />
      )}
      <Button variant="ghost" size="sm" className="mt-2 h-6 px-2 text-xs text-muted-foreground"
        onClick={() => setShowSource(!showSource)}>
        <Code2 className="mr-1 h-3 w-3" />
        {showSource ? 'Hide source' : 'View source'}
      </Button>
      {showSource && (
        <pre className="mt-1 whitespace-pre-wrap rounded bg-muted p-2 font-mono text-xs [overflow-wrap:anywhere]">
          {detail.content}
        </pre>
      )}
    </div>
  )
}

function EntryProperties({ detail }: { detail: KnowledgeDetail }) {
  return (
    <div className="space-y-3 rounded-md border bg-muted/30 p-3">
      {detail.tags.length > 0 && (
        <div className="flex items-center gap-1.5 flex-wrap">
          <span className="text-xs text-muted-foreground font-medium">Tags:</span>
          {detail.tags.map((tag) => (
            <Badge key={tag} variant="secondary" className="max-w-full text-xs [overflow-wrap:anywhere]">
              {tag}
            </Badge>
          ))}
        </div>
      )}

      {detail.affected_patterns?.length > 0 && (
        <PatternBadges
          patterns={detail.affected_patterns}
          bindings={detail.pattern_bindings}
        />
      )}

      {detail.authors && detail.authors.length > 0 && (
        <div className="flex items-center gap-2 text-xs text-muted-foreground">
          <span>Authors:</span>
          <AuthorBadges authors={detail.authors} maxDisplay={5} />
        </div>
      )}

      <EntryDates created={detail.created_at} updated={detail.updated_at} />
      <div className="break-all font-mono text-xs text-muted-foreground">{detail.fqn}</div>
    </div>
  )
}

function EntryDates({ created, updated }: { created: KnowledgeDetail['created_at']; updated: KnowledgeDetail['updated_at'] }) {
  if (!created && !updated) return null
  return (
    <div className="flex flex-wrap items-center gap-4 text-xs text-muted-foreground">
      {created && <span className="flex items-center gap-1">
        <Clock className="h-3 w-3" />
        Created: {formatAbsoluteDate(created)}
      </span>}
      {updated && updated !== created && <span>Updated: {formatAbsoluteDate(updated)}</span>}
    </div>
  )
}

interface EntryActionHandlers {
  onClose: () => void
  onEdit: () => void
  onDelete: () => void
  onRestore: () => void
}

function ReaderTools({ detail, id, open, onToggle, isDeleted, readOnly, actions }: {
  detail: KnowledgeDetail; id: string; open: boolean; onToggle: () => void
  isDeleted: boolean; readOnly: boolean; actions: EntryActionHandlers
}) {
  return (
    <div className="flex shrink-0 flex-wrap items-center justify-between gap-1 border-b px-3 py-1.5 lg:px-4">
      <div className="flex flex-wrap items-center gap-1.5">
        <Button size="sm" variant="outline" className="h-7 px-2 text-xs" onClick={() => void copyEntryId(detail.fqn)}>
          Copy ID
        </Button>
        <Button size="sm" variant={open ? 'secondary' : 'outline'} className="h-7 px-2 text-xs"
          aria-expanded={open} aria-controls={id} onClick={onToggle}>
          Details
        </Button>
      </div>
      <EntryActions isDeleted={isDeleted} readOnly={readOnly} {...actions} />
    </div>
  )
}

async function copyEntryId(fqn: string) {
  if (await copyText(fqn)) toast.success('Entry ID copied')
  else toast.error('Could not copy the entry ID. You can select it under Details.')
}

function ReadingTitle({ title }: { title: string }) {
  const titleRef = useRef<HTMLHeadingElement>(null)
  const id = useId()
  const [expanded, setExpanded] = useState(false)
  const [truncated, setTruncated] = useState(false)
  useLayoutEffect(() => {
    const heading = titleRef.current
    if (!heading || expanded) return
    const measure = () => setTruncated(heading.scrollHeight > heading.clientHeight + 1)
    measure()
    if (typeof ResizeObserver === 'undefined') return
    const observer = new ResizeObserver(measure)
    observer.observe(heading)
    return () => observer.disconnect()
  }, [expanded, title])
  return (
    <div>
      <h2 ref={titleRef} id={id} className={cn('text-lg font-semibold [overflow-wrap:anywhere]', !expanded && 'line-clamp-4 lg:line-clamp-3')}>
        {title}
      </h2>
      {(truncated || expanded) && (
        <Button size="sm" variant="ghost" className="h-7 px-2 text-xs text-muted-foreground"
          aria-expanded={expanded} aria-controls={id} onClick={() => setExpanded(!expanded)}>
          {expanded ? 'Shorten title' : 'Full title'}
        </Button>
      )}
    </div>
  )
}

function EntryBadges({ detail, shown, isDeleted }: { detail: KnowledgeDetail; shown: ShownText; isDeleted: boolean }) {
  return (
    <div className="flex min-w-0 flex-wrap items-center gap-2">
      <Badge className={TYPE_COLORS[detail.type] ?? TYPE_COLORS.note}>{detail.type}</Badge>
      <Badge variant="outline">{detail.format}</Badge>
      <LineRevisionBadge shown={shown} />
      {isDeleted && <Badge variant="destructive" className="text-xs">deleted</Badge>}
      {detail.validation_state === 'unvalidated' && (
        <Tooltip>
          <TooltipTrigger asChild>
            <Badge variant="outline" className="text-xs border-amber-500/30 bg-amber-500/10 text-amber-600 dark:text-amber-400">
              unvalidated
            </Badge>
          </TooltipTrigger>
          <TooltipContent>
            Stored without a syntax check — it was written before validation
            existed, or the validator was unreachable. It may not render.
          </TooltipContent>
        </Tooltip>
      )}
    </div>
  )
}

function EntryActions({ isDeleted, readOnly, onClose, onEdit, onDelete, onRestore }: EntryActionHandlers & {
  isDeleted: boolean
  readOnly: boolean
}) {
  return (
    <div className="flex shrink-0 items-center gap-1">
      {!readOnly && (isDeleted ? (
        <IconAction label="Restore entry" onClick={onRestore}><RotateCcw className="h-4 w-4" /></IconAction>
      ) : (
        <>
          <IconAction label="Edit entry" onClick={onEdit}><Pencil className="h-4 w-4" /></IconAction>
          <IconAction label="Delete entry" onClick={onDelete} className="hover:text-destructive">
            <Trash2 className="h-4 w-4" />
          </IconAction>
        </>
      ))}
      {/* Below lg the way back is the named "Entries" row above the card — one way, not two. */}
      <IconAction label="Close panel" onClick={onClose} className="hidden lg:inline-flex"><X className="h-4 w-4" /></IconAction>
    </div>
  )
}

function IconAction({ label, onClick, className, children }: {
  label: string
  onClick: () => void
  className?: string
  children: ReactNode
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="ghost" size="sm" className={cn('h-8 w-8 p-0', className)} onClick={onClick} aria-label={label}>
          {children}
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  )
}

function EditMode({
  detail,
  isSaving,
  saveError,
  onCancel,
  onSave,
}: {
  detail: KnowledgeDetail
  isSaving: boolean
  saveError?: string | null
  onCancel: () => void
  onSave: (fqn: string, data: KnowledgeUpdateInput) => void
}) {
  // Form state is seeded from `detail` once at mount. The parent attaches a
  // `key={detail.fqn}` to remount this component when the user switches
  // entries, so we never need to sync props → state mid-life.
  const [values, setValues] = useState<KnowledgeFormValues>({
    type: detail.type,
    title: detail.title,
    content: detail.content,
    format: detail.format,
    tags: detail.tags,
    affected_patterns: detail.affected_patterns ?? [],
  })
  const [isValid, setIsValid] = useState(true)

  const handleSave = () => {
    onSave(detail.fqn, {
      title: values.title,
      content: values.content,
      format: values.format,
      tags: values.tags,
      affected_patterns: values.affected_patterns,
    })
  }

  return (
    <Card className="flex h-full flex-col overflow-hidden">
      <CardHeader className="shrink-0 pb-3">
        <div className="flex items-center justify-between gap-2">
          <h2 className="text-lg font-semibold">Edit entry</h2>
          <Tooltip>
            <TooltipTrigger asChild>
              <Button
                variant="ghost"
                size="sm"
                className="h-8 w-8 p-0"
                onClick={onCancel}
                disabled={isSaving}
              >
                <X className="h-4 w-4" />
              </Button>
            </TooltipTrigger>
            <TooltipContent>Cancel edit</TooltipContent>
          </Tooltip>
        </div>
      </CardHeader>

      <Separator className="shrink-0" />

      <CardContent className="min-h-0 flex-1 overflow-y-auto pt-4 space-y-4">
        {saveError && (
          <div className="rounded-md border border-destructive/30 bg-destructive/5 p-3">
            <p className="mb-2 text-xs font-medium text-destructive">
              The entry was not saved
            </p>
            <pre className="overflow-x-auto text-xs font-mono whitespace-pre-wrap text-muted-foreground">
              {saveError}
            </pre>
          </div>
        )}
        <KnowledgeForm
          mode="edit"
          idPrefix={`edit-${detail.fqn}`}
          initialValues={{
            type: detail.type,
            title: detail.title,
            content: detail.content,
            format: detail.format,
            tags: detail.tags,
            affected_patterns: detail.affected_patterns ?? [],
          }}
          onChange={(next, valid) => {
            setValues(next)
            setIsValid(valid)
          }}
        />
      </CardContent>

      {/* Pinned action bar — stays reachable while the form body scrolls. */}
      <div className="shrink-0 flex justify-end gap-2 border-t p-4">
        <Button variant="outline" onClick={onCancel} disabled={isSaving}>
          Cancel
        </Button>
        <Button onClick={handleSave} disabled={!isValid || isSaving}>
          {isSaving ? 'Saving...' : 'Save'}
        </Button>
      </div>
    </Card>
  )
}
