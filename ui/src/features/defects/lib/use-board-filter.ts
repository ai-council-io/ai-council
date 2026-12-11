import { useCallback, useMemo } from 'react'
import { useSearchParams } from 'react-router'
import { SORTS, TABS, defaultSort, type BoardFilter, type SortKey, type StatusTab } from './board'

type ViewKey = 'severity' | 'component' | 'branch' | 'tab' | 'sort' | 'triage' | 'q'

/**
 * The page's view state lives in the address, so a triage view is a link: the tab, its order, the filters
 * (severity, component, needs triage, the title search) and the branch.
 */
export interface BoardView extends BoardFilter {
  /** The line the register is read from and written from; `''` is the default-branch view. */
  branch: string
  tab: StatusTab
  sort: SortKey
  triage: boolean
  /** The title search, as typed; `''` for none. */
  q: string
  set: (key: ViewKey, value: string) => void
  /** Drops the filters that narrow the list — never the tab, the order or the branch. */
  clear: () => void
}

function oneOf<T extends string>(value: string | null, allowed: readonly T[], fallback: T): T {
  return value && (allowed as readonly string[]).includes(value) ? (value as T) : fallback
}

type ViewState = Omit<BoardView, 'set' | 'clear'>

/** The view the address names; a value it does not know reads as the default. */
function readView(params: URLSearchParams): ViewState {
  const tab = oneOf(params.get('tab'), TABS, 'open')
  return {
    severity: params.get('severity') ?? '',
    component: params.get('component') ?? '',
    branch: params.get('branch') ?? '',
    tab,
    sort: oneOf(params.get('sort'), SORTS, defaultSort(tab)),
    triage: params.get('triage') === '1',
    q: params.get('q') ?? '',
  }
}

export function useBoardFilter(): BoardView {
  const [params, setParams] = useSearchParams()
  const { severity, component, branch, tab, sort, triage, q } = readView(params)

  const set = useCallback(
    (key: ViewKey, value: string) => {
      const next = new URLSearchParams(params)
      if (value) next.set(key, value)
      else next.delete(key)
      // A tab brings its own order unless the reader names one again.
      if (key === 'tab') next.delete('sort')
      setParams(next, { replace: true })
    },
    [params, setParams],
  )

  const clear = useCallback(() => {
    const next = new URLSearchParams(params)
    next.delete('severity')
    next.delete('component')
    next.delete('triage')
    next.delete('q')
    setParams(next, { replace: true })
  }, [params, setParams])

  return useMemo(
    () => ({ severity, component, branch, tab, sort, triage, q, set, clear }),
    [severity, component, branch, tab, sort, triage, q, set, clear],
  )
}
