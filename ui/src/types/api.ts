// Mirrors Pydantic models from services/api-gateway/src/api_gateway/schemas/

import type { ForgeProviderKey, ProjectProviderKey } from '@/lib/forge-providers'
import type { LineTextsCarried, RevisionConflictReview } from './knowledge-revisions'

// Auth types

export interface LoginRequest {
  email: string
  password: string
}

export interface UserInfo {
  id: string
  email: string
  name: string
  role: string
  draft_mode?: boolean
}

/**
 * A person's context-delivery limits (ADR-149) — how much the AI Council hooks may add to an
 * agent's context on their own. Characters; `null` = no limit (the default), `0` = off.
 */
export interface ContextDeliveryLimits {
  rules_per_prompt: number | null
  rulebook_at_start: number | null
  file_conventions: number | null
  file_knowledge: number | null
  session_total: number | null
  /** Minutes, not characters (ADR-157): null is the installation's window, 0 is "every time". */
  knowledge_redelivery_minutes: number | null
}

export interface AuthResponse {
  access_token: string
  token_type: string
  user: UserInfo
}

// User management types (admin)

export interface CreateUserRequest {
  email: string
  name: string
  password: string
  role: string
}

export interface UpdateUserRequest {
  name?: string
  role?: string
  is_active?: boolean
}

export interface UserResponse {
  id: string
  email: string
  name: string
  role: string
  is_active: boolean
  created_at: string | null
  last_login_at: string | null
}

export interface UserListResponse {
  users: UserResponse[]
  total: number
  page: number
  page_size: number
}

// Profile types

export interface ChangePasswordRequest {
  old_password: string
  new_password: string
}

export interface ApiKeyInfo {
  id: string
  name: string
  key_prefix: string
  is_active: boolean
  created_at: string | null
  last_used_at: string | null
}

export interface ApiKeyListResponse {
  keys: ApiKeyInfo[]
}

// Project types

// The forges and `local`, from the mirror of the server's list (ADR-213).
export type ProjectProvider = ProjectProviderKey

export interface Project {
  id: string
  name: string
  repository_url: string | null
  languages: string[]
  description: string | null
  // No `status`: the gateway sent a constant ("active" on read, "created" on create) that no
  // service produced, and the card read it as the analysis state (2026-09-23). Health is asked
  // of the health-score endpoint instead.
  // Forge-identity (T1.7.c + T2.1). ``provider`` always populated; ``canonical_url``
  // present for every row (``local://<id>`` for legacy). ``provider_project_id`` is
  // null for provider='local'.
  canonical_url?: string | null
  provider?: ProjectProvider
  provider_project_id?: string | null
  default_branch?: string | null
  // Live HEAD ref of the local working tree (provider='local' only).
  // Null for forge-backed projects and for local projects in detached
  // HEAD state. NewTaskDialog uses this as the auto-fill so the user
  // sees the branch they're actually checked out on.
  current_branch?: string | null
  // Owning user id (ADR-041). Drives background sweeps (analysis + commit-poll
  // run under the owner's per-user forge credentials). Null/empty ⇒ ownerless —
  // the project silently stops updating until an admin reassigns it (M6).
  owner_id?: string | null
  // Company (tenant) the project belongs to (ADR-041). A project belongs to exactly one; the shell
  // compares it with the token's company, because a project of another company must not stay open
  // once the active company moves (CompanySwitcher, "Enter" on Users & Access). Null on rows
  // written before the ADR-121 backfill — unknown, which is not "another company".
  company_id?: string | null
  // Nightly-batch dedup watermark + timestamp (T11.3.b/T11.4). Null = never
  // batched. last_batch_at is ISO-8601; quality pages render it as
  // "Metrics as of <date> (<relative> ago)".
  last_batch_sha?: string | null
  last_batch_at?: string | null
  // Extensible per-project settings (ADR-035). Feature-namespaced JSON object,
  // e.g. `{ precommit: { lint_command, test_command } }`. `{}` when unset.
  settings?: ProjectSettings
  // ADR-046: the project's repository set (0..N). Absent on old gateway
  // responses; [] for a code-less project.
  repositories?: ProjectRepository[]
  // When review started watching this project's merge requests (ISO-8601,
  // server-stamped); null = it does not. The moment IS the sweep's watermark —
  // only merge requests opened after it are reviewed (ProjectResponse).
  mr_watch_enabled_at?: string | null
  // A deletion or clear asked for and not finished (ADR-180); null when none is set. A project
  // being deleted keeps its row until the last step, so the list can show it going away.
  purge?: ProjectPurge | null
  // What the last finished clear did (ADR-180); null = never cleared, which is not a clear that
  // removed nothing.
  last_clear?: ProjectClearOutcome | null
}

/** A deletion or clear under way, as state-service records it (ADR-180). */
export interface ProjectPurge {
  kind: 'delete' | 'clear'
  /** ISO-8601; when it was asked for. */
  requested_at: string | null
  requested_by: string | null
  /** Null while the work runs. Otherwise the step that ran out and why, in the server's words;
   *  asking again resumes from where it stopped. */
  error: string | null
}

/** What the last finished clear did, as the stores counted it (ADR-180). Every count is a
 *  measurement, including a zero — but a field may still be absent on the wire (an older gateway,
 *  a schema that dropped it), so a reader renders `—` for anything that is not a number. */
export interface ProjectClearOutcome {
  finished_at: string
  requested_by: string | null
  /** Nodes the analysis had marked as its own, and deleted. */
  nodes_deleted: number
  /** The project's nodes still there afterwards. */
  nodes_kept: number
  /** Of the kept, the authored ones: knowledge, conventions, review results. */
  nodes_kept_authored: number
  /** Points deleted from the vector collections the analysis fills. */
  points_deleted: number
}

/** The answer to "delete" and "clear": the work is under way (202), not done. */
export interface ProjectPurgeAccepted {
  kind: 'delete' | 'clear'
  workflow_id: string
  /** False when the same purge was already running and this request joined it. */
  started: boolean
}

/** One git repository of a project (ADR-046). */
export interface ProjectRepository {
  id: string
  project_id: string
  /** Directory name under the project root; immutable. */
  name: string
  description: string
  provider: ProjectProvider
  canonical_url: string
  provider_repo_id?: string | null
  default_branch?: string | null
  /** provider='local' only: path under the projects mount. */
  local_path?: string | null
  current_branch?: string | null
  /** Commit-poll backoff. A repository the forge refuses — deleted, renamed,
   *  access revoked — is asked less and less often instead of every sweep
   *  forever. These three are the only surface that says WHY a repository went
   *  quiet; without them it just stops being polled, silently. */
  poll_consecutive_failures?: number
  /** ISO-8601, or null when the repository is due now. */
  poll_next_at?: string | null
  /** The forge's own words from the last refusal. Null once a poll succeeds. */
  poll_last_error?: string | null
}

/** A project befriended by another one. The relation is symmetric, so a
 *  friend row appears on both projects' pages.
 *
 *  Deliberately minimal (id + name): the gateway filters the friend list per
 *  caller, which is why it is served from `/projects/{id}/friends` rather
 *  than embedded in the shared, project-keyed `Project` response. */
export interface FriendlyProject {
  id: string
  name: string
}

export interface FriendlyProjectListResponse {
  friends: FriendlyProject[]
}

/** Per-project external-source opt-in (source-first, ADR-040 §6.2). Keyed by
 *  `source_id`; absent / `enabled:false` ⇒ the source is not run (opt-in). */
export interface ProjectAnalysisSourceSetting {
  enabled?: boolean
  /** Override for the external engine's project key (default: project name). */
  project_key?: string
  /** Build command for the build scan flavors — `dotnet` (C#, e.g.
   *  `dotnet build path/to/App.csproj`) and `jvm` (Java/Kotlin, e.g.
   *  `mvn -B package` / `./gradlew build`). Empty ⇒ the scanner auto-detects the
   *  build target. Ignored by source-text languages (Python/JS/…). */
  build_command?: string
  /** Glob paths the scan must ignore (comma/newline-separated) — e.g.
   *  `tests/reference/**, vendor/**`. Excluded code is hidden from the analyzer
   *  AND from the C# build target, so an excluded project is never built. */
  scan_exclusions?: string
}

/** Per-project settings blob (ADR-035). Open for forward-compat; known
 *  sections typed here. */
export interface ProjectSettings {
  /** Pre-commit quality commands (T8.2.d.2). Project defaults, overridable
   *  per-task via `backend_config.precommit`. */
  precommit?: {
    lint_command?: string
    test_command?: string
  }
  /** External analysis sources this project has opted into (ADR-040). */
  analysis_sources?: Record<string, ProjectAnalysisSourceSetting>
  /** Paths whose findings are analysed but not stored. `paths` is one
   *  free-form string of .gitignore-style patterns, comma- and/or
   *  newline-separated — same dialect as a source's `scan_exclusions`. */
  smell_exclusions?: {
    paths?: string
  }
  /** Whether the nightly analysis, the hourly branch sweep and the re-analysis on a
   *  push to the default branch may rewrite this project. Absent is on;
   *  `enabled: false` freezes it (owner decision 2026-10-28). */
  scheduled_analysis?: {
    enabled?: boolean
  }
  [k: string]: unknown
}

