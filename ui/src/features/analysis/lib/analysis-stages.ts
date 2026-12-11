/**
 * Every stage an analysis run reports, in the order it reports them — the one table the analysis
 * page reads to say where a run is.
 *
 * **What this table cannot tell.** A stage the run passed shows as done even when it had nothing
 * to do: Fetch code on a local project, the Scanner stages on a project with no scanner
 * connected, and the layers a hot run leaves out. The job row says only which stage was reported
 * LAST; nothing records which ones ran. A value this table has no stage for lights nothing — the
 * page shows it verbatim instead of guessing a place for it.
 *
 * A stage is keyed by the `current_layer` value the backend writes while the stage runs, and four
 * producers write it: the analysis runner, per layer (`PIPELINE_STEPS` display names in
 * `ai_council_plugins/runner.py`); `AnalyzeProjectWorkflow._update_progress` (fetch, parse,
 * file scan, relinking, search index) and its `_report_external_progress` (scan, findings); and
 * the analysis queue's `_mark_job` (`starting`).
 * `tests/unit/test_contracts/test_every_analysis_stage_reaches_the_screen.py` reads them all and
 * this file, and fails when a value has no stage or marker here, when a stage or marker here is
 * written by nobody, or when the runner's order and this one part. It reads the table BY LINE
 * SHAPE: one `key:` line per stage, one `name: {` line per marker.
 *
 * Why it exists (2026-09-30): the page carried a hand-kept list that had drifted from all three
 * producers. `vectorizing` — the longest stretch of a large run, 38 of 49 minutes on keycloak —
 * lit no stage at all; neither did parsing, the file scan or git coupling; and L5 stood before
 * L6 although the runner runs L6 first, so L5 read as done before it had started.
 */

export interface AnalysisStage {
  /** The `current_layer` value the backend writes while this stage runs. */
  key: string
  /** The stage on the rail, a noun. */
  label: string
  /** The layer's name in the product's own vocabulary (L1–L10), when the stage is one. */
  code?: string
  /** What the run is doing while the stage runs — the page's headline. */
  doing: string
  /** One sentence on what the stage produces. */
  detail: string
}

export interface AnalysisPhase {
  title: string
  stages: readonly AnalysisStage[]
}

export const ANALYSIS_PHASES: readonly AnalysisPhase[] = [
  {
    title: 'Prepare',
    stages: [
      {
        key: 'cloning',
        label: 'Fetch code',
        doing: 'Fetching the code',
        detail: 'Clones or updates every repository of the project. A local repository is linked in place.',
      },
      {
        key: 'parsing',
        label: 'Parse',
        doing: 'Parsing the source files',
        detail: 'Reads every source file into a syntax tree.',
      },
      {
        key: 'analyzing',
        label: 'File scan',
        doing: 'Scanning the file tree',
        detail: 'Indexes every file and detects the technology stack.',
      },
    ],
  },
  {
    // Run once per language, then merged — the runner's LANGUAGE_SPECIFIC_STEPS.
    title: 'Code',
    stages: [
      {
        key: 'L1',
        code: 'L1',
        label: 'Structure',
        doing: 'Mapping the structure (L1)',
        detail: 'Packages, modules, classes and functions.',
      },
      {
        key: 'L2',
        code: 'L2',
        label: 'Dependencies',
        doing: 'Tracing dependencies (L2)',
        detail: 'Imports and dependencies between modules.',
      },
      {
        key: 'L3',
        code: 'L3',
        label: 'Metrics',
        doing: 'Measuring the code (L3)',
        detail: 'Size, complexity and the call graph.',
      },
      {
        key: 'Data',
        label: 'Data layer',
        doing: 'Reading the data layer',
        detail: 'Tables, columns and the code that maps onto them.',
      },
      {
        key: 'L6',
        code: 'L6',
        label: 'Conventions',
        doing: 'Checking conventions (L6)',
        detail: 'Naming, typing and documentation checks.',
      },
    ],
  },
  {
    // Run once over the merged result — the runner's LANGUAGE_AGNOSTIC_STEPS.
    title: 'Architecture',
    stages: [
      {
        key: 'L5',
        code: 'L5',
        label: 'Patterns',
        doing: 'Detecting design patterns (L5)',
        detail: 'Repositories, factories, adapters and other design patterns.',
      },
      {
        key: 'L4',
        code: 'L4',
        label: 'Architecture',
        doing: 'Recognizing the architecture (L4)',
        detail: 'Layers, subsystems and the overall architecture style.',
      },
      {
        key: 'L7',
        code: 'L7',
        label: 'Domain',
        doing: 'Modeling the domain (L7)',
        detail: 'Bounded contexts and aggregates.',
      },
      {
        key: 'GitCoupling',
        label: 'Change coupling',
        doing: 'Reading the git history',
        detail: 'Files that tend to change together.',
      },
      {
        key: 'L8',
        code: 'L8',
        label: 'Smells',
        doing: 'Looking for smells (L8)',
        detail: 'Code and architecture smells.',
      },
      {
        key: 'L9',
        code: 'L9',
        label: 'Quality',
        doing: 'Scoring quality (L9)',
        detail: 'Quality scores and fitness functions.',
      },
      {
        key: 'L10',
        code: 'L10',
        label: 'Diagrams',
        doing: 'Drawing diagrams (L10)',
        detail: 'Architecture diagrams.',
      },
    ],
  },
  {
    title: 'Knowledge',
    stages: [
      {
        key: 'linking',
        label: 'Bindings',
        doing: 'Relinking knowledge to the code',
        detail:
          'Reattaches conventions and knowledge entries to the code they describe, and records how the architecture changed.',
      },
    ],
  },
  {
    title: 'Scanner',
    stages: [
      {
        key: 'scanning',
        label: 'Scan',
        doing: 'Running the external scanner',
        detail: 'A connected external analyzer scans the code. A project with none connected skips this.',
      },
      {
        key: 'findings',
        label: 'Findings',
        doing: "Importing the scanner's findings",
        detail: "Brings the scanner's issues and metrics into the graph.",
      },
    ],
  },
  {
    title: 'Search',
    stages: [
      {
        key: 'vectorizing',
        label: 'Search index',
        doing: 'Building the search index',
        detail: 'Embeds the code for semantic search. On a large project this is the longest step.',
      },
    ],
  },
]

