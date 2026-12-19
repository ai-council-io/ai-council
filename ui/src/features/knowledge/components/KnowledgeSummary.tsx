import { useLayoutEffect, useRef, useState, type ReactNode } from 'react'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { cn } from '@/lib/utils'
import type { KnowledgeItem } from '@/types/api'

interface Props {
  entry: KnowledgeItem
  query: string
  differenceAt?: number
  selected?: boolean
  onOpen?: (id: string) => void
  actions?: ReactNode
}

function useMeasureSummary(measure: () => void, element: HTMLElement | null) {
  useLayoutEffect(() => {
    measure()
    if (!element) return
    const observer = new ResizeObserver(measure)
    observer.observe(element)
    document.fonts?.addEventListener('loadingdone', measure)
    return () => {
      observer.disconnect()
      document.fonts?.removeEventListener('loadingdone', measure)
    }
  }, [measure, element])
}

function hiddenDifference(title: HTMLElement, offset: number | undefined, bottom: number) {
  const node = title.firstChild
  const text = node?.textContent ?? ''
  if (offset === undefined || !node || offset >= text.length) return ''
  const range = document.createRange()
  range.setStart(node, offset)
  range.setEnd(node, offset + 1)
  if (range.getBoundingClientRect().top < bottom - 2) return ''
  const start = Math.max(text.lastIndexOf(' ', offset - 1) + 1, offset - 16)
  const end = text.indexOf(' ', offset + 1)
  return text.slice(start, Math.min(end === -1 ? text.length : end, offset + 24))
}

function useTitleLayout(title: HTMLSpanElement | null, offset?: number) {
  const [cut, setCut] = useState(false)
  const [difference, setDifference] = useState('')
  useMeasureSummary(() => {
    if (!title || !title.clientWidth) return
    const height = parseFloat(getComputedStyle(title).lineHeight) * 2
    const clipped = title.scrollHeight > height + 1
    setCut(clipped)
    setDifference(clipped ? hiddenDifference(title, offset, title.getBoundingClientRect().top + height) : '')
  }, title)
  return { cut, difference }
}

function SummaryTitle({ entry, selected, onOpen, expanded, setTitle }: Props & {
  expanded: boolean; setTitle: (el: HTMLSpanElement | null) => void
}) {
  const text = <span ref={setTitle} className={cn('block [overflow-wrap:anywhere]', !expanded && 'line-clamp-2')}>{entry.title}</span>
  return <h3 className={cn('min-w-0 flex-1 text-sm font-semibold', entry.deleted_at && 'line-through')}>
    {onOpen ? <button type="button" data-list-entry={entry.fqn} aria-current={selected || undefined}
      className="block w-full rounded-sm text-left focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-ring"
      onClick={(event) => { event.stopPropagation(); onOpen(entry.fqn) }}>{text}</button> : text}
  </h3>
}

function useTagOverflow(row: HTMLDivElement | null) {
  const [overflow, setOverflow] = useState(false)
  useMeasureSummary(() => {
    if (!row?.clientWidth) return
    const badges = Array.from(row.children)
    const widths = badges.reduce((sum, badge) => sum + badge.getBoundingClientRect().width, 0)
    setOverflow(widths + Math.max(0, badges.length - 1) * parseFloat(getComputedStyle(row).columnGap) > row.clientWidth)
  }, row)
  return overflow
}

function OrdinaryTags({ tags, expanded, query, rowRef, overflow }: {
  tags: string[]; expanded: boolean; query: string; rowRef: (el: HTMLDivElement | null) => void; overflow: boolean
}) {
  const match = tags.find(tag => tag.toLowerCase() === query.trim().toLowerCase())
  const priority = match ? [match, ...tags.filter(tag => tag !== match)] : tags
  const visible = expanded || !overflow ? null : priority.slice(0, 2)
  return tags.length > 0 && <div ref={rowRef} className="relative flex flex-wrap gap-1 overflow-clip">
    {tags.map(tag => <Badge key={tag} variant="secondary" className={cn(
      'max-w-full w-max [overflow-wrap:anywhere]', visible && !visible.includes(tag) && 'invisible absolute left-0 top-0',
    )}>{tag}</Badge>)}
  </div>
}

function splitTags(tags: string[]) {
  const important: string[] = []
  const ordinary: string[] = []
  for (const tag of tags) {
    if (/^(?:defect-)?(?:status|severity)-/.test(tag)) important.push(tag)
    else ordinary.push(tag)
  }
  return { important, ordinary }
}

export function KnowledgeSummary(props: Props) {
  const { entry, query, differenceAt, actions } = props
  const [expanded, setExpanded] = useState(false)
  const [title, setTitle] = useState<HTMLSpanElement | null>(null)
  const [row, setRow] = useState<HTMLDivElement | null>(null)
  const { cut, difference } = useTitleLayout(title, differenceAt)
  const overflow = useTagOverflow(row)
  const { important, ordinary: tags } = splitTags(entry.tags)
  const hidden = overflow ? Math.max(0, tags.length - 2) : 0
  const restore = useRef(false)
  useLayoutEffect(() => {
    if (restore.current) title?.scrollIntoView({ block: 'nearest' })
    restore.current = false
  }, [expanded, title])
  return <>
    <div className="flex items-start gap-2"><SummaryTitle {...props} expanded={expanded} setTitle={setTitle} />{actions}</div>
    {!expanded && difference && <p className="text-sm [overflow-wrap:anywhere]">{difference}</p>}
    {important.length > 0 && <div className="flex flex-wrap gap-1">{important.map(tag =>
      <Badge key={tag} variant="outline" className="max-w-full [overflow-wrap:anywhere]">{tag}</Badge>)}</div>}
    <OrdinaryTags tags={tags} query={query} expanded={expanded} rowRef={setRow} overflow={overflow} />
    {(cut || hidden > 0) && <Button variant="ghost" size="sm" className="self-start" aria-expanded={expanded}
      onClick={event => { event.stopPropagation(); restore.current = expanded; setExpanded(!expanded) }}>
      {expanded ? 'Show less' : hidden ? `Show more (+${hidden} tags)` : 'Show full title'}
    </Button>}
  </>
}