/** One analysis source (engine) as a graph node (source-first, ADR-040). The
 *  native AI Council engine is `kind:"native"`; external analyzers (SonarQube,
 *  …) are `kind:"external"`. */
export interface AnalysisSource {
  source_id: string
  name: string
  kind: 'native' | 'external'
  edition?: string | null
  url?: string | null
  finding_count: number
  /** AI Council language names this source actually covers, detected at run
   *  time (ADR-040 §6.1). Empty ⇒ coverage unknown (no honest-state claim). */
  covered_languages?: string[]
}

export interface AnalysisSourcesResponse {
  sources: AnalysisSource[]
  total: number
}

export interface CreateProjectRequest {
  name: string
  // ADR-046: optional — omit to create a CODE-LESS project (repositories
  // are added later via the project's Repositories panel).
  repository_url?: string
  description?: string | null
  default_branch?: string
  // Forge-origin flow (T1.7.c). All four optional so the legacy local-create
  // flow keeps working unchanged; when any is populated, the api-gateway
  // forwards them to state-service.
  canonical_url?: string | null
  provider?: ProjectProvider
  provider_project_id?: string | null
}

export interface ProjectListResponse {
  projects: Project[]
  total: number
}

export interface StartAnalysisRequest {
  project_id: string
  commit_sha?: string | null
  layers?: string[] | null
}

export interface AnalysisResponse {
  job_id: string
  project_id: string
  status: string
  message?: string | null
}

export interface AnalysisProgressResponse {
  job_id: string
  status: string
  progress_percent: number
  current_layer: string | null
  error_message: string | null
  /** ISO 8601 UTC; null until the run starts / while it runs. Optional: an older gateway omits them. */
  started_at?: string | null
  finished_at?: string | null
  /** What the run tells its reader that is NOT a failure. Never makes a run "with warnings". */
  notices?: string[]
  /** The commit each repository stood on as the run started (ADR-203); null — not recorded. */
  commits?: CommitAtStart[] | null
}

/** One repository's commit at the start of an analysis run (ADR-203). */
export interface CommitAtStart {
  repo: string
  sha: string
  subject: string
  /** ISO 8601 with the committer's offset, as git printed it. */
  committed_at: string
}

export interface SourceReference {
  fqn: string | null
  text: string | null
  score: number | null
  source_type: string | null
}

export interface QueryRequest {
  project_id: string
  /** A retrieval query, not a prompt — nothing on this path is answered by a model. */
  question: string
  use_cache?: boolean
}

export interface QueryResponse {
  answer: string
  sources: SourceReference[]
  /**
   * Retrievers that could not be read. Same three parts as every other degraded surface.
   *
   * It arrived on this response when the retrieval grew a relevance floor: before that an
   * empty answer was impossible, so a dead vector-service showed as a thin page rather than
   * a false one. Now that "nothing matched" is reachable, a page rendered without this is a
   * page that presents an outage as a fact about the project.
   */
  degraded?: DegradedSource[]
}

export interface ErrorResponse {
  detail: string
  error_code?: string | null
  correlation_id?: string | null
}

export interface PaginatedResponse<T> {
  items: T[]
  total: number
  offset: number
  limit: number
}

// Graph visualization types

export interface GraphNode {
  id: string
  fqn: string
  label: string
  node_type: string
  properties: Record<string, unknown>
}

export interface GraphEdge {
  source: string
  target: string
  edge_type: string
  weight: number
}

/**
 * What a missing call edge means in one language an answer shows (ADR-158). `exact`: an edge only
 * where the language names one function, so a missing edge is not a missing call; `heuristic`:
 * matched by name; `not_built`: this language's analysis builds no call edges at all.
 */
export interface CallCoverage {
  language: string
  coverage: 'exact' | 'heuristic' | 'not_built'
  note: string
}

export interface GraphDataResponse {
  nodes: GraphNode[]
  edges: GraphEdge[]
  /** At class and function level: per language shown, what a missing call edge means. */
  call_coverage?: CallCoverage[]
  /**
   * The node the ego view is centred on, as graph-service RESOLVED it — never
   * the `start_fqn` the caller sent. The caller may pass a shortened FQN (that
   * is what `resolve_fqn` is for) while every returned node carries the
   * canonical, project-prefixed one, so the caller's own argument matches
   * nothing. Empty for the whole-project view, which has no centre.
   */
  start_fqn?: string
}

export interface ProjectStatsResponse {
  total_nodes: number
  total_edges: number
  nodes_by_type: Record<string, number>
  edges_by_type: Record<string, number>
  total_loc: number
  major_smells: number
}


export interface DashboardOverviewResponse {
  total_projects: number
  total_loc: number
  active_analyses: number
  /** Unified count of native `:ArchSmell` + external `:Finding` with severity in
   *  {critical, high, medium} — the practical "issues worth surfacing" set
   *  (source-first, ADR-040). Native L8 never emits `critical`, so on native-only
   *  projects this is the old high/medium count; `low` is excluded as noise. */
  major_smells: number
}

// Tree / Code Browser types

/** One node of a Code tree level (ADR-161); `child_count` says whether, and how far, it opens. */
/** A directory a folded tree row stands for above its own: it held nothing but the next one. */
export interface TreeFoldedDirectory {
  fqn: string
  name: string
}

export interface TreeNode {
  fqn: string
  name: string
  node_type: string
  child_count: number
  /**
   * Top first, the directories this row stands for above its own — a chain of directories that each
   * hold one directory is one row (`src/main/java`), and the row is its last directory. Empty
   * for every other row.
   */
  folded: TreeFoldedDirectory[]
}

/**
 * One page of one level of the Code tree — never the whole tree. `parent_fqn` is empty for the
 * roots; `next_offset` is where the next page of the same level starts, null on the last one.
 * The order is the server's: pages are appended, never re-sorted.
 */
export interface TreeLevelResponse {
  parent_fqn: string
  nodes: TreeNode[]
  total: number
  offset: number
  next_offset: number | null
}

/** One level to open on the way to an entity, and the position the level read gives the next step. */
export interface TreePathStep {
  parent_fqn: string
  fqn: string
  index: number
}

/** The levels to open to see `fqn` in the Code tree; no steps when the tree does not draw it. */
export interface TreePathResponse {
  fqn: string
  steps: TreePathStep[]
}

export interface EntityRelation {
  fqn: string
  name: string
  node_type: string
  rel_type: string
}

export interface MethodInfo {
  fqn: string
  name: string
  signature: string
  cyclomatic_complexity: number | null
  cognitive_complexity: number | null
  loc: number | null
  params_count: number | null
}

export interface EntityDetailResponse {
  fqn: string
  name: string
  node_type: string
  properties: Record<string, unknown>
  incoming: EntityRelation[]
  outgoing: EntityRelation[]
  methods: MethodInfo[]
}

// Search types

export interface SearchResultItem {
  fqn: string
  name: string
  node_type: string
  loc: number | null
  /** Test code (ADR-204): marked, never hidden; null when the node carries no mark. */
  is_test?: boolean | null
}

export interface SearchResultsResponse {
  results: SearchResultItem[]
  total: number
  query: string
}

// Jobs types

export interface JobSummary {
  id: string
  project_id: string
  status: string
  progress: number
  current_layer: string | null
  error_message: string | null
  /** Not a failure — see `AnalysisProgressResponse.notices`. */
  notices?: string[]
  started_at: string | null
  finished_at: string | null
  /** See `AnalysisProgressResponse.commits`. */
  commits?: CommitAtStart[] | null
}

export interface JobListResponse {
  jobs: JobSummary[]
  total: number
}

// Quality / Smells types

export interface AffectedEntity {
  fqn: string
  name: string
}

export interface ArchSmellItem {
  type: string
  severity: string
  /** Native category ("code" | "architecture"); normalised onto the shared
   *  category axis with external findings (source-first, ADR-040). */
  category: string
  description: string
  affected_entities: AffectedEntity[]
  detected_in: string | null
  file_path: string | null
  start_line: number | null
  entity_fqn: string | null
}

export interface SmellsResponse {
  smells: ArchSmellItem[]
  total: number
  by_severity: Record<string, number>
}

/** One external finding (source-first, ADR-040) — a `:Finding` reported by an
 *  external analyzer (SonarQube, …). Distinct from native `:ArchSmell`. */
export interface FindingItem {
  source: string
  rule_id: string | null
  rule_name: string | null
  severity: string
  category: string | null
  message: string | null
  file_path: string | null
  line: number | null
  /** The reviewer's name for a model finding (ADR-160); empty for every other source. */
  title?: string
  /**
   * Where the row came from on a branch read (ADR-162): `branch` is the branch's
   * overlay — where review findings live; `base` means the branch was not asked
   * about it, never "still true on the branch". Absent means the base.
   */
  origin?: 'base' | 'branch'
}

