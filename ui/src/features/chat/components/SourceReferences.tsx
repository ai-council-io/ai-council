import { useState } from 'react'
import { Badge } from '@/components/ui/badge'
import { ChevronDown, ChevronRight } from 'lucide-react'
import type { SourceReference } from '@/types/api'

interface SourceReferencesProps {
  sources: SourceReference[]
}

export function SourceReferences({ sources }: SourceReferencesProps) {
  const [open, setOpen] = useState(false)

  if (sources.length === 0) return null

  return (
    <div className="mt-3 border-t pt-3">
      <button
        onClick={() => setOpen(!open)}
        className="flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"
      >
        {open ? <ChevronDown className="h-3 w-3" /> : <ChevronRight className="h-3 w-3" />}
        {sources.length} source{sources.length !== 1 ? 's' : ''}
      </button>
      {open && (
        <div className="mt-2 space-y-2">
          {sources.map((src, i) => (
            <div key={i} className="rounded-md border bg-muted/30 p-2.5 text-xs">
              <div className="flex items-center gap-2">
                {src.source_type && (
                  <Badge variant="outline" className="text-[10px] px-1.5 py-0">
                    {src.source_type}
                  </Badge>
                )}
                {src.fqn && (
                  <code className="font-mono text-[11px] text-muted-foreground">{src.fqn}</code>
                )}
                {/* The POSITION, not a percentage.
                    `score` is the reciprocal-rank-fusion weight — 1/(60 + rank), summed over
                    the retrievers that agreed — so its whole range on this page is roughly
                    0.005 to 0.033. Rendered as `score * 100` that was a bar between 1% and 3%
                    on EVERY row, in every answer, whether the top hit was a perfect match or
                    the least-bad of thirty poor ones. A reader sees "1%" and concludes nothing
                    here is relevant, which the number does not say and cannot say.
                    The rank is what the fusion actually produced, so that is what is shown. */}
                <span className="ml-auto text-[10px] tabular-nums text-muted-foreground">
                  #{i + 1}
                </span>
              </div>
              {src.text && (
                <p className="mt-1.5 line-clamp-3 text-muted-foreground">{src.text}</p>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  )
}
