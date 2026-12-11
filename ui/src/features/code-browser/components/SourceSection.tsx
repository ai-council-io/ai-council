import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card'
import { SyntaxHighlight } from '@/components/common/SyntaxHighlight'
import { resolveLanguage } from '@/components/common/syntax-language'
import type { EntityContextResponse, EntityInfo } from '@/types/api'
import { AlertTriangle, Code2 } from 'lucide-react'

interface SourceSectionProps {
  context: EntityContextResponse
  entity: EntityInfo
}

/**
 * The entity's source — or, when it could not be read, the reason the server gave for it. Only an
 * entity with no file of its own (a directory, a package) gets no card: a missing card must never be
 * how a failure looks.
 */
export function SourceSection({ context, entity }: SourceSectionProps) {
  const snippet = context.source_snippet
  if (snippet == null && !context.source_unavailable_reason) return null

  return (
    <Card>
      <CardHeader className="pb-2">
        <CardTitle className="flex items-center gap-2 text-sm">
          <Code2 className="h-4 w-4" />
          Source
          {!!snippet && !!context.source_total_lines && (
            <span className="ml-auto text-xs font-normal text-muted-foreground tabular-nums">
              {linesLabel(snippet, context)}
            </span>
          )}
        </CardTitle>
      </CardHeader>
      <CardContent>
        <SourceBody context={context} entity={entity} />
      </CardContent>
    </Card>
  )
}

function linesLabel(snippet: string, context: EntityContextResponse): string {
  const total = context.source_total_lines ?? 0
  if (context.source_truncated) return `first ${snippet.split('\n').length} of ${total} lines`
  return `${total} ${total === 1 ? 'line' : 'lines'}`
}

function SourceBody({ context, entity }: SourceSectionProps) {
  const snippet = context.source_snippet
  if (snippet) {
    // A whole file arrives here, so the code scrolls inside its own box — otherwise a 900-line
    // file buries children, dependencies and smells below the fold.
    return (
      <div className="max-h-[65vh] overflow-y-auto rounded">
        <SyntaxHighlight
          code={snippet}
          language={resolveLanguage(entity.file_path, entity.fqn)}
          startLine={entity.start_line}
        />
      </div>
    )
  }
  if (snippet === '') return <p className="text-sm text-muted-foreground">The file is empty.</p>
  return (
    <div role="status" data-testid="source-unavailable" className="flex items-start gap-2 text-sm">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-amber-500" aria-hidden />
      <div className="min-w-0">
        <p className="font-medium">Source unavailable</p>
        <p className="break-words text-muted-foreground">{context.source_unavailable_reason}</p>
      </div>
    </div>
  )
}