export interface FindingsResponse {
  findings: FindingItem[]
  total: number
  by_source: Record<string, number>
  by_severity: Record<string, number>
}

/** One project-level external measure (source-first, ADR-040) — a `:Measure`
 *  aggregate reported by an external analyzer (coverage, ncloc, ratings, …). */
export interface MeasureItem {
  metric_key: string | null
  value: string | null
  unit: string | null
}

export interface MeasuresResponse {
  /** Project-level measures grouped by `source_id`. */
  by_source: Record<string, MeasureItem[]>
  total: number
  /** Per source, the analysis each scan unit's values come from (revision and dates). */
  analyses: Record<string, AnalysedUnit[]>
}

// Metrics / Quality scores types

export interface QualityScore {
  attribute: string
  /**
   * The part of the attribute this row scores — or the STRING 'overall' for the attribute's own
   * score (L9 writes it so; null is accepted for the same meaning).
   */
  sub_attribute: string | null
  /**
   * null when the sub-attribute could not be measured on this project — the
   * inputs L9 needs are absent, and `evidence.unmeasured` names which. Null is
   * NOT zero: zero here is a real and terrible score, which is exactly what the
   * product used to publish for every unmeasurable attribute.
   */
  score: number | null
  /**
   * What the score stands on: `basis` — what it was computed over (reliability: how many
   * production packages, how many named by a smell); `reason` — why there is no score
   * (security); `unmeasured` — which parts an overall score left out.
   */
  evidence: Record<string, unknown>
}

/**
 * `not_measured`: the check's input could not be measured on this project (a JavaScript
 * project's type annotations) — neither a pass nor a fail, and it carries no current value.
 */
export type FitnessStatus = 'pass' | 'warning' | 'fail' | 'not_measured'

/** One entity a counting fitness check counted, as the analysis named it. */
export interface FitnessOffender {
  fqn: string | null
  name: string
  file_path: string | null
  start_line: number | null
  /** Why it counts: `cc=23`, or the smell's own text. */
  detail: string
}

export interface FitnessFunctionItem {
  name: string
  quality_attribute: string
  threshold: string
  /** Null for a `not_measured` check: no number stands where nothing was measured. */
  current_value: string | null
  status: FitnessStatus | string
  severity: string
  /**
   * The first entities a counting check counted, named by the analysis that counted them —
   * `current_value` is how many there are in all. Empty: checked, none. Null: a score check, or
   * an analysis older than this field.
   */
  offenders?: FitnessOffender[] | null
  /** The smell type the offenders are, when they are smells — the issues list can show them all. */
  offender_kind?: string | null
}

/**
 * Each score is null when nothing in the project could be measured for it, and null is NOT
 * zero. The counts say how many entities each score stands on, across all languages.
 */
export interface ConventionsSummary {
  type_hint_coverage: number | null
  type_hint_measured: number
  docstring_coverage: number | null
  docstring_applicable: number
  naming_style_score: number | null
  naming_judged: number
}

export interface MetricsDashboardResponse {
  quality_scores: QualityScore[]
  fitness_functions: FitnessFunctionItem[]
  fitness_summary: Record<string, number>
  conventions: ConventionsSummary | null
}

// Architecture types

export interface ArchGroupItem {
  fqn: string
  name: string
  group_type: string
  layer_order: number | null
  architecture_style: string | null
  members: string[]
}

export interface LayerViolation {
  source_group: string
  target_group: string
  source_layer: number | null
  target_layer: number | null
  evidence: string[]
}

export interface DetectedPatternItem {
  fqn: string | null
  pattern_type: string
  level: string
  confidence: number
  participants: Record<string, unknown>[]
}

export interface ArchitectureResponse {
  groups: ArchGroupItem[]
  violations: LayerViolation[]
  patterns: DetectedPatternItem[]
  architecture_style: string | null
}

// Entity context types

export interface BreadcrumbItem {
  fqn: string
  name: string
  node_type: string
}

export interface EntitySmell {
  smell_type: string
  severity: string
  description: string
}

export interface EntityPattern {
  /** The pattern's FQN, which is also where its subject lives: a
   *  `:DetectedPattern` node carries no `name` by decision (audit AF-199). */
  fqn: string
  pattern_type: string
  confidence: number
  role: string | null
}

export interface EntityInfo {
  fqn: string
  name: string
  node_type: string
  properties: Record<string, unknown>
  file_path: string | null
  start_line: number | null
}

export interface EntityChild {
  fqn: string
  name: string
  node_type: string
  start_line: number | null
}

export interface EntityDependency {
  fqn: string
  name: string
  edge_type: string
  internal: boolean
  file_path: string | null
  start_line: number | null
  /** A call drawn to each of several declarations it may reach (ADR-197); null on an exact edge.
   *  A row standing for several calls carries the fewest, and null when one of them is exact. */
  candidates?: number | null
}

export interface EntityContextResponse {
  entity: EntityInfo | null
  breadcrumb: BreadcrumbItem[]
  dependencies: EntityDependency[]
  dependents: EntityDependency[]
  children: EntityChild[]
  smells: EntitySmell[]
  patterns: EntityPattern[]
  arch_group: string | null
  source_snippet: string | null
  /** Lines the entity spans in the file (0 when no snippet was read). */
  source_total_lines?: number
  /** Snippet stops before the entity ends — say so instead of cutting silently. */
  source_truncated?: boolean
  /** Why the source could not be shown (a file gone from disk, parser-service not answering, no
   *  start line in the graph); null when it was shown or the entity has no file of its own. */
  source_unavailable_reason?: string | null
}

// Code search types

export interface CodeSearchMatch {
  file_path: string
  line_number: number
  line_content: string
  context: string[]
}

export interface CodeSearchFileCap {
  file_path: string
  total_matches: number
  shown_matches: number
}

export interface CodeSearchResponse {
  matches: CodeSearchMatch[]
  total: number
  query: string
  truncated: boolean
  truncation_reason: string
  capped_files: CodeSearchFileCap[]
}

// Drift Detection types

export interface DriftViolation {
  source_group: string
  target_group: string
  source_layer: number | null
  target_layer: number | null
  evidence: string[]
}

export interface AllowedDependency {
  source_group: string
  target_group: string
}

export interface DriftStats {
  total_groups: number
  total_allowed: number
  total_violations: number
  compliance_percentage: number
}

export interface DriftResponse {
  violations: DriftViolation[]
  allowed: AllowedDependency[]
  stats: DriftStats
}

// Find usages types

/** One usage as the gateway's `UsageItem` sends it (`schemas/usages.py`). It is not an
 * `EntityDependency`: there is no `internal` flag, and `node_type` and `provenance` do arrive. */
export interface UsageItem {
  fqn: string
  name: string
  node_type: string
  edge_type: string
  provenance: string
  /** How many declarations a call the language could not pin to one was drawn to (ADR-197): this
   * row is one of them. null on an exact edge. */
  candidates: number | null
  file_path: string | null
  start_line: number | null
}

export interface UsagesResponse {
  target_fqn: string
  usages: UsageItem[]
  total: number
  /** Whether "no caller listed" can mean "unused" in the target's language (ADR-158). */
  call_coverage?: CallCoverage[]
}

// Author info (resolved from user UUID at gateway level)

export interface AuthorInfo {
  id: string
  email: string
  name: string
}

// Knowledge types

/**
 * The ticket an entry a ticket's distillation wrote records (R-KR-47): what was done then, not how
 * the code works now. `date` is when the tracker last updated the ticket, "" when no ticket node
 * was reached; `written_at` is when the entry was written.
 */
export interface TicketHistory {
  tickets: { number: string; url: string; date: string }[]
  written_at: string
}

/**
 * Work an entry was written over that its writer had not committed (R-KR-55): `waiting` — not on the
 * entry's line yet; `overdue` — still not, seven days on, and review was asked (R-KR-54); `unknown` —
 * the writer's tree could not be read. `over` is the commit the writer stood on, `files` the ones not
 * on the line yet. graph-service shapes it (`claim_delivery.uncommitted_payload`).
 */
export interface UncommittedWork {
  state: 'waiting' | 'overdue' | 'unknown'
  over?: string
  files?: string[]
  written_at: string
}

/**
 * One relation knowledge review found between two entries' positions on the reader's line (KR-41):
 * the other entry, and the reviewer's own words for what is superseded or disputed ('' when it gave
 * none). graph-service shapes it (`claim_delivery._related`).
 */
export interface ReviewRelation {
  fqn: string
  title: string
  type: string
  since_commit: string
  wording: string
}

/**
 * The label a code check left on a position, as the reader's line sees it
 * (`claim_delivery.label_payload`). `kind` is open: a kind this page does not know is named, not hidden.
 */
export interface ReviewLabel {
  kind: string
  /** The commit checked; for `outdated` / `code_diverges`, where the code was found to diverge. */
  commit: string
  measured_at: string
  /** Symbols whose code on the reader's line differs from the code checked, or is gone. */
  differs: string[]
  /** For `outdated` / `code_diverges`: what the reviewer found the code doing instead. */
  divergence: string
  /** True when the code checked is older than the entry; null when the order is unknown. */
  code_predates_entry: boolean | null
  /** The entry's text changed since review read it; null when nobody said what the text is now. */
  of_earlier_text: boolean | null
  /** For `check_pending` (KR-14): the symbols not compared with the reader's code yet. */
  pending: string[]
  /** For `check_pending`: how many of the symbols checked were compared. */
  measured: number
}

