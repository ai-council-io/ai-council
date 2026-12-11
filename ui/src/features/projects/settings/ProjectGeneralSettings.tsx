import { useState } from 'react'
import { Check, Copy, Info } from 'lucide-react'
import { toast } from 'sonner'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { describeRepositories } from '@/lib/project-summary'
import { formatRelativeTime } from '@/lib/format-date'
import { useProjectSettingsContext } from './use-settings-context'

/**
 * Read-only identity of the project: what it is, where its code came from, and
 * the id every MCP tool and API call needs.
 *
 * Read-only on purpose — the gateway exposes `PATCH /projects/{id}/settings`
 * only (ADR-035); there is no rename endpoint, so this screen does not offer
 * an edit affordance it cannot honour.
 */
export default function ProjectGeneralSettings() {
  const { project } = useProjectSettingsContext()
  const [copied, setCopied] = useState(false)

  const copyId = async () => {
    try {
      await navigator.clipboard.writeText(project.id)
      setCopied(true)
      setTimeout(() => setCopied(false), 2000)
    } catch {
      toast.error('Clipboard not available — copy manually.')
    }
  }

  const repoSummary = describeRepositories(project.repositories)

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Info className="h-4 w-4" />
          General
        </CardTitle>
        <CardDescription>
          Identity and origin of this project. These values come from how the
          project was created and from its latest analysis.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-0">
        <Fact label="Name">
          <span className="font-medium">{project.name}</span>
        </Fact>

        <Fact label="Project ID">
          <div className="flex items-center gap-2">
            <code className="font-mono text-xs break-all">{project.id}</code>
            <Button
              variant="ghost"
              size="icon"
              className="h-6 w-6 shrink-0"
              aria-label="Copy project ID"
              onClick={() => void copyId()}
            >
              {copied ? (
                <Check className="h-3.5 w-3.5 text-emerald-500" />
              ) : (
                <Copy className="h-3.5 w-3.5" />
              )}
            </Button>
          </div>
          <p className="mt-1 text-xs text-muted-foreground">
            MCP tools and the REST API accept this id wherever a project is asked for.
          </p>
        </Fact>

        <Fact label="Languages">
          {project.languages && project.languages.length > 0 ? (
            <div className="flex flex-wrap gap-1.5">
              {project.languages.map((lang) => (
                <Badge key={lang} variant="secondary">
                  {lang}
                </Badge>
              ))}
            </div>
          ) : (
            <Empty>Not detected yet — run an analysis.</Empty>
          )}
        </Fact>

        <Fact label="Code">
          {repoSummary ? <span>{repoSummary}</span> : <Empty>Unknown</Empty>}
        </Fact>

        <Fact label="Origin">
          {project.canonical_url && !project.canonical_url.startsWith('local://') ? (
            <a
              href={project.canonical_url}
              target="_blank"
              rel="noreferrer"
              className="font-mono text-xs text-primary break-all hover:underline"
            >
              {project.canonical_url}
            </a>
          ) : (
            <span className="font-mono text-xs break-all">
              {project.repository_url ?? 'Local'}
            </span>
          )}
        </Fact>

        <Fact label="Default branch">
          {project.default_branch ? (
            <code className="font-mono text-xs">{project.default_branch}</code>
          ) : (
            <Empty>Not set</Empty>
          )}
        </Fact>

        {project.current_branch && (
          <Fact label="Checked out">
            <code className="font-mono text-xs">{project.current_branch}</code>
          </Fact>
        )}

        <Fact label="Metrics as of">
          {project.last_batch_at ? (
            <span>{formatRelativeTime(project.last_batch_at)}</span>
          ) : (
            <Empty>Never analyzed</Empty>
          )}
        </Fact>
      </CardContent>
    </Card>
  )
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="grid gap-1 border-b py-3 last:border-b-0 sm:grid-cols-[10rem_1fr] sm:gap-4">
      <span className="text-sm text-muted-foreground">{label}</span>
      <div className="min-w-0 text-sm">{children}</div>
    </div>
  )
}

function Empty({ children }: { children: React.ReactNode }) {
  return <span className="text-sm text-muted-foreground">{children}</span>
}
