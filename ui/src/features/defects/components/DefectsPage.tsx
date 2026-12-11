import { useParams } from 'react-router'
import { Bug, Loader2 } from 'lucide-react'
import { NoMatchingFilters } from '@/components/common/NoMatchingFilters'
import { BranchPicker } from '@/features/branches/components/BranchPicker'
import { extractApiError } from '@/lib/api-errors'
import { useComponentVocabulary, useDefectRegister, useFixCommits } from '../api/use-defects'
import type { ComponentVocabulary, VocabularyUnread } from '../lib/component-vocabulary'
import type { DefectRegister } from '../lib/defect-register'
import { fixCommitsVerdict, type FixCommit } from '../lib/fix-commits'
import { useBoardFilter, type BoardView } from '../lib/use-board-filter'
import { useRegisterView } from '../lib/use-register-view'
import { cn } from '@/lib/utils'
import { DefectList } from './DefectList'
import { DefectPanel } from './DefectPanel'
import { useFold } from '../lib/use-fold'
import { RegisterSummary } from './RegisterSummary'

/**
 * The project's defect register (ADR-234, decision 11): every knowledge entry tagged `defect` on
 * the chosen line, counted by status and severity — the same answer `list_defects` gives an agent.
 * `/defects/<short id>` opens one defect in a panel beside the list (DF-8.2).
 */
export function DefectsPage() {
  const { id: projectId, defectId } = useParams<{ id: string; defectId?: string }>()
  const view = useBoardFilter()
  const register = useDefectRegister(projectId, view.branch)
  const vocabulary = useComponentVocabulary(projectId)

  if (!projectId) return null
  const hasRows = !!register.data && register.data.total > 0
  return (
    <div className="flex flex-col gap-3 p-4 sm:gap-5 lg:p-6">
      <DefectsHeader projectId={projectId} view={view} className={onPhoneBehind(hasRows && !!defectId)} />
      {hasRows ? (
        <Register projectId={projectId} view={view} register={register.data!} vocabulary={vocabulary.data} openId={defectId} />
      ) : (
        <RegisterState query={register} />
      )}
    </div>
  )
}

/** Below `lg` an open defect takes the screen alone: what stands around the list hides by class, not unmount. */
function onPhoneBehind(open: boolean): string {
  return open ? 'hidden lg:flex' : 'flex'
}

function DefectsHeader({ projectId, view, className }: Readonly<{ projectId: string; view: BoardView; className: string }>) {
  return (
    <header className={cn('flex-wrap items-center justify-between gap-3', className)}>
      <h1 className="flex items-center gap-2 text-xl font-semibold">
        <Bug className="h-5 w-5 text-muted-foreground" />
        Defects
      </h1>
      <BranchPicker
        projectId={projectId}
        value={view.branch}
        onChange={(b) => view.set('branch', b)}
        purpose="Read the defect register from this branch"
      />
    </header>
  )
}

/** Loading, a refused read, or a line with no defects — each says which. */
function RegisterState({ query }: Readonly<{ query: ReturnType<typeof useDefectRegister> }>) {
  if (query.isLoading) {
    return (
      <p className="flex items-center gap-2 text-sm text-muted-foreground">
        <Loader2 className="h-4 w-4 animate-spin motion-reduce:animate-none" /> Reading the register…
      </p>
    )
  }
  if (query.isError || !query.data) {
    return (
      <p role="alert" className="text-sm text-destructive">
        {extractApiError(query.error, 'The register could not be read.')} Nothing was counted.
      </p>
    )
  }
  return (
    <p className="rounded-lg border border-dashed px-4 py-10 text-center text-sm text-muted-foreground">
      No defects are recorded on this line. Agents file them with <code>create_defect</code> when they find one;
      each appears here with its status.
    </p>
  )
}

interface RegisterProps {
  projectId: string
  view: BoardView
  register: DefectRegister
  vocabulary: ComponentVocabulary | VocabularyUnread | undefined
  /** The short id the address names, when a defect is open. */
  openId: string | undefined
}

function Register({ projectId, view, register, vocabulary, openId }: Readonly<RegisterProps>) {
  const shown = useRegisterView(register.rows, view, vocabulary)
  const fixes = fixCommitsVerdict(useFixCommits(projectId, view.branch, shown.activeIds).data, shown.activeIds)
  const byDefect = fixes.state === 'read' ? fixes.byDefect : NO_FIXES
  const fold = useFold()
  return (
    <>
      <div className={cn('flex-col', onPhoneBehind(!!openId))}>
        <RegisterSummary register={register} shown={shown} fixes={fixes} view={view} fold={fold} />
      </div>
      <div className="flex min-w-0 items-start gap-5">
        <div className={cn('min-w-0 flex-1', openId && 'hidden lg:block lg:w-[44%] lg:flex-none')}>
          <ListOrNone projectId={projectId} view={view} shown={shown} fixes={byDefect} openId={openId} wide={fold.wide} />
        </div>
        {openId && <DefectPanel projectId={projectId} branch={view.branch} rows={register.rows} id={openId} fixes={byDefect} />}
      </div>
    </>
  )
}

interface ListOrNoneProps {
  projectId: string
  view: BoardView
  shown: ReturnType<typeof useRegisterView>
  fixes: ReadonlyMap<string, FixCommit[]>
  openId: string | undefined
  wide: boolean
}

function ListOrNone({ projectId, view, shown, fixes, openId, wide }: Readonly<ListOrNoneProps>) {
  if (shown.noneMatch) return <NoMatchingFilters what="defects" onClear={view.clear} />
  return (
    <DefectList
      projectId={projectId}
      view={view}
      tabs={shown.tabs}
      rows={shown.visible}
      triageCount={shown.triageCount}
      fixes={fixes}
      selectedId={openId}
      wide={wide}
    />
  )
}

const NO_FIXES: ReadonlyMap<string, FixCommit[]> = new Map()