/**
 * What knowledge review found about an entry on the reader's line (`claim_delivery.claim_payload`):
 * the same dictionary an agent's marks are told from (`formatters.review_marks`). The page draws every
 * mark in it (KR-42); a gate derived from the agent's renderer holds these fields declared.
 */
export interface ReviewClaim {
  standing: string
  /** The position's kind — `decision`, `code_description`, `measurement`, or '' when unknown. */
  kind?: string
  label?: ReviewLabel
  replaced_by?: ReviewRelation[]
  replaces?: ReviewRelation[]
  disputes?: ReviewRelation[]
}

export interface KnowledgeItem {
  fqn: string
  type: 'decision' | 'diagram' | 'note' | 'changelog'
  title: string
  /** What knowledge review found on the reader's line; the listing draws its marks as badges (KR-42). */
  claim?: ReviewClaim | null
  /** Set only on an entry distilled from a ticket (R-KR-47). */
  history?: TicketHistory | null
  /** Set only on an entry written over uncommitted work, or by a writer whose tree was unread (R-KR-55). */
  uncommitted?: UncommittedWork | null
  /**
   * Why the writer's branch was not measured (HK-D25 rule 8): Council placed the entry as knowledge of the
   * project, which may be wider than it holds. graph-service puts it beside the entry (`claim_delivery.beside_entries`).
   */
  line_unmeasured?: string | null
  /** Why the entry is held: saved, never delivered, not counted as knowledge until its branch is established (HK-D25). */
  held_reason?: string | null
  held_at?: string | null
  /** With `held_reason`: the branches the hold offers its writing agent to choose from. */
  held_lines?: string[]
  /** With `held_reason`: the branches its writer's checkouts reported on — the knowledge review's, not the agent's. */
  held_author_lines?: string[]
  revision?: string | null
  revision_conflict?: string | null
  revision_conflict_review?: RevisionConflictReview | null
  format: 'markdown' | 'mermaid' | 'plantuml'
  tags: string[]
  authors?: AuthorInfo[]
  linked_count: number
  created_at: string | null
  updated_at: string | null
  deleted_at: string | null
  validation_state?: ValidationState
  is_draft?: boolean
  draft_owner_id?: string
  /**
   * Branches this entry lives on (ADR-061). Empty means it is not bound to any
   * branch yet — which, while reads are unfiltered, means everyone sees it.
   */
  branches?: string[]
  /**
   * Set only on a machine-written draft (AM-6.1); its presence is what makes an
   * entry provisional. Absent on everything a human wrote or reviewed.
   */
  provisional_until?: string | null
  /** Past its review window. Still shown — hiding it would be a soft delete. */
  provisional_expired?: boolean
  /** Where the entry came from: `session` | `mr` | `seed` | `unknown`. */
  source?: string
  /** The merge request a draft was assembled from, for the reviewer to go and read. */
  work_ref?: string
  /** Files the claim rests on (AM-10.1 provenance). */
  cited_files?: string[]
  /**
   * Entries this one is delivered as contradicting (AF-134, ADR-073). Empty on a clean
   * entry. The same rows reach the agent through `brief_me_on`, hook context and
   * `get_knowledge` — the screen is one surface of the signal, not its only one.
   */
  contradictions?: ContradictionItem[]
  /**
   * When this entry was last built by merging other entries into it (AF-232), and how
   * many went in — cumulative over every merge it survived. Absent on an entry nobody
   * merged into. The survivor keeps its OWN title and gains the absorbed bodies under
   * "Merged from …" headings, so without this an assembly reads as prose somebody wrote.
   */
  assembled_at?: string | null
  assembled_from_count?: number
}

/** One declared supersession this entry takes part in, as it crosses from graph-service (AF-134). */
export interface ContradictionItem {
  /** The sibling entry. Always present — a warning that cannot name the other side is noise. */
  fqn: string
  title: string
  /** Why they cannot both be true, in the declaring author's words. */
  reason: string
  /** `declared` — an author said one entry replaces the other (`supersede_knowledge`). The
   *  contradiction judge that also wrote these was removed with the curator (KC-2.21): two
   *  entries that disagree are now a mark of the knowledge review, not a delivered pair. */
  source: string
  /** ISO-8601: when the declaration was made, not when it was last restated. */
  since: string
  /**
   * Which side the declaration retired. A declaration always names it, and graph-service
   * drops a row that does not.
   */
  direction: 'this_is_stale' | 'sibling_is_stale'
  stale_reason: string
}

/**
 * One attempt at seeding a repository's history into the base (AM-11.3).
 *
 * `history_truncated` is the honest half: a sweep that stopped at its cap must not
 * read like one that covered everything.
 */
export interface KnowledgeSeedRun {
  id: string
  repository_id: string
  provider: string
  provider_repo_id: string
  status: 'succeeded' | 'failed'
  captured: number
  already_captured: number
  failed_units: number
  /**
   * Did the cap cut this run's history short? `null` means nobody could tell — the run
   * never enumerated the history, and that is a third state rather than a quiet `false`.
   *
   * Deliberately NOT a count. The seed asks the forge for one merge request past its cap,
   * so it learns THAT something was left behind and never how much; the field this replaced
   * was an integer bounded to 0 or 1, and the screen printed "1 beyond the cap" for a
   * repository with 5 705 merges outside the window (audit AF-71).
   */
  history_truncated: boolean | null
  reason: string
  triggered_by: string
  started_at: string
  finished_at: string
}

export interface KnowledgeSeedRunsResponse {
  runs: KnowledgeSeedRun[]
}

export interface KnowledgeSeedResponse {
  workflow_id: string
  started: boolean
  repositories: number
}

/** How the stored body was checked (ADR-054). Absent on entries written before it. */
export type ValidationState = 'valid' | 'fixed' | 'unvalidated'

export interface KnowledgeFix {
  rule: string
  message: string
  count?: number
}

export interface KnowledgeRevalidateResponse {
  checked: number
  repaired: { fqn: string; title: string; type: string; content: string; fixes: KnowledgeFix[] }[]
  broken: { fqn: string; title: string; error: string }[]
}

export interface KnowledgeDetail extends LineTextsCarried {
  fqn: string
  type: string
  title: string
  /** What knowledge review found on the reader's line; the panel draws its marks above the body (KR-42). */
  claim?: ReviewClaim | null
  /** Set only on an entry distilled from a ticket (R-KR-47). */
  history?: TicketHistory | null
  /** Set only on an entry written over uncommitted work, or by a writer whose tree was unread (R-KR-55). */
  uncommitted?: UncommittedWork | null
  /**
   * Why the writer's branch was not measured (HK-D25 rule 8): Council placed the entry as knowledge of the
   * project, which may be wider than it holds. graph-service puts it beside the entry (`claim_delivery.beside_entries`).
   */
  line_unmeasured?: string | null
  /** Why the entry is held: saved, never delivered, not counted as knowledge until its branch is established (HK-D25). */
  held_reason?: string | null
  held_at?: string | null
  /** With `held_reason`: the branches the hold offers its writing agent to choose from. */
  held_lines?: string[]
  /** With `held_reason`: the branches its writer's checkouts reported on — the knowledge review's, not the agent's. */
  held_author_lines?: string[]
  revision?: string | null
  revision_conflict?: string | null
  revision_conflict_review?: RevisionConflictReview | null
  content: string
  format: string
  tags: string[]
  /**
   * The hash of the text this read returned (AF-82). An edit sends it back as
   * `expected_content_hash`, so a write composed from this read is refused rather than written over
   * an entry that moved meanwhile. Absent on a server older than the field.
   */
  content_hash?: string
  authors?: AuthorInfo[]
  affected_patterns: string[]
  created_at: string | null
  updated_at: string | null
  validation_state?: ValidationState
  /** Entries this one is delivered as contradicting (AF-134, ADR-073). */
  contradictions?: ContradictionItem[]
  /**
   * What each `affected_patterns` entry is actually doing (AF-39). One per pattern, in the
   * order they were written. Absent on a deployment older than the field.
   */
  pattern_bindings?: PatternBinding[]
  /**
   * When a merge last built this entry out of other entries, and how many went in
   * (AF-232). Declared HERE as well as on {@link KnowledgeItem} because the two are
   * separate interfaces over the same node, and the detail screen is the surface that
   * shows the long caveat above the body — a field named on the list hop and not on this
   * one is the exact "declared on every hop but the reader's" defect AF-232 is about.
   */
  assembled_at?: string | null
  assembled_from_count?: number
}

/**
 * Why one pattern did or did not reach code.
 *
 * The vocabulary is graph-service's (`graph_service/domain/pattern_bindings.py`) — this
 * mirror must not invent a verdict the linker never issues.
 */
