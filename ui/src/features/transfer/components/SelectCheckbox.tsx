import { cn } from '@/lib/utils'

interface SelectCheckboxProps {
  checked: boolean
  onToggle: () => void
  label: string
  className?: string
}

/**
 * Small square checkbox for multi-select lists.
 *
 * There is no shadcn Checkbox in this project, so this mirrors the
 * FileTree stage-checkbox pattern (a role="checkbox" button with an
 * inline check glyph). Stops click propagation so a checkbox inside a
 * clickable card row toggles only itself.
 */
export function SelectCheckbox({
  checked,
  onToggle,
  label,
  className,
}: SelectCheckboxProps) {
  return (
    <button
      type="button"
      role="checkbox"
      aria-checked={checked}
      aria-label={label}
      onClick={(e) => {
        e.stopPropagation()
        onToggle()
      }}
      className={cn(
        'w-4 h-4 shrink-0 inline-flex items-center justify-center',
        'border rounded-sm transition-colors',
        checked
          ? 'border-primary bg-primary text-primary-foreground'
          : 'border-border/70 bg-background text-transparent hover:border-foreground/50',
        className,
      )}
    >
      {checked ? (
        <svg viewBox="0 0 12 12" className="h-2.5 w-2.5" aria-hidden="true">
          <path
            d="M2.5 6.5L5 9L9.5 3.5"
            fill="none"
            stroke="currentColor"
            strokeWidth="1.6"
            strokeLinecap="round"
            strokeLinejoin="round"
          />
        </svg>
      ) : null}
    </button>
  )
}
