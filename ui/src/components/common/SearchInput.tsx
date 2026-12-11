import { useRef, type ComponentProps, type KeyboardEvent } from 'react'
import { Search, X } from 'lucide-react'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'

/**
 * The × that empties a search — one glyph and one name wherever a person searches. `SearchInput`
 * places it; a search drawn in a shell of its own (the header search) places it itself.
 */
export function ClearSearchButton({
  onClear,
  className,
}: Readonly<{ onClear: () => void; className?: string }>) {
  return (
    <button
      type="button"
      aria-label="Clear search"
      title="Clear search"
      // The focus stays in the field: a search whose results show while it is focused would
      // otherwise close under the click.
      onMouseDown={(e) => e.preventDefault()}
      onClick={onClear}
      className={cn(
        'inline-flex h-6 w-6 shrink-0 items-center justify-center rounded-sm text-muted-foreground transition-colors',
        'hover:bg-accent hover:text-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring',
        className,
      )}
    >
      <X className="h-3.5 w-3.5" />
    </button>
  )
}

type SearchInputProps = Omit<ComponentProps<'input'>, 'type' | 'value' | 'onChange' | 'size'> & {
  value: string
  onValueChange: (value: string) => void
  /** What emptying the field does when it is more than an empty value — a debounced search
   *  tells its page at once instead of after the pause. Defaults to `onValueChange('')`. */
  onClear?: () => void
  /** `sm` for toolbars and menus (32 px), `default` for forms and dialogs (36 px). */
  size?: 'sm' | 'default'
  /** Classes of the field's frame: its width and place in the row. */
  className?: string
  /** Classes of the input itself: its typeface. */
  inputClassName?: string
}

/**
 * A search field: the magnifier, the input, and a way to take the search back — the × button
 * while there is text, and Escape (ADR-203).
 *
 * Escape in a field with text empties it and stops there; in an empty field it goes on to the
 * page, so whatever layer sits beneath — a panel, a menu — closes as it always did. A Radix
 * dialog or menu hears Escape before the field does (its listener is on the document, in the
 * capture phase) and closes with the text in it; this field cannot hold it back.
 *
 * Every search field of the app is this one: `SearchInput.guard.test.ts` fails on a magnifier
 * laid over an input by hand.
 */
export function SearchInput({
  value,
  onValueChange,
  onClear,
  size = 'default',
  className,
  inputClassName,
  disabled,
  onKeyDown,
  ...inputProps
}: Readonly<SearchInputProps>) {
  const inputRef = useRef<HTMLInputElement>(null)
  const small = size === 'sm'

  const clear = () => {
    if (onClear) onClear()
    else onValueChange('')
    inputRef.current?.focus()
  }

  const handleKeyDown = (e: KeyboardEvent<HTMLInputElement>) => {
    if (e.key === 'Escape' && value !== '') {
      e.preventDefault()
      e.stopPropagation()
      clear()
    }
    onKeyDown?.(e)
  }

  return (
    <div className={cn('relative', className)}>
      <Search
        aria-hidden
        className={cn(
          'pointer-events-none absolute top-1/2 -translate-y-1/2 text-muted-foreground',
          small ? 'left-2.5 h-3.5 w-3.5' : 'left-3 h-4 w-4',
        )}
      />
      <Input
        {...inputProps}
        ref={inputRef}
        type="text"
        value={value}
        onChange={(e) => onValueChange(e.target.value)}
        onKeyDown={handleKeyDown}
        disabled={disabled}
        className={cn(small ? 'h-8 pl-8 pr-8 text-xs' : 'pl-9 pr-9', inputClassName)}
      />
      {value !== '' && !disabled && (
        <ClearSearchButton
          onClear={clear}
          className={cn('absolute top-1/2 -translate-y-1/2', small ? 'right-1' : 'right-1.5')}
        />
      )}
    </div>
  )
}