export interface PatternBinding {
  pattern: string
  /** Entities the pattern matches project-wide; -1 when the count could not be read. */
  matched: number
  verdict:
    | 'linked'
    | 'topic_word'
    | 'no_match'
    | 'invalid_pattern'
    | 'severed'
    | 'unknown'
  /**
   * For `no_match` only: the live branches whose overlay DOES hold a match, as the linker found
   * them. Absent on rows recorded before the field existed — "no branch recorded", not "none".
   */
  on_branches?: string[]
  /**
   * For a `no_match` path anchor only: where files of the anchor's file name lie in the base
   * graph (graph-service `anchor_whereabouts`, defect eb3d62c3). Computed on the read, never
   * stored; absent when none was found.
   */
  elsewhere?: string[]
}

export interface KnowledgeListResponse {
  entries: KnowledgeItem[]
  /** How many entries the whole filter holds — counted by the server, not off this page. */
  total: number
  /**
   * Every type the base holds, with how many of it the filter leaves — the type filter itself
   * left out, so a badge reads 0 instead of vanishing (ADR-203).
   */
  by_type: Record<string, number>
  /** The base the listing searches: every filter but the search and the type (ADR-203). */
  base_total?: number
  /** Whether entries remain past this page. */
  has_more?: boolean
  offset?: number
  limit?: number
  /**
   * Matches this filter DOES have, outside the branch scope the reader is being
   * served (AF-346). Declared here because a reader who names no branch gets the
   * DEFAULT-branch view, and until this key was read the page had no way to say
   * so: it showed a list and a total, both of which describe the view rather than
   * the base, and nothing on screen contradicted the obvious reading.
   *
   * The gateway has always forwarded it and the MCP surface has always rendered
   * it as a sentence. Only this hop never named it — which is why the number was
   * invisible here rather than missing.
   */
  out_of_scope?: { total?: number; branches?: string[]; branches_total?: number }
  /**
   * Why part of this view is read whole rather than as of the branch's fork (ADR-233) — the server's
   * reason, `""` when every line was cut or none needed to be. Rendered by BranchScopeNotice.
   */
  cutoff_unknown?: string
  /**
   * Everything below is the server's own account of what a `name_match` filter
   * did, and it is declared here for the same reason `out_of_scope` above is:
   * the keys have always crossed the gateway and have always been rendered for
   * agents, and only this hop never named them — so a human's search box was
   * the one reader of this listing that could not see why its answer was empty
   * (AF-118).
   *
   * None of it is a query the browser may re-derive. `name_words` is the
   * server's own split of the phrase, and a renderer that re-split it would be
   * a second expansion implementation free to describe a different question
   * than the one that was answered (AF-30).
   */
  /** The words the title filter required — the server's split, not the box's. */
  name_words?: string[]
  /** Entries matching AT LEAST ONE of those words. Present only on an empty page. */
  partial_total?: number | null
  /** How many BODIES carry the word when no title does. */
  word_in_bodies?: number
  /** The tags that carry it, as `[{tag, entries}]` — values the tag filter answers for. */
  word_in_tags?: { tag?: string; entries?: number }[]
  /** Those tagged entries themselves, handed over rather than recommended. */
  entries_by_tag?: KnowledgeItem[]
  /** Per-word hit counts, so the reader learns WHICH word to keep. */
  word_hits?: { word?: string; entries?: number }[]
  /** Titles carrying no letter of any of the caller's alphabets (AF-342), how many of them carry
   *  any tag (`tagged`) and how many a tag in the caller's alphabets — exactly the keys
   *  graph-service's `_titles_out_of_script` returns. Scripts are Unicode script names in lower
   *  case (`latin`, `cyrillic`, `han`, `old_italic`), any of them. */
  titles_out_of_script?: {
    count?: number
    query_scripts?: string[]
    tagged?: number
    tagged_in_query_scripts?: number
  }
  /** Retired entries this filter matches but the listing excludes. */
  deleted_matches?: number
}

export interface KnowledgeCreateInput {
  type: string
  title: string
  content: string
  format: string
  tags: string[]
  affected_patterns: string[]
}

export interface KnowledgeUpdateInput {
  title?: string
  content?: string
  format?: string
  tags?: string[]
  affected_patterns?: string[]
  /**
   * AF-82 compare-and-set: the `content_hash` this writer read. A body that moved since that read is
   * refused by graph-service (409) instead of overwritten. Empty means "do not guard me".
   */
  expected_content_hash?: string
}

/**
 * A source an answer could not read (AF-32): what kind, which one, and why. The rule every
 * surface that carries it follows: an empty section beside one of these is a GAP, not a
 * fact about the project.
 */
export interface DegradedSource {
  kind: string
  target: string
  detail: string
}

// Health Score types

/**
 * The four ISO 25010 dimensions of the health score. A dimension is `null` when nothing
 * measured it — no native analysis and no connected source's rating — and it is then left
 * out of the score rather than filled in. Security is null on a project without SonarQube:
 * nothing native inspects code for vulnerabilities.
 */
export interface HealthScoreBreakdown {
  maintainability: number | null
  reliability: number | null
  security: number | null
  /** null when no package depends on another, so no cycle could form. */
  structure: number | null
  critical_issues: number
  /** Of the external critical issues, those whose scan is not confirmed to be of the analysed commit. */
  critical_issues_not_current: number
}

/** One scan unit's analysis, as the external source reported it. */
export interface AnalysedUnit {
  scan_unit: string
  revision: string | null
  analyzed_at: string | null
  pulled_at: string | null
}

/** An external rating of one dimension, in the source's own form (A–E) and with its provenance. */
export interface ExternalRating {
  source: string
  rating: string | null
  value: number
  revision: string | null
  analyzed_at: string | null
  pulled_at: string | null
  /** true: scanned at the analysed commit; false: at another commit; null: unknown — never current. */
  current: boolean | null
  units: AnalysedUnit[]
}

export interface DimensionProvenance {
  /** 'native', an external source id, or null when nothing measured the dimension. */
  decided_by: string | null
  native: number | null
  external: ExternalRating | null
}

export interface HealthScoreResponse {
  /** Over the measured dimensions; null when none was measured. */
  score: number | null
  /** null exactly when `score` is. */
  color: 'green' | 'yellow' | 'red' | null
  breakdown: HealthScoreBreakdown
  provenance: Record<'maintainability' | 'reliability' | 'security' | 'structure', DimensionProvenance>
}

// Forge connections (T1.6, ADR-024) — drives Settings → Git Forges UI.
// Mirrors ForgeUserConnection proto + the flattened connected_at field
// returned by the api-gateway REST layer (epoch seconds as int).

export type ForgeProvider = ForgeProviderKey

export interface ForgeConnection {
  provider: ForgeProvider
  // Empty string for GitLab — a user has at most one GitLab token.
  // For GitHub this is the App installation_id (numeric on github.com).
  installation_id: string
  repos_count: number
  scopes: string[]
  // Unix seconds; zero when state-service had no timestamp to copy.
  connected_at: number
  // How the person connected (ADR-213): 'oauth_app', 'personal_token' or
  // 'app_installation'; '' from a forge-service older than the field.
  auth_method: string
  // The forge account the token belongs to, when the forge said so; '' otherwise.
  account_username: string
  // The login a pasted token is presented with (Bitbucket Cloud: the Atlassian account email);
  // '' for an OAuth token and where the forge needs none. Not a secret.
  token_login: string
}

export interface ForgeConnectionsResponse {
  connections: ForgeConnection[]
}

// Forge repo + branch listings (T1.7.a, ADR-024). Wire shape mirrors
// ForgeRepo / ForgeBranch protobufs returned by the api-gateway
// thin-proxy endpoints `/auth/forge/{provider}/repos[/{id}/branches]`.

export interface ForgeRepo {
  // Provider-unique identifier. Numeric string on GitLab, `owner/name`
  // on GitHub (matches what every GitHub collection endpoint uses).
  provider_repo_id: string
  full_name: string
  canonical_url: string
  default_branch: string
  private: boolean
  description: string
  /** Can this connection push to it (ADR-172)? null = the forge did not say — a GitHub
   *  App installation token is not told its own permissions on a repository. */
  writable?: boolean | null
}

export interface ForgeReposResponse {
  repos: ForgeRepo[]
}

export interface ForgeBranch {
  name: string
  head_sha: string
  protected: boolean
}

export interface ForgeBranchesResponse {
  branches: ForgeBranch[]
}

/** Live liveness of a user's forge token (GET /auth/forge/{provider}/connection-health).
 *  `ok` — token works; `reauth_required` — dead/absent refresh token, user must
 *  reconnect; `unreachable` — forge/transport error. */
export type ForgeHealthStatus = 'ok' | 'reauth_required' | 'unreachable'

export interface ForgeConnectionHealth {
  status: ForgeHealthStatus
  provider: string
}

// Aggregate of everything the "New Project → From Forge" modal emits on
// confirm. T1.7.c will feed this into project-create once the P2
// migration widens the project table with canonical_url / provider /
// provider_project_id / default_branch columns.
export interface ForgeProjectSelection {
  provider: ForgeProvider
  provider_repo_id: string
  full_name: string
  canonical_url: string
  default_branch: string
  selected_branch: string
  installation_id: string
}

