import { Highlight, themes } from 'prism-react-renderer'
import { cn } from '@/lib/utils'
import { useIsDark } from '@/lib/use-is-dark'

// Must import prism-setup BEFORE language components — it assigns Prism to globalThis
// so that prismjs grammar registrations can find it.
import './prism-setup'
// Order matters: markup → markup-templating → php (dependency chain)
import 'prismjs/components/prism-markup'
import 'prismjs/components/prism-markup-templating'
import 'prismjs/components/prism-php'
import 'prismjs/components/prism-python'
// C family — prism-cpp depends on prism-c, both depend on prism-clike.
import 'prismjs/components/prism-clike'
import 'prismjs/components/prism-c'
import 'prismjs/components/prism-cpp'
import 'prismjs/components/prism-csharp'
import 'prismjs/components/prism-bash'
import 'prismjs/components/prism-json'
import 'prismjs/components/prism-css'
import 'prismjs/components/prism-yaml'
import 'prismjs/components/prism-sql'
import 'prismjs/components/prism-go'
import 'prismjs/components/prism-rust'
import 'prismjs/components/prism-java'
import 'prismjs/components/prism-kotlin'
import 'prismjs/components/prism-ruby'
import 'prismjs/components/prism-markdown'

interface SyntaxHighlightProps {
  code: string
  language?: string
  startLine?: number | null
  /** Lines to emphasise, by line NUMBER (both ends inclusive) — what a finding is about. */
  focus?: { first: number; last: number }
  /**
   * Line numbers a change ADDED. Given at all, the block grows a gutter column with
   * a `+` on those lines, so the sign survives a reader who cannot tell the tint.
   */
  added?: ReadonlySet<number>
}

export function SyntaxHighlight({
  code,
  language = 'php',
  startLine,
  focus,
  added,
}: SyntaxHighlightProps) {
  const lineOffset = startLine ?? 1
  const isDark = useIsDark()
  const theme = isDark ? themes.oneDark : themes.oneLight
  // A block that marks lines is read like a diff: its rows run to both borders, so
  // the padding moves from the block into the cells. A plain block keeps its frame.
  const marks = focus !== undefined || added !== undefined

  return (
    <Highlight theme={theme} code={code} language={language}>
      {({ style, tokens, getLineProps, getTokenProps }) => (
        <pre
          className={cn('overflow-x-auto rounded text-xs leading-relaxed', !marks && 'p-3')}
          style={{ ...style, margin: 0 }}
        >
          {/* One explicit table, at least as wide as the block, whose text column takes
              the spare width: rows left to an anonymous table shrink to the longest
              line and take their tint with them. */}
          <div className="table min-w-full">
            {tokens.map((line, i) => {
              const number = lineOffset + i
              const isFocus = focus !== undefined && number >= focus.first && number <= focus.last
              const isAdded = added?.has(number) ?? false
              const { className: _prism, ...lineProps } = getLineProps({ line })
              return (
                <div
                  key={i}
                  {...lineProps}
                  data-line={number}
                  data-focus={isFocus ? 'true' : undefined}
                  data-added={isAdded ? 'true' : undefined}
                  className={cn(
                    'table-row',
                    // The finding's own lines outrank the change's: amber is what the
                    // reader is pointed at, the green only says the line is new.
                    isFocus ? 'bg-amber-400/20' : isAdded && 'bg-emerald-500/10',
                  )}
                >
                  <span
                    className={cn(
                      'table-cell select-none text-right',
                      marks ? 'px-3' : 'pr-4',
                      isFocus ? 'font-medium text-amber-700 dark:text-amber-300' : 'text-zinc-500 opacity-60',
                    )}
                    style={{ minWidth: '2.5rem' }}
                  >
                    {number}
                  </span>
                  {added && (
                    <span
                      aria-hidden
                      className="table-cell select-none pr-2 text-emerald-700 dark:text-emerald-400"
                    >
                      {isAdded ? '+' : ' '}
                    </span>
                  )}
                  <span className={cn('table-cell w-full', marks && 'pr-4')}>
                    {line.map((token, j) => (
                      <span key={j} {...getTokenProps({ token })} />
                    ))}
                  </span>
                </div>
              )
            })}
          </div>
        </pre>
      )}
    </Highlight>
  )
}
