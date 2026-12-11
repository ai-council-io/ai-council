import { useState } from 'react'
import { ShieldCheck } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import type { Project } from '@/types/api'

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

interface ProjectQualitySettingsSectionProps {
  project: Project
  /** Owner-or-admin. False → the commands stay visible but read-only. */
  canManage: boolean
}

/**
 * Project-level pre-commit quality command defaults (ADR-035, T8.2.d.2.b).
 *
 * Sets `settings.precommit.{lint_command, test_command}` — the defaults a
 * task inherits for its pre-commit check (T8.2.d.2.d/e). A task can override
 * them and toggle whether tests run; the linter is always available.
 *
 * The whole `precommit` section is sent on save (the server merges at the
 * top level, so re-sending the section as a unit replaces it wholesale —
 * the intended behaviour for a two-field form).
 */
export function ProjectQualitySettingsSection({
  project,
  canManage,
}: ProjectQualitySettingsSectionProps) {
  const saved = project.settings?.precommit ?? {}
  const [lint, setLint] = useState(saved.lint_command ?? '')
  const [test, setTest] = useState(saved.test_command ?? '')
  const update = useUpdateProjectSettings(project.id)

  // Compare TRIMMED values — that's what `handleSave` persists, so a
  // whitespace-only edit is a no-op (Save stays disabled) and the form
  // doesn't look "still dirty" after a save trims the stored value.
  const dirty =
    lint.trim() !== (saved.lint_command ?? '')
    || test.trim() !== (saved.test_command ?? '')

  const handleSave = () => {
    update.mutate(
      { precommit: { lint_command: lint.trim(), test_command: test.trim() } },
      {
        onSuccess: () => toast.success('Quality commands saved'),
        onError: (err) => toast.error(extractErrorDetail(err)),
      },
    )
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <ShieldCheck className="h-4 w-4" />
          Quality commands
        </CardTitle>
        <CardDescription>
          Default pre-commit checks for tasks in this project. The linter runs
          before every commit; tests run only when a task opts in (they can be
          slow). A task can override these commands at creation time.
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-4">
        <div className="space-y-1.5">
          <Label htmlFor="project-lint-command">Lint command</Label>
          <Input
            id="project-lint-command"
            value={lint}
            onChange={(e) => setLint(e.target.value)}
            placeholder="e.g. make lint"
            disabled={update.isPending || !canManage}
            readOnly={!canManage}
            className="font-mono text-sm"
          />
        </div>
        <div className="space-y-1.5">
          <Label htmlFor="project-test-command">Test command</Label>
          <Input
            id="project-test-command"
            value={test}
            onChange={(e) => setTest(e.target.value)}
            placeholder="e.g. pytest -q"
            disabled={update.isPending || !canManage}
            readOnly={!canManage}
            className="font-mono text-sm"
          />
        </div>
        {canManage && (
          <Button
            onClick={handleSave}
            disabled={!dirty || update.isPending}
            variant="outline"
            data-testid="project-quality-save"
          >
            {update.isPending ? 'Saving…' : 'Save commands'}
          </Button>
        )}
      </CardContent>
    </Card>
  )
}