// Developer VM types (T3.3, ADR-025). Wire shape mirrors the
// api-gateway VMResponse schema — timestamps are epoch seconds
// (0 = never) so downstream rendering can uniformly format them.

export type VMEnrollmentStatus = 'pending' | 'online' | 'offline' | 'revoked'

/** Where the agent runs (RN-5.2): a developer's machine, or the local agent the installation
 *  registers on the Council server itself — updated by upgrading AI Council, not a toolkit push. */
export type VMPlacement = 'vm' | 'council_host'

export interface DeveloperVM {
  id: string
  user_id: string
  name: string
  enrollment_status: VMEnrollmentStatus
  first_connected_at: number
  last_seen_at: number
  revoked_at: number
  metadata: Record<string, unknown>
  created_at: number
  placement: VMPlacement
  /** Operator-managed network address the Council reaches the VM at
   *  for dev-server preview proxying (T10.4.c.0).  Empty string =
   *  unset; the dev-server flow fails fast until populated via PUT
   *  /vms/{id}/host or the agent's heartbeat self-reports it
   *  (T10.4.followup-b.2). */
  vm_host: string
  // --- Toolkit version tracking (T-VMU) ---
  /** Content-derived bundle id the agent reports it is running.  Empty =
   *  unknown.  Differs from `latest_bundle_id` ⇒ an update is available. */
  installed_bundle_id: string
  /** Human/git display string for the installed toolkit. */
  agent_version: string
  /** '' | updating | succeeded | failed | rolled_back | timed_out |
   *  dispatch_failed — lifecycle of the most recent remote update. */
  update_status: string
  /** Failure reason for a failed/rolled-back update. */
  update_error: string
  /** Epoch seconds of the last terminal update; 0 = never. */
  toolkit_updated_at: number
  /** Bundle id the in-flight / most-recent update targeted. */
  requested_bundle_id: string
  /** Latest available bundle id from the manifest. */
  latest_bundle_id: string
  /** Human/git display string for the latest available toolkit. */
  latest_display_version: string
  // --- Host resources, latest reading (2026-08-10) ---
  //
  // `resources_at` is the ONLY field that says whether the others mean
  // anything. 0 = this VM has never reported a reading (an agent predating
  // resource telemetry, or one that has not heartbeat since), which is a
  // DIFFERENT fact from "0 %" and must never render as a measurement. A zero
  // elsewhere beside a non-zero `resources_at` is genuine — an idle box really
  // does report 0 % CPU.
  /** Busy percent since the agent's previous heartbeat, all cores (0..100).
   *  iowait counts as idle, so a box blocked on storage is not "busy". */
  cpu_pct: number
  /** MemTotal - MemAvailable (not - MemFree, which excludes reclaimable cache
   *  and would report every warm Linux box as permanently full). */
  mem_used_bytes: number
  mem_total_bytes: number
  /** Bytes on the filesystem holding the agent's WORK DIR — where task stands
   *  live — not `/`. That is the one that fills and wedges a task. */
  disk_used_bytes: number
  disk_total_bytes: number
  /** Epoch seconds of the reading above; 0 = never reported. A STALE value
   *  means the VM went quiet, not that it is idle. */
  resources_at: number
  /** The caller may act on THIS VM — set its host, update its toolkit, revoke or
   *  remove it (ADR-120). The gateway decides it with the bypasses the per-VM
   *  routes apply: owner, company manager, a `vm:<id>:edit` grant. False on a VM
   *  `Developer VMs · View` merely lets the caller see. */
  may_manage: boolean
  /** The caller may run a task on THIS VM: whoever may manage it, and every member of a company
   *  it is open to (`shared_company_ids`, RN-D21). The New Task dialog offers a VM on this. */
  may_run_tasks: boolean
  /** The companies whose members may run tasks on the VM without a grant on it (RN-D21). The
   *  local agent starts open to the default company, a developer's VM to none. */
  shared_company_ids: string[]
}

export interface SetVMCompaniesRequest {
  /** The whole new set; [] closes the VM to every company. Someone who is not a platform admin
   *  names only companies they belong to — the server keeps the VM's other companies. */
  company_ids: string[]
}

/** Response from POST /vms/{id}/toolkit/update (T-VMU). */
export interface ToolkitUpdateResponse {
  workflow_id: string
  target_bundle_id: string
}


export interface SetVMHostRequest {
  /** Bare hostname / IPv4 / bracketed IPv6.  Empty string clears
   *  the column. */
  vm_host: string
}

export interface ListVMsResponse {
  vms: DeveloperVM[]
}

export interface CreateVMRequest {
  name: string
  scopes: string[]
  expires_days?: number
}

export interface CreateVMResponse {
  vm: DeveloperVM
  // One-shot: UI must surface this exactly once in the Add modal and
  // never persist it client-side.
  token: string
  expires_at: number
  install_command: string
}

// Workspace Task types (T4.7.a, ADR-025). Wire shape mirrors the
// api-gateway TaskResponse schema. Empty strings for vm_id / base_commit /
// stand_path mean "not yet populated" — the fields fill in as the
// TaskLifecycleWorkflow drives the row through created → analyzing → ...
// (caller distinguishes "not yet" from "absent" by emptiness, not null).

export type TaskStatus =
  | 'created'
  | 'analyzing'
  | 'active'
  | 'submitted'
  | 'completed'
  | 'abandoned'
  | 'archived'
  | 'deleted'

export type TaskBackendProvider = 'claude-code' | 'codex' | 'gemini'

/** A task's token limits, by kind — the kinds `GET /tasks/{id}/token-summary` sums. */
export type TokenCaps = Partial<Record<
  'input_tokens' | 'output_tokens' | 'cache_read_tokens' | 'cache_creation_tokens', number
>>

/** What a task's turns spent, by kind of token, and the limits its budget gate reads
 *  (`TaskTokenSummaryResponse`). `turns_without_tokens` counts turns nobody measured. */
export interface TaskTokenSummary {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_creation_tokens: number
  turns_with_tokens: number
  turns_without_tokens: number
  token_caps: TokenCaps
}

export interface TaskBackendConfig {
  provider?: TaskBackendProvider
  model?: string
  /** Optional per-task token limits, one per kind of token (owner decision 2026-10-28: no prices).
   *  Before each turn the gateway refuses it once the task's turns have spent any limit set here.
   *  A kind left out has no limit. */
  token_caps?: TokenCaps
  /** Optional per-task pre-commit override (ADR-035, T8.2.d.2.c). Commands
   *  fall back to the project's `settings.precommit` defaults when absent;
   *  `run_tests` is task-only (default false — tests are opt-in). */
  precommit?: {
    lint_command?: string
    test_command?: string
    run_tests?: boolean
  }
  // Forward-compat: runners may add their own opaque fields.
  [k: string]: unknown
}

export interface Task {
  id: string
  user_id: string
  project_id: string
  vm_id: string
  branch: string
  base_commit: string
  stand_path: string
  status: TaskStatus
  backend_config: TaskBackendConfig
  created_at: number
  updated_at: number
  /** Optional user-editable task name. `null` = unnamed —
   *  UI promotes that to "Untitled task" in headers and falls
   *  back to `project · branch` in lists / sidebar / tabs. */
  name: string | null
  /** Workflow-captured failure reason for terminal abandons.
   *  `null` for healthy tasks; populated when TaskLifecycleWorkflow
   *  exits via `_abandon_and_exit` (clone failure, missing branch,
   *  agent crash, dispatch timeout). UI renders alongside the
   *  abandoned status so the user can see *why* it died. */
  error_message: string | null
  /** MR tracking (T1.9.a + T8.4 + T8.5). Forge-side MR identifier
   *  (GitLab `iid`, GitHub PR number). Empty when no MR has been
   *  opened for this task — sidebar uses this as the "render MR
   *  badge?" gate. */
  mr_provider_id: string
  /** Current MR state observed by ``task_mr_poll``. One of:
   *  `open` | `merged` | `closed` | `locked`. Empty when no MR. */
  mr_state: string
  /** Forge-side URL. Sidebar badge anchor opens in a new tab. */
  mr_web_url: string
  /** MR target branch (usually `main` / `master`). Surfaced in
   *  tooltips so two tasks targeting different release branches
   *  can be told apart at a glance. */
  mr_target_branch: string
  /** Epoch seconds of the last sweep tick. Zero when the sweep
   *  has not observed the row yet. */
  mr_last_polled_at: number
  /** ADR-046: per-repo working state of a multi-repo task —
   *  `{repoName: {base_commit, base_branch, mr_provider_id?, mr_state?,
   *  mr_web_url?, mr_target_branch?}}`. `null`/absent for legacy tasks. */
  repo_state?: Record<string, TaskRepoState> | null
}

/** Per-repo entry of `Task.repo_state` (ADR-046). */
export interface TaskRepoState {
  base_commit?: string
  base_branch?: string
  mr_provider_id?: string
  mr_state?: string
  mr_web_url?: string
  mr_target_branch?: string
}

