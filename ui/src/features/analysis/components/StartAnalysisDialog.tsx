import { useState } from 'react'
import { useNavigate } from 'react-router'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Button } from '@/components/ui/button'
import { Badge } from '@/components/ui/badge'
import { Switch } from '@/components/ui/switch'
import { Input } from '@/components/ui/input'
import { useStartAnalysis } from '../api/use-start-analysis'
import { useAnalysisSources } from '../api/use-analysis-sources'
import { useProject } from '@/features/projects/api/use-project'
import { useUpdateProjectSettings } from '@/features/projects/api/use-update-project-settings'
import type { ProjectAnalysisSourceSetting } from '@/types/api'
import { toast } from 'sonner'
import { Loader2, Play } from 'lucide-react'

interface StartAnalysisDialogProps {
  projectId: string | null
  open: boolean
  onOpenChange: (open: boolean) => void
}

/** Static analysis layers (L1-L10) — matches backend runner.py PIPELINE_STEPS. */
const allLayers = ['L1', 'L2', 'L3', 'Data', 'L5', 'L6', 'L4', 'L7', 'L8', 'L9', 'L10']

const layerDescriptions: Record<string, string> = {
  L1: 'Structure',
  L2: 'Dependencies',
  L3: 'Metrics',
  Data: 'Data Layer',
  L5: 'Patterns',
  L6: 'Conventions',
  L4: 'Architecture',
  L7: 'DDD',
  L8: 'Smells',
  L9: 'Quality',
  L10: 'Diagrams',
}

const presets: { label: string; layers: string[] }[] = [
  { label: 'Quick (L1-L3)', layers: ['L1', 'L2', 'L3'] },
  { label: 'Standard', layers: ['L1', 'L2', 'L3', 'Data', 'L5', 'L6', 'L4', 'L7', 'L8'] },
  { label: 'Full', layers: allLayers },
]

/** Set equality — a preset is "active" when the same layers are picked, in any order. */
function sameLayers(a: string[], b: string[]): boolean {
  if (a.length !== b.length) return false
  const picked = new Set(a)
  return b.every((layer) => picked.has(layer))
}

