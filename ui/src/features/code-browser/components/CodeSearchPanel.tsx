import { useState, useEffect, useRef } from 'react'
import { FileCode } from 'lucide-react'
import { useCodeSearch } from '../api/use-code-search'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { SearchInput } from '@/components/common/SearchInput'

interface CodeSearchPanelProps {
  projectId: string | undefined
  onNavigate: (filePath: string, line: number) => void
}

export function CodeSearchPanel({ projectId, onNavigate }: CodeSearchPanelProps) {
  const [input, setInput] = useState('')
  const [query, setQuery] = useState('')
  const timerRef = useRef<ReturnType<typeof setTimeout>>(undefined)

  useEffect(() => () => clearTimeout(timerRef.current), [])

  function handleInputChange(value: string) {
    setInput(value)
    clearTimeout(timerRef.current)
    if (value.length >= 2) {
      timerRef.current = setTimeout(() => setQuery(value), 300)
    } else {
      setQuery('')
    }
  }

  const { data, isLoading } = useCodeSearch(projectId, query)

  return (
    <div className="flex h-full flex-col">
      <div className="border-b px-3 py-2">
        <SearchInput
          value={input}
          onValueChange={handleInputChange}
          placeholder="Search code content..."
        />
      </div>

      <div className="flex-1 overflow-auto">
        {isLoading && (
          <div className="flex items-center justify-center py-8">
            <LoadingSpinner size={20} />
          </div>
        )}

        {!isLoading && data && data.matches.length === 0 && query.length >= 2 && (
          <div className="py-8 text-center text-sm text-muted-foreground">
            No matches found
          </div>
        )}

        {!isLoading && data && data.matches.length > 0 && (
          <div className="py-1">
            <div className="px-3 py-1.5 text-xs text-muted-foreground">
              {data.total} match{data.total !== 1 ? 'es' : ''}
              {data.truncated && ' (truncated)'}
              {data.capped_files && data.capped_files.length > 0 && (
                <span
                  title={data.capped_files
                    .map((c) => `${c.file_path}: ${c.shown_matches} of ${c.total_matches}`)
                    .join('\n')}
                >
                  {' '}
                  · {data.capped_files.length} file
                  {data.capped_files.length !== 1 ? 's' : ''} capped
                </span>
              )}
            </div>
            {data.matches.map((match, i) => (
              <button
                key={`${match.file_path}:${match.line_number}-${i}`}
                type="button"
                className="flex w-full items-start gap-2 px-3 py-2 text-left hover:bg-accent/50 transition-colors"
                onClick={() => onNavigate(match.file_path, match.line_number)}
              >
                <FileCode className="h-3.5 w-3.5 mt-0.5 shrink-0 text-muted-foreground" />
                <div className="min-w-0 flex-1">
                  <div className="flex items-baseline gap-2">
                    <span className="text-xs font-medium truncate">
                      {match.file_path.split('/').pop()}
                    </span>
                    <span className="text-[10px] text-muted-foreground tabular-nums shrink-0">
                      :{match.line_number}
                    </span>
                  </div>
                  <div className="mt-0.5 font-mono text-[11px] text-muted-foreground truncate">
                    {match.line_content.trim()}
                  </div>
                  <div className="text-[10px] text-muted-foreground/60 truncate">
                    {match.file_path}
                  </div>
                </div>
              </button>
            ))}
          </div>
        )}

        {!query && (
          <div className="py-8 text-center text-sm text-muted-foreground">
            Type at least 2 characters to search
          </div>
        )}
      </div>
    </div>
  )
}
