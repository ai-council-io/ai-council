import { useParams } from 'react-router'
import { Bug, Loader2 } from 'lucide-react'
import { ListPane } from '@/components/common/ListPane'
import { SplitView, WorkPage, WorkPageHeader } from '@/components/common/WorkPage'
import { useListReturn } from '@/components/common/use-list-return'
import { NoMatchingFilters } from '@/components/common/NoMatchingFilters'
import { BranchPicker } from '@/features/branches/components/BranchPicker'
import { extractApiError } from '@/lib/api-errors'
import { useMediaQuery } from '@/lib/use-media-query'
import { useComponentVocabulary, useDefectRegister, useFixCommits } from '../api/use-defects'
import type { ComponentVocabulary, VocabularyUnread } from '../lib/component-vocabulary'
import type { DefectRegister } from '../lib/defect-register'
import { fixCommitsVerdict, type FixCommit } from '../lib/fix-commits'
import { useBoardFilter, type BoardView } from '../lib/use-board-filter'
import { useRegisterView } from '../lib/use-register-view'
import { DefectList } from './DefectList'
import { DefectPanel } from './DefectPanel'
import type { Ref } from 'react'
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
  if (register.data) {
    return <Register key={projectId} projectId={projectId} view={view} register={register.data}
      vocabulary={vocabulary.data} openId={defectId} busy={register.isFetching} />
  }
  const header = <DefectsHeader projectId={projectId} view={view} />
  const list = (
    <ListPane label="Defects list" viewportRef={null} busy={register.isLoading}>
      <RegisterState query={register} />
    </ListPane>
  )
  return <WorkPage header={header}><SplitView list={list} /></WorkPage>
}

function DefectsHeader({ projectId, view, open, focusRef }: Readonly<{
  projectId: string
  view: BoardView
  open?: boolean
  focusRef?: Ref<HTMLHeadingElement>
}>) {
  const branch = <BranchPicker projectId={projectId} value={view.branch}
    onChange={(value) => view.set('branch', value)} purpose="Read the defect register from this branch" />
  return <WorkPageHeader title="Defects" detailOpen={!!open} focusRef={focusRef} tools={branch}
    icon={<Bug className="h-5 w-5 shrink-0 text-muted-foreground" />} />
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
  return <EmptyRegister />
}

function EmptyRegister() {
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
  busy: boolean
}

function Register({ projectId, view, register, vocabulary, openId, busy }: Readonly<RegisterProps>) {
  const shown = useRegisterView(register.rows, view, vocabulary)
  const fixes = fixCommitsVerdict(useFixCommits(projectId, view.branch, shown.activeIds).data, shown.activeIds)
  const byDefect = fixes.state === 'read' ? fixes.byDefect : NO_FIXES
  const fold = useFold()
  const wide = useMediaQuery('(min-width: 64rem)', true)
  const { viewportRef, headingRef, detailRef } = useListReturn(openId ?? null, wide, busy)
  const header = <DefectsHeader projectId={projectId} view={view} open={!!openId} focusRef={headingRef} />
  const summary = register.total > 0
    ? <RegisterSummary register={register} shown={shown} fixes={fixes} view={view} fold={fold} />
    : null
  const list = (
    <ListPane label="Defects list" viewportRef={viewportRef} summary={summary}>
      {register.total > 0
        ? <ListOrNone projectId={projectId} view={view} shown={shown} fixes={byDefect} openId={openId} wide={fold.wide} />
        : <EmptyRegister />}
    </ListPane>
  )
  const detail = openId && (
    <div className="h-full" ref={detailRef} tabIndex={-1}>
      <DefectPanel projectId={projectId} branch={view.branch} rows={register.rows} id={openId} fixes={byDefect} />
    </div>
  )
  return <WorkPage header={header}><SplitView list={list} detail={detail} /></WorkPage>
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