export interface ListTasksResponse {
  tasks: Task[]
}

export interface CreateTaskRequest {
  project_id: string
  vm_id: string
  branch: string
  /** gitflow new-branch flow: existing branch to start `branch` from.
   *  When set (and ≠ `branch`), the agent clones `base_branch` and
   *  `git checkout -b <branch>` off it. Omit / empty → work on an
   *  existing `branch` directly. */
  base_branch?: string
  backend_config?: TaskBackendConfig
  // Optional credentials forwarded into CloneRepo. Empty for public
  // repos. The api-gateway does NOT persist these — they pass through
  // straight to the workflow input.
  git_username?: string
  git_token?: string
  /** Optional user-editable task name (max 200 chars). Empty / undefined
   *  → DB column stays NULL, UI renders "Untitled task". */
  name?: string
}


export interface RenameTaskRequest {
  /** 1..200 chars, trimmed by the gateway. */
  name: string
}

export interface CreateTaskResponse {
  task: Task
  workflow_id: string
}

export interface AbandonTaskResponse {
  // Empty when the workflow was already terminal — caller treats that
  // as "task already done" rather than an error.
  workflow_id: string
}

// Response from POST /tasks/{id}/suggest-commit-message (T8.2.b.4.b).
// The text is exactly what the runner produced — UI drops it verbatim
// into the editable textarea so the operator can tweak before Commit.
export interface SuggestCommitMessageResponse {
  commit_message: string
}

// Body for POST /tasks/suggest-branch-name. The task does not exist yet
// — the New Task dialog drafts a branch name from the operator's task
// title alone; the LLM runs on the host-side agent-job-worker.
export interface SuggestBranchNameRequest {
  task_title: string
}

// Response from POST /tasks/suggest-branch-name. The text is exactly what
// the runner produced (single-lined, fence-stripped) — the UI normalizes
// it into a valid git ref before filling the new-branch input.
export interface SuggestBranchNameResponse {
  branch_name: string
}

// Body for POST /tasks/{id}/commit (T8.2.d.1.c). Multi-line OK —
// agent passes verbatim to `git commit -m` argv (no shell), so
// embedded quotes / newlines / shell metas are safe.
//
// `staged_paths` (optional) — when set and non-empty, the agent
// stages only those repo-relative paths (`git add -- <paths>`)
// instead of the whole tree (`git add -A`). Lets the operator
// commit a subset of working-tree changes; the omitted paths
// stay dirty for a follow-up commit.
export interface CommitTaskRequest {
  message: string
  staged_paths?: string[]
}

// Stable wire-stable codes the backend's PolicyReason StrEnum emits
// (T8.3.4.a). UI maps these to human labels via
// `features/workspace/lib/policy-reasons.ts`. Unknown future codes
// fall through to a generic label so a backend addition doesn't
// break the UI before the next FE deploy.
export type PolicyReasonCode =
  | 'protected_branch'
  | 'requires_approvals'
  | 'required_status_checks'
  | 'allowed_pushers_restricted'
  | 'force_push_disallowed'
  | 'force_push_user_restricted'

// Body for POST /tasks/{id}/push (T8.3.5.a). force_push + confirmed_reasons
// are optional with permissive defaults — operator's first click ships
// only `{branch}`, the modal-driven retry adds confirmed_reasons.
export interface PushTaskRequest {
  branch: string
  force_push?: boolean
  confirmed_reasons?: string[]
}

// Response from POST /tasks/{id}/push success path (T8.3.5.a).
// Mirror of agent's PushResponse — UI renders «Pushed abcdef0 to
// refs/heads/<branch>» toast + offers Create MR (T8.4) affordance.
// One repository of a multi-repository push (ADR-046, M5.4).
export interface RepoPushResult {
  repo: string
  pushed_sha: string
  remote_ref: string
  // The forge's sentence when it did not show this connection the branch's rules (Bitbucket
  // without repository admin, ADR-213): pushed, not judged by Council. Empty when read.
  protection_unreadable_because?: string
}

export interface PushTaskResponse {
  // Every pushed repository of a multi-repository task; the scalars mirror the first one.
  repos?: RepoPushResult[]
  pushed_sha: string
  remote_ref: string
  protection_unreadable_because?: string
}

// Detail body returned with HTTP 412 from POST /tasks/{id}/push when
// the policy gate refuses the push (T8.3.5.a, knowledge entry
// `T8.3.5.a Push endpoint wire-format parser`).
//
// Two distinct `type` values disambiguate the violation subtype:
//
// * `policy_blocked` — BLOCK reasons fired (force-push disallowed,
//   etc). Cannot be confirmed away. UI renders BLOCK card with
//   disabled Push button.
// * `confirmations_missing` — operator hasn't ticked every required
//   reason. UI renders modal with checkbox per reason; ticking all
//   + retry POST clears the gate.
//
// `reasons` carries wire-stable codes. `message` is the original
// rag-service error string for ops logs / verbatim render.
export interface PushPolicyViolationDetail {
  type: 'policy_blocked' | 'confirmations_missing'
  reasons: PolicyReasonCode[]
  message: string
}

// T-WD-011 — single critical-smell violation row inside the 412
// detail body.  Mirrors `services/rag-service/.../smell_delta_gate.py`
// `SmellDeltaViolation`.  `severity` uses the smell vocab
// (`critical` / `high` / `medium` / `low`) which is distinct from
// convention severity (`must` / `should` / `note`) — UI renders them
// with different chrome.  `file_path` may be empty when the smell is
// entity-scoped without a fixed file; `entity_fqn` similarly may be
// empty when the smell is purely file-scoped.
export interface SmellDeltaViolation {
  smell_type: string
  severity: string
  description: string
  file_path: string
  entity_fqn: string
}

// T-WD-011 — 412 detail body for the pre-MR critical-smell gate.
// Default threshold on the backend is `critical`, so the UI assumes
// every entry here is at-or-above that bar.  No admin override —
// smells are structural defects, not user-defined rules; "override"
// has no defensible semantics here (see backend `smell_delta_gate.py`
// docstring).
export interface SmellDeltaViolationDetail {
  type: 'smell_delta_violation'
  violations: SmellDeltaViolation[]
  message: string
}

// --------------------------------------------------------------------------- #
// T11.6 — task-local pre-merge analysis (ADR-027 option C).                    #
// POST /tasks/{id}/analysis → 202 {workflow_id}; GET → report+delta (404 when  #
// no analysis has run yet).                                                    #
// --------------------------------------------------------------------------- #

export interface StartTaskAnalysisResponse {
  workflow_id: string
}

// One smell in the before/after delta. Identity = (smell_type, entity_fqn||file_path).
export interface TaskAnalysisSmell {
  smell_type: string
  severity: string
  category: string
  description: string
  entity_fqn: string
  file_path: string
}

// Real before/after smell delta of the task work-tree vs main.
// ``delta_available=false`` means the main baseline couldn't be read — added/
// resolved are then empty and the UI must show "delta unavailable" rather than
// presenting every task smell as newly introduced.
export interface TaskAnalysisDelta {
  added: TaskAnalysisSmell[]
  resolved: TaskAnalysisSmell[]
  unchanged_count: number
  main_smell_count: number
  task_smell_count: number
  delta_available: boolean
}

// Response from GET /tasks/{id}/analysis. ``report`` is the parsed absolute
// quality report (schema: knowledge/note/f0d1e89d6d4b43ca815bd94f63dcafeb); ``delta`` is
// the computed before/after vs main.
export interface TaskAnalysisReportResponse {
  task_id: string
  // ``completed`` — report/delta below are populated. ``failed`` — the
  // analysis workflow failed (or finished without a report); report/delta
  // are empty and the UI shows an error + stops polling instead of spinning
  // forever (T14.3/KI-13). A still-running analysis is a 404, not a body.
  status: 'completed' | 'failed'
  project_id: string
  head_sha: string
  base_commit: string
  generated_at: string
  computed_at: string
  report: Record<string, unknown>
  delta: TaskAnalysisDelta
}

// Response from POST /tasks/{id}/commit (T8.2.d.1.c). Carries the
// new commit's metadata so the UI can render a toast (
// «Committed abcdef0 — feat(scope): subject») and a "signed" badge.
export interface CommitTaskResponse {
  commit_sha: string
  commit_subject: string
  signed: boolean
}

// Body for POST /tasks/{id}/create-mr (T8.4). Operator fills the modal
// after a successful push.  ``source_branch`` is implied from the task
// row server-side — keeping it out of the body prevents a stale UI
// from redirecting the MR to a different branch.
export interface CreateMRTaskRequest {
  title: string
  description?: string
  target_branch: string
}

// Response from POST /tasks/{id}/create-mr (T8.4) success path.
// Carries the forge-assigned MR identity so the UI can render a toast
// («MR !42 opened» / «PR #42 opened») and a sidebar badge.
export interface CreateMRTaskResponse {
  provider_mr_id: string
  number: number
  web_url: string
  mr_state: string
  source_branch: string
  target_branch: string
}

