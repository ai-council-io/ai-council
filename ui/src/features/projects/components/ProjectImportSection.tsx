import { Download } from 'lucide-react'
import { useRef, useState } from 'react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import {
  RUN_RUNNING,
  forgetImportRun,
  rememberImportRun,
  rememberedImportRun,
  useKnowledgeImportRun,
} from '@/features/transfer/api/use-knowledge-import-run'
import { KnowledgeImportRunPanel } from '@/features/transfer/components/KnowledgeImportRunPanel'

import { useImportKnowledge } from '../api/use-import-knowledge'

interface MaybeAxiosError {
  response?: { data?: { detail?: string } | string; status?: number }
  message?: string
}

function extractErrorDetail(err: unknown): string {
  const e = err as MaybeAxiosError
  // A failed POST returns JSON `{ detail: "<parser reason>" }`; surface
  // it verbatim so the operator sees exactly what's wrong with the file.
  const data = e?.response?.data
  if (data && typeof data === 'object' && 'detail' in data && data.detail) {
    return String(data.detail)
  }
  if (typeof data === 'string' && data) return data
  switch (e?.response?.status) {
    case 400:
      return 'That file is not a valid AI Council knowledge bundle.'
    case 404:
      return 'Project not found or access denied.'
    case 413:
      return 'That bundle is too large to import.'
    case 503:
      return 'Import pipeline unavailable. Please retry in a moment.'
    default:
      return e?.message ?? 'Import failed.'
  }
}

interface ProjectImportSectionProps {
  projectId: string
  /** Owner-or-admin. The gateway answers a non-owner with 404, so the button
   *  would only ever produce a confusing "not found" — hide it instead. */
  canManage: boolean
}

/**
 * Import-knowledge action card on the project detail page — the counterpart to
 * ProjectExportSection. Lets an operator upload a canonical-JSON bundle exported from another
 * AI Council instance (e.g. local → prod) and merge its conventions + knowledge into this project.
 *
 * The upload STARTS the import and the card follows it (ADR-215): a live count of entries while it
 * runs, then what it wrote, bound and renamed. The last run started here — an upload, or a copy
 * from another project into this one — is remembered in this browser, so a person who leaves
 * during a long import finds it again. Ownership is gated server-side; a refused upload shows the
 * server's own reason.
 */
export function ProjectImportSection({
  projectId,
  canManage,
}: ProjectImportSectionProps) {
  const importMutation = useImportKnowledge(projectId)
  const [runId, setRunId] = useState(() => rememberedImportRun(projectId))
  const { data: run } = useKnowledgeImportRun(projectId, runId)
  const running = run?.state === RUN_RUNNING

  const handleFile = (file: File) => {
    importMutation.mutate(file, {
      onSuccess: (started) => {
        rememberImportRun(projectId, started.run_id)
        setRunId(started.run_id)
      },
      onError: (err) => {
        toast.error(extractErrorDetail(err))
      },
    })
  }

  const handleDismiss = () => {
    forgetImportRun(projectId)
    setRunId('')
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Download className="h-4 w-4" />
          Import Knowledge
        </CardTitle>
        <CardDescription>
          Upload a bundle exported from another AI Council instance to merge
          its conventions and knowledge into this project. Importing the same
          file twice is safe — entries are matched by origin and updated in
          place, never duplicated.
        </CardDescription>
      </CardHeader>
      {(canManage || run) && (
        <CardContent className="space-y-3">
          {canManage && (
            <UploadBundle uploading={importMutation.isPending} busy={running} onFile={handleFile} />
          )}
          <KnowledgeImportRunPanel run={run} onDismiss={handleDismiss} />
        </CardContent>
      )}
    </Card>
  )
}

interface UploadBundleProps {
  uploading: boolean
  busy: boolean
  onFile: (file: File) => void
}

/** The file picker and its button; a second upload while one runs would only re-attach to it. */
function UploadBundle({ uploading, busy, onFile }: UploadBundleProps) {
  const fileInputRef = useRef<HTMLInputElement>(null)
  const handleFileChange = (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    // Reset the input so picking the SAME file again re-triggers change.
    event.target.value = ''
    if (file) onFile(file)
  }
  return (
    <>
      <input
        ref={fileInputRef}
        type="file"
        accept=".json,application/json"
        className="hidden"
        onChange={handleFileChange}
        data-testid="import-bundle-input"
      />
      <Button onClick={() => fileInputRef.current?.click()} disabled={uploading || busy} variant="outline">
        {uploading ? 'Uploading…' : 'Upload bundle'}
      </Button>
    </>
  )
}
