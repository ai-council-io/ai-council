import { useMemo, useState } from 'react'
import { Building2, Check, ChevronsUpDown } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { SearchInput } from '@/components/common/SearchInput'
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu'
import { cn } from '@/lib/utils'
import {
  useCompanies,
  useSwitchCompany,
  type CompanyView,
} from '@/features/companies/api/use-companies'

// Stable empty reference so `?? EMPTY` doesn't create a new array each render
// (which would defeat the useMemo below).
const EMPTY: CompanyView[] = []

/**
 * Active-company switcher in the app header (ADR-041 phase 5.2). Refined-minimal to
 * sit quietly beside the Settings + user-avatar controls. A platform admin lives
 * outside companies and may enter any of them, so the list can be large — a
 * search box filters it once it grows past a handful. With a single membership it
 * collapses to a static label (nothing to switch to).
 */
const SEARCH_THRESHOLD = 6

export function CompanySwitcher() {
  const { data } = useCompanies()
  const switchCompany = useSwitchCompany()
  const [open, setOpen] = useState(false)
  const [query, setQuery] = useState('')

  const companies = data?.companies ?? EMPTY
  const activeId = data?.active_company_id ?? ''
  const active = companies.find((c) => c.id === activeId) ?? companies[0]

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase()
    if (!q) return companies
    return companies.filter(
      (c) => c.name.toLowerCase().includes(q) || (c.slug ?? '').toLowerCase().includes(q),
    )
  }, [companies, query])

  // Nothing resolved yet (or no memberships) — render nothing rather than a
  // flicker of an empty control.
  if (!active) return null

  // Single company: a quiet, non-interactive label.
  if (companies.length <= 1) {
    return (
      // Informational only, so a phone does without it.
      <div className="hidden items-center gap-1.5 px-2 text-sm font-medium text-muted-foreground sm:flex">
        <Building2 className="h-4 w-4 shrink-0" />
        <span className="max-w-[12rem] truncate" title={active.name}>
          {active.name}
        </span>
      </div>
    )
  }

  const showSearch = companies.length > SEARCH_THRESHOLD

  return (
    <DropdownMenu open={open} onOpenChange={(v) => { setOpen(v); if (!v) setQuery('') }}>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="sm"
          className="h-10 gap-1.5 px-2 text-sm font-medium md:h-8"
          disabled={switchCompany.isPending}
          // On a phone the name is hidden to keep the header on screen; the title
          // still names the control there, and the menu names every company.
          title={active.name}
        >
          <Building2 className="h-4 w-4 shrink-0 text-muted-foreground" />
          <span className="hidden max-w-[10rem] truncate sm:inline">
            {active.name}
          </span>
          <ChevronsUpDown className="h-3.5 w-3.5 shrink-0 text-muted-foreground" />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start" className="w-64">
        <DropdownMenuLabel className="text-xs font-medium uppercase tracking-wide text-muted-foreground">
          Companies
        </DropdownMenuLabel>
        {showSearch && (
          <div className="px-1 py-1">
            <SearchInput
              size="sm"
              value={query}
              onValueChange={setQuery}
              // The menu's type-ahead would take the keys a person types into the search.
              onKeyDown={(e) => e.stopPropagation()}
              placeholder="Search…"
              inputClassName="text-sm"
              autoFocus
            />
          </div>
        )}
        <DropdownMenuSeparator />
        <div className="max-h-72 overflow-y-auto">
          {filtered.length === 0 ? (
            <div className="px-2 py-3 text-center text-xs text-muted-foreground">
              No matches.
            </div>
          ) : (
            filtered.map((c) => {
              const isActive = c.id === activeId
              return (
                <DropdownMenuItem
                  key={c.id}
                  disabled={switchCompany.isPending}
                  onClick={() => {
                    if (!isActive) switchCompany.mutate(c.id)
                  }}
                  className="gap-2"
                >
                  <Building2 className="h-4 w-4 shrink-0 text-muted-foreground" />
                  <span className="flex-1 truncate" title={c.name}>
                    {c.name}
                  </span>
                  {c.is_company_manager && (
                    <span className="rounded bg-muted px-1.5 py-0.5 text-[10px] font-medium uppercase tracking-wide text-muted-foreground">
                      Manager
                    </span>
                  )}
                  <Check
                    className={cn(
                      'h-4 w-4 shrink-0',
                      isActive ? 'opacity-100' : 'opacity-0',
                    )}
                  />
                </DropdownMenuItem>
              )
            })
          )}
        </div>
      </DropdownMenuContent>
    </DropdownMenu>
  )
}