// --------------------------------------------------------------------------- #
// T-WD-008 / ADR-034 — task workspace diff + enrichment.                       #
// --------------------------------------------------------------------------- #

// Per-file entry in TaskDiffResponse.files.  Mirrors gateway schema's
// DiffFileSchema (T-WD-007).
export interface TaskDiffFile {
  path: string
  old_path: string
  /** ADDED | MODIFIED | DELETED | RENAMED | COPIED. */
  change_type: string
  lines_added: number
  lines_removed: number
  /** True when the file is in the working tree but not in HEAD. */
  is_untracked: boolean
  /** Non-zero when this entry is an untracked DIRECTORY the agent declined
   *  to expand — the value is how many files it holds. Optional on the wire:
   *  an older agent build simply omits it. */
  collapsed_file_count?: number
  /** True when the file differs from HEAD right now — uncommitted work.
   *  False when the file is in the diff only because an earlier commit on
   *  this task touched it (the diff anchor is ``base_commit`` and never
   *  moves). This is the field the "Working tree" scope filters on, and the
   *  one commit staging is derived from. Optional on the wire: an older
   *  agent build omits it, and the pane then falls back to the cumulative
   *  list rather than showing an empty working tree. */
  in_working_tree?: boolean
}

/** WHICH reference ``commits_ahead`` was measured against.
 *
 *  A count without its basis is not interpretable: "3 ahead of origin/x" and
 *  "3 commits on a branch origin has never seen" are different situations and
 *  call for different actions.
 *
 *  - ``upstream``      — the branch tracks a remote branch (``@{upstream}``).
 *  - ``remote_ref``    — no tracking config, but ``<remote>/<branch>`` exists.
 *  - ``branch_absent`` — the remote has no such branch; everything since the
 *                        task's base commit is unpushed.
 *  - ``mixed``         — a multi-repo stand whose repos disagree.
 *  - ``unknown``       — could not be measured. ``commits_ahead`` is ``-1``,
 *                        and the UI prints an em dash, never a zero. */
export type CommitsAheadBasis =
  | 'upstream'
  | 'remote_ref'
  | 'branch_absent'
  | 'mixed'
  | 'unknown'

/** One local commit on the task branch, with the files it touched.
 *
 *  Exists because the working-tree diff alone cannot answer "what went into
 *  THIS commit?" — a task's diff is cumulative from ``base_commit`` and never
 *  shrinks as commits land. */
export interface TaskCommit {
  /** Full object name. Pass the first 7+ hex chars back as ``commitSha`` to
   *  fetch this commit's own diff. */
  sha: string
  /** First line of the commit message. */
  subject: string
  author_name: string
  /** Author date, epoch seconds. */
  committed_at_unix: number
  lines_added: number
  lines_removed: number
  /** True when the commit is already reachable from the remote ref. False
   *  means it is part of what Push would send — including when no remote ref
   *  exists to compare against, which is a fact about the branch rather than
   *  a default. */
  pushed: boolean
  /** Repository name on a multi-repo stand; empty on a single-repo one. */
  repo: string
  files: TaskDiffFile[]
  /** Files beyond the agent's per-commit cap that were not listed. */
  files_omitted: number
}

// Response for GET /tasks/{id}/diff (T-WD-007).  ETag echoes back as
// If-None-Match on the next request to short-circuit when the diff
// identity is unchanged.
export interface TaskDiffResponse {
  /** Empty when not_modified=true. */
  raw_diff: string
  files: TaskDiffFile[]
  files_changed: number
  lines_added: number
  lines_removed: number
  head_sha: string
  working_tree_hash: string
  base_commit: string
  etag: string
  not_modified: boolean
  /** Local commits on the task branch ahead of the upstream tracking
   *  branch. ``-1`` when no upstream is configured / the count is
   *  unavailable; UI surfaces it as "?" rather than pretending "0
   *  ahead, all pushed". */
  commits_ahead: number
  /** Untracked paths the agent deliberately did NOT expand because a budget
   *  was exhausted. Non-zero means the diff is partial — the pane says so
   *  rather than presenting it as the whole change set. */
  untracked_omitted: number
  /** WHICH reference ``commits_ahead`` was measured against. Optional on the
   *  wire: an older gateway omits it, and the UI then treats the count as
   *  unattributed rather than inventing a basis. */
  commits_ahead_basis?: CommitsAheadBasis
  /** Local commits on the task branch, newest first. Empty when the request
   *  asked for a single commit's diff (``commitSha``) or when the branch has
   *  no local commits. */
  commits?: TaskCommit[]
  /** Commits beyond the agent's cap that were not listed. Non-zero means the
   *  timeline is deliberately partial and says so. */
  commits_omitted?: number
}

// One file's binding in TaskDiffEnrichmentResponse.file_to_fqn.
export interface TaskDiffFileFqnBinding {
  path: string
  fqns: string[]
  /** True when the binding was synthesised from path heuristics. */
  provisional: boolean
}

// Response for GET /tasks/{id}/diff/enrichment (T-WD-007).
// Note: the backend response still carries an ``applicable_conventions``
// field — read by the MCP ``check_diff_conventions`` tool but no longer
// surfaced anywhere in the UI (conventions are advisory; chip surface
// was removed).  Field is intentionally omitted from this UI type.
/** One smell the diff introduced or removed, on the entity it landed on (T-WD-011). */
export interface TaskDiffSmellDelta {
  smell_type: string
  /** `critical` | `high` | `medium` | `low`. */
  severity: string
  description: string
  file_path: string
  entity_fqn: string
}

/** How far the change reaches, aggregated over the entities it touches (T-WD-011). */
export interface TaskDiffImpactSummary {
  affected_entities_count: number
  total_dependent_count: number
  max_transitive_dependents: number
}

export interface TaskDiffEnrichmentResponse {
  file_to_fqn: TaskDiffFileFqnBinding[]
  head_sha: string
  working_tree_hash: string
  etag: string
  not_modified: boolean
  /**
   * Declared here since AF-151. The gateway has sent all three since AF-75 —
   * `schemas/tasks.py` names them and the route fills them — and this type named
   * none, so nothing in the UI could reach them without a cast. The values were
   * arriving in the browser and going nowhere.
   *
   * `degraded` is the load-bearing one: non-empty means the enrichment is
   * INCOMPLETE, so an empty `smells_delta` beside it says "could not read", not
   * "the code you touched is clean".
   */
  smells_delta?: TaskDiffSmellDelta[]
  impact_summary?: TaskDiffImpactSummary
  degraded?: DegradedSource[]
}


// --------------------------------------------------------------------------- #
// Dev-server preview (T10.4.d / T10.5)                                       #
// --------------------------------------------------------------------------- #


/** Lifecycle status surfaced by GET /tasks/{id}/dev-server.
 *  ``not_registered`` is the synthetic sentinel the api-gateway returns
 *  when no dev_server row exists yet (task never started one OR it was
 *  fully torn down).  All other values mirror the durable row's status
 *  column. */
export type DevServerStatus =
  | 'not_registered'
  | 'starting'
  | 'running'
  | 'stopped'
  | 'crashed'


export interface DevServerResponse {
  task_id: string
  /** Empty when status='not_registered'. */
  vm_id: string
  /** 0 when status='not_registered'. */
  port: number
  /** Agent-side PID; 0 for non-running rows. */
  pid: number
  status: DevServerStatus
  /** Epoch seconds. 0 when not yet registered. */
  started_at: number
  /** Epoch seconds of last status flip. */
  updated_at: number
  /** Populated when status in ('stopped','crashed'); 0 otherwise. */
  exit_code: number
  /** Activity-side failure reason for crashed dev servers. */
  error_message: string
  /** Full URL the user opens to reach the dev server (scheme +
   *  <task_id>.<preview_domain>).  Empty when status='not_registered'. */
  preview_url: string
  /** Model B (sysbox) preview only: the task container's IP on the VM
   *  (diagnostic). Empty in host mode. */
  container_host: string
  /** Model B only: all web entry points discovered in the task container's
   *  compose stack. Empty in host mode; the 'primary' one is fronted by
   *  preview_url. */
  entrypoints: DevServerEntrypoint[]
}


/** One previewable web entry point of a Model B task container (parsed from the
 *  dev_server row's entrypoints JSON). */
export interface DevServerEntrypoint {
  /** Compose service name (e.g. 'web'). */
  service: string
  /** Port inside the task container. */
  port: number
  /** Human label for the UI tab. */
  name: string
  /** Default path to open. */
  path: string
  /** The entry fronted by the preview route. */
  primary: boolean
}


export interface StartDevServerRequest {
  vm_id: string
  /** Command line to spawn (e.g. ``npm run dev``). */
  command: string
  /** Optional env map.  Omit PORT unless the command needs it — Council
   *  owns port allocation and a PORT-env mismatch fails the activity. */
  env?: Record<string, string>
}


export interface StartDevServerResponse {
  /** Temporal workflow id (``dev-server-start-<task_id>``). */
  workflow_id: string
}


export interface StopDevServerResponse {
  workflow_id: string
}
