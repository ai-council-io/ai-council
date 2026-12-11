import { useEffect, useState } from 'react'
import { SearchInput } from './SearchInput'

/** How long the box waits after the last keystroke before the page is told. */
export const SEARCH_DEBOUNCE_MS = 250

interface DebouncedSearchBoxProps {
  /** The search the page has asked the server — set from outside too (a tag picked in a notice). */
  query: string
  onCommit: (query: string) => void
  placeholder: string
  /** Width of the field, e.g. `w-52`. */
  className?: string
  /** The field's accessible name, when the placeholder is not enough to say what it searches. */
  label?: string
}

/**
 * A search box that holds its own text and tells the page only when the person pauses (ADR-203).
 *
 * The text changes on every keystroke; the question the page asks the server changes only after
 * a pause. Kept in the page, the text re-rendered the page — and every row in it — on each key:
 * ~1.1 s of frozen renderer per keystroke on the Knowledge page of keycloak (3 251 entries,
 * 2026-10-12). Here a keystroke re-renders this box alone, and the page hears the trimmed query.
 *
 * Clearing is not typing: the × and Escape tell the page at once, and a search still waiting
 * out its pause is dropped.
 */
export function DebouncedSearchBox({ query, onCommit, placeholder, className, label }: Readonly<DebouncedSearchBoxProps>) {
  const [text, setText] = useState(query)
  const [shownQuery, setShownQuery] = useState(query)

  // A query set from outside (a tag picked in a notice, a cleared filter) is shown in the box —
  // adjusted while rendering, React's pattern for state that follows a prop, not in an effect.
  if (query !== shownQuery) {
    setShownQuery(query)
    if (text.trim() !== query) setText(query)
  }

  useEffect(() => {
    const committed = text.trim()
    if (committed === query) return
    const timer = setTimeout(() => onCommit(committed), SEARCH_DEBOUNCE_MS)
    return () => clearTimeout(timer)
  }, [text, query, onCommit])

  const clear = () => {
    setText('')
    onCommit('')
  }

  return (
    <SearchInput
      size="sm"
      value={text}
      onValueChange={setText}
      onClear={clear}
      placeholder={placeholder}
      className={className}
      aria-label={label}
    />
  )
}
