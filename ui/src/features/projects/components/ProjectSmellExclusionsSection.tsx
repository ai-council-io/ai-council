import { useState } from 'react'
import { Filter, TriangleAlert } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import type { Project } from '@/types/api'

import {
  describeExclusionPattern,
  parseExclusionPatterns,
} from '../lib/parse-exclusion-patterns'
import { useUpdateProjectSettings } from '../api/use-update-project-settings'

interface MaybeAxiosError {
  response?: { data?: { detail?: string } | string; status?: number }
  message?: string
}

function extractErrorDetail(err: unknown): string {
  const e = err as MaybeAxiosError
  const direct = e?.response?.data
  if (direct && typeof direct === 'object' && 'detail' in direct) {
    return String(direct.detail)
  }
  if (e?.response?.status === 401) return 'Authentication required.'
  if (e?.response?.status === 404) return 'Project not found or access denied.'
  return e?.message ?? 'Could not save settings.'
}

interface ProjectSmellExclusionsSectionProps {
  project: Project
  /** Owner-or-admin. False → the field stays visible but read-only. */
  canManage: boolean
}

/**
 * Paths whose findings are analysed but never stored (ADR-035).
 *
 * Sets `settings.smell_exclusions.paths`. The analysis is unchanged: files
 * under these paths are still parsed and still carry dependencies, metrics and
 * graph nodes — only their smells and their external analyzers' findings are
 * dropped before storage.
 *
 * The parsed readout below the field is the point of the card: the same rules
 * run server-side, so an operator sees a mistyped anchor or a dropped negation
 * here rather than an analysis run later.
 */
export function ProjectSmellExclusionsSection({
  project,
  canManage,
}: ProjectSmellExclusionsSectionProps) {
  const saved = project.settings?.smell_exclusions?.paths ?? ''
  const [paths, setPaths] = useState(saved)
  const update = useUpdateProjectSettings(project.id)

  const { patterns, dropped } = parseExclusionPatterns(paths)
  // Compare TRIMMED values — that's what `handleSave` persists, so a
  // whitespace-only edit is a no-op and the form doesn't look still-dirty
  // after a save trimmed the stored value.
  const dirty = paths.trim() !== saved

  const handleSave = () => {
    update.mutate(
      { smell_exclusions: { paths: paths.trim() } },
      {
        onSuccess: () => toast.success('Smell exclusions saved'),
        onError: (err) => toast.error(extractErrorDetail(err)),
      },
    )
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Filter className="h-4 w-4" />
          Smell exclusions
        </CardTitle>
        <CardDescription>
          Directories whose findings are not worth recording — reference
          fixtures, vendored trees, generated code. Everything under them is
          still analysed: the files, their dependencies and their metrics stay
          in the knowledge base. Only the smells and the external analyzers&apos;
          findings are dropped before they are stored.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-1.5">
          <Label htmlFor="project-smell-exclusions">Excluded paths</Label>
          <Textarea
            id="project-smell-exclusions"
            value={paths}
            onChange={(e) => setPaths(e.target.value)}
            placeholder={'tests/reference\nvendor\n*.generated.py'}
            rows={5}
            spellCheck={false}
            disabled={update.isPending || !canManage}
            readOnly={!canManage}
            className="font-mono text-sm"
          />
          <p className="text-xs text-muted-foreground">
            One pattern per line (commas work too), in .gitignore syntax. A
            pattern without a slash matches at any depth; a leading slash
            anchors it to the repository root.
          </p>
        </div>

        {/* What the server will actually store. Shown only once something is
            typed — an empty readout would just be noise. */}
        {paths.trim().length > 0 && (
          <div className="space-y-2 rounded-lg border bg-muted/30 px-4 py-3">
            <p className="text-xs font-medium text-muted-foreground">
              {patterns.length === 0
                ? 'No usable patterns'
                : `${patterns.length} pattern${patterns.length > 1 ? 's' : ''} in effect`}
            </p>
            {patterns.length > 0 && (
              <ul className="flex flex-wrap gap-1.5" data-testid="parsed-patterns">
                {patterns.map((pattern) => (
                  <li
                    key={pattern}
                    title={`Matched ${describeExclusionPattern(pattern)}`}
                    className="max-w-full break-all rounded border bg-background px-2 py-0.5 font-mono text-xs"
                  >
                    {pattern}
                  </li>
                ))}
              </ul>
            )}
            {dropped.length > 0 && (
              <p
                className="flex items-start gap-1.5 text-xs text-amber-600 dark:text-amber-500"
                data-testid="dropped-patterns"
              >
                <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                <span>
                  Re-include patterns are not supported and will be ignored:{' '}
                  <span className="font-mono">{dropped.join(', ')}</span>
                </span>
              </p>
            )}
          </div>
        )}

        <p className="text-xs text-muted-foreground">
          Takes effect on the next analysis run. Findings stored before then
          stay until the analysis that replaces them.
        </p>

        {canManage && (
          <Button
            onClick={handleSave}
            disabled={!dirty || update.isPending}
            variant="outline"
            data-testid="project-smell-exclusions-save"
          >
            {update.isPending ? 'Saving…' : 'Save exclusions'}
          </Button>
        )}
      </CardContent>
    </Card>
  )
}