export function StartAnalysisDialog({ projectId, open, onOpenChange }: StartAnalysisDialogProps) {
  const navigate = useNavigate()
  const startAnalysis = useStartAnalysis()
  const [selectedLayers, setSelectedLayers] = useState<string[]>(allLayers)

  // Rebuilt from `allLayers` rather than appended-and-sorted: layer ids are NOT
  // alphabetical (`Data` sits third, `L4` after `L6`), and this list goes on the
  // wire below. A bare `.sort()` shipped `Data, L1, L10, L2, ...`.
  const toggleLayer = (layer: string) => {
    setSelectedLayers((prev) =>
      prev.includes(layer)
        ? prev.filter((l) => l !== layer)
        : allLayers.filter((l) => l === layer || prev.includes(l)),
    )
  }

  // Source-first (ADR-040): fetch the project's registered analysis engines.
  // Only fetched while the dialog is open. The native engine always runs; the
  // selector below is shown only when an external source exists (optionality).
  const activeProjectId = open ? (projectId ?? undefined) : undefined
  const { data: sourcesData } = useAnalysisSources(activeProjectId)
  const { data: project } = useProject(activeProjectId)
  const updateSettings = useUpdateProjectSettings(projectId ?? '')

  const allSources = sourcesData?.sources ?? []
  const nativeSource = allSources.find((s) => s.kind === 'native')
  const externalSources = allSources.filter((s) => s.kind === 'external')

  // Local overrides; the effective value falls back to the persisted per-project
  // opt-in (derive-during-render — no init effect).
  const [sourceOverrides, setSourceOverrides] = useState<Record<string, boolean>>({})
  const [buildCommandOverrides, setBuildCommandOverrides] = useState<Record<string, string>>({})
  const [scanExclusionOverrides, setScanExclusionOverrides] = useState<Record<string, string>>({})
  const persistedSources = project?.settings?.analysis_sources ?? {}
  const isSourceEnabled = (sourceId: string) =>
    sourceOverrides[sourceId] ?? Boolean(persistedSources[sourceId]?.enabled)
  const toggleSource = (sourceId: string) =>
    setSourceOverrides((prev) => ({ ...prev, [sourceId]: !isSourceEnabled(sourceId) }))
  // Per-source build command for the build scan flavors (dotnet/C#, jvm/Java-Kotlin).
  // Falls back to the persisted value; ?? (not ||) so an intentional clear to '' is preserved.
  const buildCommandFor = (sourceId: string) =>
    buildCommandOverrides[sourceId] ?? persistedSources[sourceId]?.build_command ?? ''
  const setBuildCommand = (sourceId: string, value: string) =>
    setBuildCommandOverrides((prev) => ({ ...prev, [sourceId]: value }))
  // Per-source scan exclusions (globs the scan ignores). Same ?? fallback so an
  // intentional clear to '' survives.
  const scanExclusionsFor = (sourceId: string) =>
    scanExclusionOverrides[sourceId] ?? persistedSources[sourceId]?.scan_exclusions ?? ''
  const setScanExclusions = (sourceId: string, value: string) =>
    setScanExclusionOverrides((prev) => ({ ...prev, [sourceId]: value }))

  const handleOpenChange = (next: boolean) => {
    if (!next) {
      setSourceOverrides({})
      setBuildCommandOverrides({})
      setScanExclusionOverrides({})
    }
    onOpenChange(next)
  }

  const handleStart = async () => {
    if (!projectId) return

    try {
      // Persist the external-source opt-in BEFORE starting, so the workflow's
      // Step 2.8 reads the fresh selection. Skipped entirely when there are no
      // external sources — behaviour identical to before (optionality).
      if (externalSources.length > 0) {
        const nextSources: Record<string, ProjectAnalysisSourceSetting> = { ...persistedSources }
        for (const source of externalSources) {
          nextSources[source.source_id] = {
            ...persistedSources[source.source_id],
            enabled: isSourceEnabled(source.source_id),
            // Persist even when empty so clearing the field takes effect; the
            // backend reads '' as "auto-detect the solution/project".
            build_command: buildCommandFor(source.source_id).trim(),
            scan_exclusions: scanExclusionsFor(source.source_id).trim(),
          }
        }
        await updateSettings.mutateAsync({ analysis_sources: nextSources })
      }

      const result = await startAnalysis.mutateAsync({
        project_id: projectId,
        layers: selectedLayers.length === allLayers.length ? null : selectedLayers.length > 0 ? selectedLayers : null,
      })
      toast.success('Analysis started')
      handleOpenChange(false)
      navigate(`/projects/${projectId}/analysis/${result.job_id}`)
    } catch (err) {
      toast.error('Failed to start analysis')
      console.error(err)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="sm:max-w-md" restoreOpenerFocus>
        <DialogHeader>
          <DialogTitle>Start Analysis</DialogTitle>
          <DialogDescription>Select analysis layers to run.</DialogDescription>
        </DialogHeader>

        <div className="space-y-4">
          {/* Presets */}
          <div className="flex flex-wrap gap-2">
            {presets.map((preset) => (
              <Button
                key={preset.label}
                variant={
                  sameLayers(selectedLayers, preset.layers) ? 'default' : 'outline'
                }
                size="sm"
                onClick={() => setSelectedLayers(preset.layers)}
              >
                {preset.label}
              </Button>
            ))}
          </div>

          {/* Layers (L1-L10) */}
          <div className="flex flex-wrap gap-2">
            {allLayers.map((layer) => (
              <Badge
                key={layer}
                variant={selectedLayers.includes(layer) ? 'default' : 'outline'}
                className="cursor-pointer select-none"
                title={layerDescriptions[layer]}
                onClick={() => toggleLayer(layer)}
              >
                {layer}
              </Badge>
            ))}
          </div>

          {/* Analysis engines (source-first, ADR-040) — shown only when an
              external source is configured. Native AI Council always runs. */}
          {externalSources.length > 0 && (
            <div className="space-y-3 rounded-lg border border-border/60 p-3">
              <div className="flex items-center justify-between">
                <span className="text-sm font-medium">Analysis engines</span>
                <span className="text-xs text-muted-foreground">choose which run</span>
              </div>

              <div className="flex items-center justify-between gap-3">
                <div className="flex flex-col">
                  <span className="text-sm">{nativeSource?.name ?? 'AI Council'}</span>
                  <span className="text-xs text-muted-foreground">Built-in · always on</span>
                </div>
                <Switch checked disabled aria-label={`${nativeSource?.name ?? 'AI Council'} (always on)`} />
              </div>

              {externalSources.map((source) => (
                <div key={source.source_id} className="space-y-2">
                  <div className="flex items-center justify-between gap-3">
                    <div className="flex flex-col">
                      <span className="text-sm">{source.name}</span>
                      <span className="text-xs text-muted-foreground">
                        {source.edition ? `${source.edition} · ` : ''}
                        {source.finding_count} findings
                      </span>
                    </div>
                    <Switch
                      checked={isSourceEnabled(source.source_id)}
                      onCheckedChange={() => toggleSource(source.source_id)}
                      aria-label={source.name}
                    />
                  </div>

                  {/* Build command — only meaningful for compiled languages
                      (C#/Java) the scanner must build. Empty ⇒ auto-detect the
                      solution/project. Shown only for an enabled source. */}
                  {isSourceEnabled(source.source_id) && (
                    <div className="space-y-2">
                      <div className="space-y-1">
                        <label
                          htmlFor={`build-command-${source.source_id}`}
                          className="text-xs text-muted-foreground"
                        >
                          Build command — optional, for compiled languages (C#/Java).
                          Leave empty to auto-detect.
                        </label>
                        <Input
                          id={`build-command-${source.source_id}`}
                          value={buildCommandFor(source.source_id)}
                          onChange={(e) => setBuildCommand(source.source_id, e.target.value)}
                          placeholder="e.g. dotnet build App.csproj / mvn -B package / ./gradlew build"
                          spellCheck={false}
                          autoComplete="off"
                          className="h-8 font-mono text-xs"
                        />
                      </div>

                      {/* Paths the scan must ignore — test fixtures, vendored code,
                          generated sources. They are hidden from the analyzer AND
                          from the build (C# / JVM), so an excluded project is never built. */}
                      <div className="space-y-1">
                        <label
                          htmlFor={`scan-exclusions-${source.source_id}`}
                          className="text-xs text-muted-foreground"
                        >
                          Scan exclusions — optional glob paths to ignore, comma-separated.
                          Excluded code is neither analyzed nor built.
                        </label>
                        <Input
                          id={`scan-exclusions-${source.source_id}`}
                          value={scanExclusionsFor(source.source_id)}
                          onChange={(e) => setScanExclusions(source.source_id, e.target.value)}
                          placeholder="tests/reference/**, vendor/**"
                          spellCheck={false}
                          autoComplete="off"
                          className="h-8 font-mono text-xs"
                        />
                      </div>
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <Button
            onClick={handleStart}
            disabled={selectedLayers.length === 0 || startAnalysis.isPending || updateSettings.isPending}
          >
            {startAnalysis.isPending || updateSettings.isPending ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <Play className="mr-2 h-4 w-4" />
            )}
            Start Analysis
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
