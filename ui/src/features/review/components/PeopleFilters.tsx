import { Check, ChevronsUpDown } from 'lucide-react'
import { useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { SearchInput } from '@/components/common/SearchInput'
import { cn } from '@/lib/utils'
import {
  FACETS_LISTED,
  personName,
  pickFacets,
  type PeopleFilter,
  type PersonFacet,
} from '../lib/review-people'

/** From how many entries a filter offers its search box — as the company switcher does. */
const SEARCH_THRESHOLD = 8

/**
 * The review list's two filters — who opened a change, who is asked to review it — and, while
 * either is set, how much of the list they leave and the way back.
 *
 * A dropdown rather than a row of chips: one repository measured 66 authors in 100 open pull
 * requests. Each dropdown lists everyone the list names (its facets come from the whole list,
 * their counts from what the OTHER filter leaves — `lib/review-people`), draws at most
 * `FACETS_LISTED` rows and leaves the rest to its search, and never loses the active choice.
 */
export function PeopleFilters({
  authors,
  reviewers,
  filter,
  onPick,
  onClear,
  shown,
  total,
  noReviewerLabel,
  reviewerNote,
}: {
  authors: PersonFacet[]
  reviewers: PersonFacet[]
  filter: PeopleFilter
  onPick: (which: keyof PeopleFilter, key: string) => void
  onClear: () => void
  /** Changes the filters leave, and changes listed. */
  shown: number
  total: number
  /** How "nobody is asked to review" reads for the forges listed. */
  noReviewerLabel: string
  /** What the reviewer filter cannot see (GitHub's listing), or empty. */
  reviewerNote: string
}) {
  const filtering = filter.author !== '' || filter.reviewer !== ''
  return (
    <div className="flex flex-wrap items-center gap-2">
      <PersonFilter
        label="Author"
        allLabel="All authors"
        noneLabel=""
        facets={authors}
        active={filter.author}
        onPick={(key) => onPick('author', key)}
      />
      <PersonFilter
        label="Reviewer"
        allLabel="All reviewers"
        noneLabel={noReviewerLabel}
        facets={reviewers}
        active={filter.reviewer}
        onPick={(key) => onPick('reviewer', key)}
        note={reviewerNote}
      />
      {filtering && (
        <span className="flex items-center gap-2 text-xs text-muted-foreground">
          <span className="tabular-nums">{`${shown} of ${total} changes`}</span>
          <Button variant="link" size="sm" className="h-auto px-0 text-xs" onClick={onClear}>
            Clear filters
          </Button>
        </span>
      )}
    </div>
  )
}

function PersonFilter({
  label,
  allLabel,
  noneLabel,
  facets,
  active,
  onPick,
  note = '',
}: {
  label: string
  allLabel: string
  noneLabel: string
  facets: PersonFacet[]
  active: string
  onPick: (key: string) => void
  note?: string
}) {
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')
  const nameOf = (facet: PersonFacet) => (facet.person ? personName(facet.person) : noneLabel)
  const current = facets.find((f) => f.key === active)
  const value = active === '' ? 'all' : current ? nameOf(current) : active
  const { shown, more } = pickFacets(facets, query, active, FACETS_LISTED)

  return (
    <DropdownMenu
      open={open}
      onOpenChange={(v) => {
        setOpen(v)
        if (!v) setQuery('')
      }}
    >
      <DropdownMenuTrigger asChild>
        <Button variant={active ? 'default' : 'outline'} size="sm" className="max-w-full gap-1.5">
          {/* The space is for the accessible name: "Author: all", not "Author:all". */}
          <span className="shrink-0">{label}:</span>{' '}
          <span className="min-w-0 max-w-[12rem] truncate">{value}</span>
          <ChevronsUpDown className="h-3.5 w-3.5 shrink-0 opacity-60" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-72">
        <DropdownMenuLabel className="text-xs font-medium text-muted-foreground">{label}</DropdownMenuLabel>
        {facets.length > SEARCH_THRESHOLD && (
          <div className="px-1 py-1">
            <SearchInput
              size="sm"
              value={query}
              onValueChange={setQuery}
              // The menu's type-ahead would take the keys a person types into the search.
              onKeyDown={(e) => e.stopPropagation()}
              placeholder="Search…"
              aria-label={`Search ${label.toLowerCase()}s`}
              inputClassName="text-sm"
              autoFocus
            />
          </div>
        )}
        <DropdownMenuSeparator />
        <div className="max-h-72 overflow-y-auto">
          <DropdownMenuItem onSelect={() => onPick('')} className="gap-2">
            <span className="flex-1 truncate">{allLabel}</span>
            <Check className={cn('h-4 w-4 shrink-0', active === '' ? 'opacity-100' : 'opacity-0')} />
          </DropdownMenuItem>
          {shown.map((facet) => (
            <DropdownMenuItem key={facet.key} onSelect={() => onPick(facet.key)} className="gap-2">
              <span className="min-w-0 flex-1 truncate">
                {nameOf(facet)}
                {facet.person?.name && (
                  <span className="ml-1.5 text-xs text-muted-foreground">@{facet.person.username}</span>
                )}
              </span>
              <span className="shrink-0 text-xs tabular-nums text-muted-foreground">{facet.count}</span>
              <Check
                className={cn('h-4 w-4 shrink-0', facet.key === active ? 'opacity-100' : 'opacity-0')}
              />
            </DropdownMenuItem>
          ))}
          {shown.length === 0 && query && (
            <div className="px-2 py-3 text-center text-xs text-muted-foreground">No matches.</div>
          )}
          {more > 0 && (
            <div className="px-2 py-1.5 text-xs text-muted-foreground">
              {`${more} more — type a name to find them.`}
            </div>
          )}
        </div>
        {note && (
          <>
            <DropdownMenuSeparator />
            <p className="px-2 py-1.5 text-xs text-muted-foreground">{note}</p>
          </>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
