import { CircleSlash, Download } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { extractApiError } from '@/lib/api-errors'
import { formatAbsoluteDate } from '@/lib/format-date'
import {
  useDownloadProjectArchive,
  useProjectArchives,
  type ProjectArchive,
} from '../api/use-project-archives'

/**
 * What deleted projects left to keep (ADR-180): their knowledge and conventions, archived before
 * anything was deleted, as the export bundle — so the file imports into any project.
 *
 * Archives began with ADR-180. A project deleted before that was not archived, and an empty
 * list says so where it is read.
 */

const FIGURE = new Intl.NumberFormat('en-US')

function size(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return '—'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

function ArchiveRow({
  archive,
  downloading,
  onDownload,
}: {
  archive: ProjectArchive
  downloading: boolean
  onDownload: (archive: ProjectArchive) => void
}) {
  return (
    <div
      className="flex flex-wrap items-baseline gap-x-4 gap-y-1 border-t border-border/40 py-3 first:border-t-0"
      data-testid="archive-row"
    >
      <div className="min-w-0 flex-1 space-y-1">
        <div className="flex flex-wrap items-baseline gap-x-3">
          <span className="font-semibold tracking-tight">
            {archive.project_name || archive.project_id}
          </span>
          <span className="font-mono text-xs uppercase tracking-[0.15em] text-muted-foreground/70">
            {archive.reason === 'orphan' ? 'from data left behind' : 'deleted'}{' '}
            {formatAbsoluteDate(archive.archived_at)}
          </span>
        </div>
        <div className="flex flex-wrap gap-x-4 font-mono text-[11px] text-muted-foreground/80">
          <span>
            <span className="tabular-nums text-foreground">
              {FIGURE.format(archive.knowledge_entries)}
            </span>{' '}
            {archive.knowledge_entries === 1 ? 'knowledge entry' : 'knowledge entries'}
          </span>
          <span>
            <span className="tabular-nums text-foreground">
              {FIGURE.format(archive.conventions)}
            </span>{' '}
            {archive.conventions === 1 ? 'convention' : 'conventions'}
          </span>
          <span>{size(archive.bundle_bytes)}</span>
          <span className="break-all">{archive.project_id}</span>
        </div>
      </div>
      <Button
        variant="outline"
        size="sm"
        className="h-7 shrink-0"
        disabled={downloading}
        onClick={() => onDownload(archive)}
      >
        <Download className="mr-1.5 h-3.5 w-3.5" />
        {downloading ? 'Downloading…' : 'Download'}
      </Button>
    </div>
  )
}

export function ProjectArchivesSection() {
  const { data, isLoading, isError } = useProjectArchives()
  const download = useDownloadProjectArchive()

  if (isLoading) {
    return <p className="text-sm text-muted-foreground">Reading the archives…</p>
  }

  if (isError || !data) {
    return (
      <div className="border-l-2 border-amber-500/70 pl-5 py-4 space-y-2">
        <div className="flex items-center gap-2 font-semibold tracking-tight">
          <CircleSlash className="h-4 w-4 text-amber-500" />
          The archives could not be read
        </div>
        <p className="text-sm leading-relaxed text-muted-foreground">
          The gateway did not answer for this section, so it says nothing about what deleted
          projects left — not that they left nothing.
        </p>
      </div>
    )
  }

  if (data.archives.length === 0) {
    return (
      <div
        className="border-l border-border/50 pl-5 text-sm leading-relaxed text-muted-foreground"
        data-testid="archives-empty"
      >
        No deleted project has an archive. Deletions archive a project&apos;s knowledge and
        conventions first; projects deleted before that existed were not archived.
      </div>
    )
  }

  return (
    <div>
      {data.archives.map((archive) => (
        <ArchiveRow
          key={archive.id}
          archive={archive}
          downloading={download.isPending && download.variables === archive.id}
          onDownload={(target) =>
            download.mutate(target.id, {
              onSuccess: (filename) => toast.success(`Downloaded ${filename}`),
              onError: (err) => toast.error(extractApiError(err, 'The archive was not downloaded')),
            })
          }
        />
      ))}
    </div>
  )
}
