import { useState, useCallback } from 'react'
import { useMutation } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { SourceReferences } from '@/features/chat/components/SourceReferences'
import { Loader2, Search, ChevronDown } from 'lucide-react'
import type { QueryResponse } from '@/types/api'

interface ExplainPanelProps {
  projectId: string
  /**
   * A retrieval QUERY, not a prompt. Every call site used to pass an instruction addressed to a
   * model ("Analyze the god_component smell… 1. What specific code structure causes this?…").
   * There is no model on this path — Council synthesizes nothing (ADR-072) — so that text went
   * straight into the retrievers, where a wall of instruction drowns the two or three terms that
   * actually identify the thing. The queries are now the identifying terms: FQNs, a package name,
   * a smell type.
   */
  question: string
  triggerLabel?: string
}

/**
 * What the knowledge base holds about the thing next to this button.
 *
 * It was called "Explain" and it rendered its answer as Markdown, because it was built when a
 * `/query` LLM was expected to write one. That LLM never ran on any installation: the API-key
 * substrate defaulted to `provider: none` and was removed. So the panel now says what it shows —
 * retrieved rows, ranked — and shows them as text rather than as prose, because an excerpt of
 * graph output is not Markdown and reflowing it as Markdown mangles it.
 */
export function ExplainPanel({
  projectId,
  question,
  triggerLabel = 'Evidence',
}: ExplainPanelProps) {
  const [open, setOpen] = useState(false)

  const mutation = useMutation({
    mutationFn: async () => {
      const resp = await apiClient.post<QueryResponse>('/query', {
        project_id: projectId,
        question,
      })
      return resp.data
    },
  })

  const handleClick = useCallback(() => {
    if (mutation.data || mutation.isPending) {
      setOpen((v) => !v)
      return
    }
    setOpen(true)
    mutation.mutate()
  }, [mutation])

  return (
    <div className="mt-2">
      <button
        type="button"
        className="inline-flex items-center gap-1.5 text-xs px-2.5 py-1.5 rounded border hover:bg-muted/50 transition-colors text-muted-foreground hover:text-foreground"
        onClick={handleClick}
        disabled={mutation.isPending}
      >
        {mutation.isPending ? (
          <Loader2 className="h-3.5 w-3.5 animate-spin" />
        ) : open ? (
          <ChevronDown className="h-3.5 w-3.5" />
        ) : (
          <Search className="h-3.5 w-3.5" />
        )}
        {triggerLabel}
      </button>

      {open && (
        <div className="mt-2 rounded-lg border bg-card p-3">
          {mutation.isPending && (
            <div className="flex items-center gap-2 text-sm text-muted-foreground">
              <Loader2 className="h-4 w-4 animate-spin" />
              Searching the knowledge base…
            </div>
          )}

          {mutation.isError && (
            <p className="text-sm text-destructive dark:text-red-400">
              {mutation.error instanceof Error
                ? mutation.error.message
                : 'The search could not be run'}
            </p>
          )}

          {mutation.data && (
            <div>
              {/*
                A retriever that could not be read, said BEFORE the content and in the same
                words every other degraded surface uses. Without it a short answer and an
                outage look identical on this panel — and the panel's whole promise is that
                what it shows came from the base.
              */}
              {mutation.data.degraded && mutation.data.degraded.length > 0 && (
                <div className="mb-3 rounded border border-amber-500/40 bg-amber-500/10 p-2">
                  <p className="text-xs font-medium text-amber-700 dark:text-amber-300">
                    Incomplete — part of the retrieval could not be read. An empty result
                    below is a failure, not a fact.
                  </p>
                  <ul className="mt-1 space-y-0.5">
                    {mutation.data.degraded.map((d) => (
                      <li
                        key={`${d.kind}:${d.target}`}
                        className="text-xs text-amber-700/90 dark:text-amber-300/90"
                      >
                        <span className="font-mono">{d.kind}</span>
                        {d.target ? ` (${d.target})` : ''}
                        {d.detail ? ` — ${d.detail}` : ''}
                      </li>
                    ))}
                  </ul>
                </div>
              )}
              <p className="mb-2 text-[11px] uppercase tracking-wide text-muted-foreground">
                Retrieved from the knowledge base — nothing here is generated
              </p>
              <pre className="whitespace-pre-wrap break-words font-mono text-xs leading-relaxed">
                {mutation.data.answer}
              </pre>
              {mutation.data.sources && (
                <SourceReferences sources={mutation.data.sources} />
              )}
            </div>
          )}
        </div>
      )}
    </div>
  )
}
