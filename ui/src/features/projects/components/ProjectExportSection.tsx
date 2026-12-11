import { useState } from 'react'
import { Upload } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { Label } from '@/components/ui/label'
import { Switch } from '@/components/ui/switch'

import { useExportKnowledge } from '../api/use-export-knowledge'

interface MaybeAxiosError {
  response?: { data?: { detail?: string } | string; status?: number }
  message?: string
}

function extractErrorDetail(err: unknown): string {
  const e = err as MaybeAxiosError
  // axios responseType=blob returns the raw Blob as response.data even
  // on error responses — `detail` is not accessible without re-reading.
  // Fall back to message + status code for a useful surface.
  const direct = e?.response?.data
  if (direct && typeof direct === 'object' && 'detail' in direct) {
    return String(direct.detail)
  }
  if (e?.response?.status === 404) {
    return 'Project not found or access denied.'
  }
  if (e?.response?.status === 503) {
    return 'Export pipeline unavailable. Please retry in a moment.'
  }
  return e?.message ?? 'Export failed.'
}

interface ProjectExportSectionProps {
  projectId: string
  /** Owner-or-admin. The gateway answers a non-owner with 404, so the button
   *  would only ever produce a confusing "not found" — hide it instead. */
  canManage: boolean
  /**
   * Whether the caller holds `knowledge:export_drafts` (AF-123). Only then is
   * the all-drafts switch shown — an operator who cannot use it is better off
   * not knowing it is there than clicking it into a 403.
   */
  canExportAllDrafts?: boolean
}

/**
 * Export-knowledge action card on the project detail page (T12.3, P12.3).
 *
 * One-click download of the project's canonical-JSON convention +
 * knowledge bundle.  Server-side ownership gate (owner-or-admin) is
 * enforced by api-gateway (T12.1) — UI lets the request fly and
 * surfaces the verbatim error detail when the gate refuses.
 *
 * Success toast surfaces the entry counts so the operator gets a
 * sanity check on the bundle scale without inspecting it.
 */
export function ProjectExportSection({
  projectId,
  canManage,
  canExportAllDrafts = false,
}: ProjectExportSectionProps) {
  const exportMutation = useExportKnowledge()
  const [includeAllDrafts, setIncludeAllDrafts] = useState(false)

  const handleExport = () => {
    exportMutation.mutate({ projectId, includeAllDrafts }, {
      onSuccess: (result) => {
        // What was withheld goes in the SAME toast as what was exported.
        // A portable bundle leaves out deleted entries and knowledge that
        // lives only on unlanded branch work; told only the kept counts, an
        // operator reads the file as a complete copy of the project.
        const withheld = result.withheld
          .map(({ reason, count }) => `${count} ${reason.replace(/_/g, ' ')}`)
          .join(', ')
        // The bundle either carries everyone's private drafts or it does not,
        // and the toast says which. Someone about to send this file somewhere
        // should not have to open it to find out whose notes are inside.
        const parts = [`Saved as ${result.filename}`]
        if (withheld) parts.push(`withheld: ${withheld}`)
        if (result.allDrafts) parts.push("includes all users' private drafts")
        toast.success(
          `Exported ${result.conventionCount} conventions + ${result.knowledgeCount} knowledge entries`,
          { description: parts.join(' · ') },
        )
      },
      onError: (err) => {
        toast.error(extractErrorDetail(err))
      },
    })
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <Upload className="h-4 w-4" />
          Export Knowledge
        </CardTitle>
        <CardDescription>
          Download all conventions and knowledge entries as a canonical JSON
          bundle. Use it to back up the project's accumulated knowledge or to
          share it across AI Council instances.
        </CardDescription>
      </CardHeader>
      {canManage && (
        <CardContent className="space-y-4">
          {canExportAllDrafts && (
            <div className="flex items-start gap-3">
              <Switch
                id="export-all-drafts"
                checked={includeAllDrafts}
                onCheckedChange={setIncludeAllDrafts}
                disabled={exportMutation.isPending}
              />
              <div className="space-y-1">
                <Label htmlFor="export-all-drafts" className="cursor-pointer">
                  Include everyone's drafts
                </Label>
                <p className="text-muted-foreground text-xs">
                  Drafts are private to their author. Turn this on only when
                  moving the whole project to another AI Council instance —
                  otherwise the bundle carries other people's unpublished notes.
                  The action is recorded in the audit log.
                </p>
              </div>
            </div>
          )}
          <Button
            onClick={handleExport}
            disabled={exportMutation.isPending}
            variant="outline"
          >
            {exportMutation.isPending ? 'Exporting…' : 'Download bundle'}
          </Button>
        </CardContent>
      )}
    </Card>
  )
}