/**
 * `current_layer` values that name no stage: the moment before the first one (the analysis queue
 * writes `starting` when it hands the run to a worker), and what a run with nothing to analyze
 * leaves behind.
 */
export const NO_STAGE_MARKERS: Readonly<Record<string, { headline: string; detail: string }>> = {
  starting: {
    headline: 'Starting',
    detail: 'The analysis has left the queue and is about to fetch the code.',
  },
  no_repositories: {
    headline: 'Nothing to analyze',
    detail: 'The project has no repositories yet. Add one, then run the analysis again.',
  },
}

export const ALL_STAGES: readonly AnalysisStage[] = ANALYSIS_PHASES.flatMap((phase) => phase.stages)

const STAGE_INDEX = new Map(ALL_STAGES.map((stage, index) => [stage.key, index]))
const MARKERS = new Map(Object.entries(NO_STAGE_MARKERS))

export function stageOf(key: string | null | undefined): AnalysisStage | undefined {
  const index = key ? STAGE_INDEX.get(key) : undefined
  return index === undefined ? undefined : ALL_STAGES[index]
}

/**
 * - `done` — the run went past it.
 * - `running` — the stage the run reports now.
 * - `pending` — not started yet.
 * - `failed` / `stopped` — where a failed / cancelled run was when it ended.
 * - `not-reached` — after the point a run ended.
 * - `skipped` — a finished run that reported nothing past an earlier stage.
 * - `unknown` — a run that stopped without naming a stage: every row stopped before 2026-09-30
 *   lost it when it ended, and such a run may have gone on for hours, so neither "done" nor
 *   "not reached" would be true.
 */
export type StageState =
  | 'done'
  | 'running'
  | 'pending'
  | 'failed'
  | 'stopped'
  | 'not-reached'
  | 'skipped'
  | 'unknown'

/** The state of every stage of {@link ALL_STAGES}, in its order. */
export function readStages(status: string, currentLayer: string | null | undefined): StageState[] {
  const at = currentLayer ? (STAGE_INDEX.get(currentLayer) ?? -1) : -1
  const every = (state: StageState): StageState[] => ALL_STAGES.map(() => state)
  const around = (here: StageState, after: StageState): StageState[] =>
    ALL_STAGES.map((_, i) => (i < at ? 'done' : i === at ? here : after))

  switch (status) {
    case 'COMPLETED':
      if (currentLayer && MARKERS.has(currentLayer)) return every('skipped')
      // state-service clears the stage when a run completes, so a finished row names none.
      return at < 0 ? every('done') : ALL_STAGES.map((_, i) => (i <= at ? 'done' : 'skipped'))
    case 'FAILED':
      return at < 0 ? every('unknown') : around('failed', 'not-reached')
    case 'CANCELLED':
      return at < 0 ? every('unknown') : around('stopped', 'not-reached')
    default:
      return at < 0 ? every('pending') : around('running', 'pending')
  }
}

export type RunTone = 'running' | 'success' | 'warning' | 'failed' | 'neutral'

export interface RunDescription {
  tone: RunTone
  headline: string
  detail: string
}

/** What the page says about a run in words: the headline over the progress bar. */
export function describeRun(run: {
  status: string
  currentLayer: string | null | undefined
  errorMessage: string | null | undefined
}): RunDescription {
  const { status, currentLayer, errorMessage } = run
  const stage = stageOf(currentLayer)
  const where = stage ? `It stopped while ${lowerFirst(stage.doing)}.` : ''

  const marker = currentLayer ? MARKERS.get(currentLayer) : undefined

  switch (status) {
    case 'COMPLETED': {
      if (marker) return { tone: 'neutral', ...marker }
      if (errorMessage) {
        return {
          tone: 'warning',
          headline: 'This run is incomplete',
          detail:
            'The graph was built, but the parts named below are missing from it. Fix them and run the analysis again.',
        }
      }
      return { tone: 'success', headline: 'Analysis completed successfully', detail: '' }
    }
    case 'FAILED':
      return {
        tone: 'failed',
        headline: 'Analysis failed',
        detail: where || 'The run did not record the stage it stopped at.',
      }
    case 'CANCELLED':
      return { tone: 'neutral', headline: 'Analysis cancelled', detail: where }
    default:
      if (stage) return { tone: 'running', headline: stage.doing, detail: stage.detail }
      if (marker) return { tone: 'running', ...marker }
      if (currentLayer) {
        return { tone: 'running', headline: `Working: ${currentLayer.replace(/_/g, ' ')}`, detail: '' }
      }
      // PENDING is the queue (ADR-052): a project's analyses run one at a time.
      return {
        tone: 'neutral',
        headline: 'Waiting in the queue',
        detail: "Analyses of one project run one at a time. This one starts when the one before it finishes.",
      }
  }
}

function lowerFirst(text: string): string {
  return text.charAt(0).toLowerCase() + text.slice(1)
}
