import { useQuery } from '@tanstack/react-query'
import { apiClient } from '@/lib/api-client'
import { activityIsLive } from '../lib/review-request'

/**
 * What review knows about ONE line of development.
 *
 * Every field below is transcribed from `api_gateway/routes/review.py`, not from
 * memory of it. Four situations must never look alike on this surface, and three
 * of the four are absences — so the types carry `null` where the producer means
 * "could not be computed" and a plain value where it means a real zero.
 */

/** One place a finding points at. */
export interface ReviewPlace {
  file_path: string
  /**
   * `null` when no line was recorded — NEVER `0`. Placeless findings already
   * exist in this graph, and a zero would be a line number nobody wrote down.
   */
  line: number | null
}

export interface ReviewFinding {
  /** The finding's KIND (the reviewer's category, hashed into its identity) — not a project rule. */
  rule: string
  judgement: string
  /**
   * The PROJECT rule the finding breaks: set only when the reviewer named one of the rules its
   * call was given (defect b23c7fb8). Absent from a server older than that fix.
   */
  violates_fqn?: string
  violates_name?: string
  places: ReviewPlace[]
  /**
   * Why this finding cannot hang on its line of the merge request; EMPTY when it
   * can (ADR-162). The review's own answer (`domain/line_placement.py`), in words a
   * person reads beside the finding in the publish preview.
   *
   * For a finding with NO place it is the cause's own sentence — the quote was found
   * nowhere, in several files, on the removed side, or in a file the reviewer was not
   * shown (ADR-171). The page prints it and never composes one: until then three
   * surfaces explained every such finding as "the files no longer differ from the
   * base", a cause none of them had.
   *
   * The page READS this and does not decide it. The same rule places the comment
   * on the server, from the stored review, so a second copy here — say, reading
   * `comment_form` and the excerpt's `added` flags — would drift from it, and the
   * drift would show as a preview the server refuses. What the page adds is the
   * one fact the rule cannot know: whether the merge request still shows the
   * commit the review judged (`publish-plan.ts`).
   *
   * `tests/unit/test_contracts/test_the_placement_answer_is_read_wherever_publishing_exists.py`
   * ties this to the publish surface in both directions, and keeps the page from
   * reading `comment_form`, which is one input of the rule rather than its answer.
   */
  not_on_a_line_because: string
  /**
   * EMPTY means ungraded — never `info`, which is the lowest grade a model can
   * assign. Folding the two would bury a finding nobody graded among the
   * trivial ones on a feed that sorts by this scale.
   */
  severity: string
  category: string
  suggestion: string
  reasoning: string
  /**
   * WHICH finding this is across runs. The merge request's publication journal
   * is keyed by it, so a second press can tell what the merge request already
   * holds. Empty only for a finding the store could not identify.
   */
  fingerprint: string
  /**
   * The second pass that judged THIS finding: `performed`, `not_performed`,
   * `skipped`, or EMPTY when nothing recorded one. Per finding, because a line
   * shows findings of many runs side by side. Only `performed` may be published
   * without a person confirming it (design B7 rule 2).
   */
  second_pass: string
  /**
   * The problem's name in the reviewer's words (ADR-160). EMPTY for a finding
   * stored before titles were asked for: the screen then names it by its
   * category (`findingTitle`), never by a title it makes up.
   */
  title: string
  /**
   * The code the finding was placed on — the new-side lines of the hunk its
   * quote was found in, on the commit that was reviewed. `null` for an unplaced
   * finding and for one stored before excerpts were kept: no code, rather than
   * the file as it is now, which may be other code.
   */
  excerpt: CodeExcerpt | null
  /**
   * A person's "not an issue" on this finding of this change (ADR-162); `null` when
   * nobody marked it. A marked finding is still listed — the review raised it — but
   * it leaves what blocks merging and what is offered for publication, and the page
   * shows it in its own section.
   */
  dismissal: FindingDismissal | null
}

/**
 * A person's "not an issue" on one finding of one change (ADR-162) — the gateway's
 * `DismissalSchema`, transcribed.
 *
 * **What it does not do:** follow a finding the reviewer re-worded (the mark is
 * keyed by the finding's fingerprint, so a re-worded finding arrives unmarked and
 * the old mark is reported in `unmatched_dismissals`), reach another branch, or
 * touch what is already published in a merge request.
 */
export interface FindingDismissal {
  fingerprint: string
  /** The user id — what the page compares with the viewer to say "you". */
  dismissed_by: string
  /** Who they were signed in as when they marked it. */
  dismissed_by_name: string
  /** ISO-8601 UTC; EMPTY when not recorded — rendered as absence, never "now". */
  dismissed_at: string
  /**
   * What the finding said when it was marked. Filled on a mark the review no longer
   * raises — it is then the only description of what was marked — and EMPTY on a
   * finding's own mark, where the finding describes itself.
   */
  title: string
  category: string
  /** EMPTY means ungraded, never `info`. */
  severity: string
  file_path: string
  line: number | null
}

/** Consecutive new-side lines; line `i` is `start_line + i`. */
export interface CodeExcerpt {
  start_line: number
  lines: { text: string; added: boolean }[]
  /** The quoted lines, both ends inclusive. */
  focus_first: number
  focus_last: number
  /** Quoted lines beyond what was kept — counted, never dropped in silence. */
  omitted: number
}

/**
 * How many of a run's selected units had RULES to be judged against.
 *
 * Coverage says how much of the change was looked at. This says what it was
 * looked at FOR, and the two come apart completely: an empty rule set resolves
 * into a perfectly good fingerprint, so a run over an empty rulebook stores its
 * units as reviewed and reports coverage byte-identical to a real review.
 *
 * Measured on the live install 2026-09-02: 435 conventions with audience
 * `authoring`, and NOT ONE with `review`. Every run today is a run against zero
 * rules, so this is the ordinary case rather than an edge.
 *
 * `without_rules` and `unknown` are separate because one is a configuration (the
 * project wrote no review rules) and the other is a fault (the set could not be
 * read). One number would mean either.
 */
export interface RuleReach {
  with_rules: number
  without_rules: number
  unknown: number
  /**
   * Units an entity rule could not have reached at ALL — a different question
   * from the three above, which ask whether a unit HAD rules.
   *
   * Entity-scope conventions bind to graph nodes, and the graph describes the
   * base, so a file with no node there cannot receive one however many the
   * project has written (`_absent_from_the_base`, review_service/domain/run.py).
   * Folding it into `without_rules` would send the reader to write a rule that
   * would not reach this file either.
   *
   * Required, not optional: the gateway always sends it (defaulting to 0), and
   * a fixture that omits it should fail to compile rather than read `undefined`
   * and quietly render nothing.
   */
  entity_rules_could_not_bind: number
}

export interface ReviewCoverage {
  selected: number
  reused: number
  checked: number
  failed: number
  waived: number
  verdict: string
  /** Why units went unchecked, counted per reason. Empty when none did. */
  reasons: Record<string, number>
  /**
   * `null` over an empty denominator. The gateway declares `float | None` for
   * exactly this reason, and the screen must render it as an em dash: a `0`
   * here would report "nothing was covered" about a run that had nothing to
   * cover.
   */
  rate: number | null
  /**
   * `null` when the run did not record it — an older stored result, or a
   * producer predating the field. NOT the same as "no rules applied", and
   * rendering the two alike would report a missing record as a fact about the
   * project.
   */
  rule_reach: RuleReach | null
  /**
   * Why this run's coverage is not a number at all; EMPTY when it is one. Sent by
   * the gateway (`CoverageSchema.unmeasurable_reason`) since the field existed and
   * undeclared here until 2026-09-24 — the verdict `unmeasurable` arrived without
   * the sentence that explains it.
   */
  unmeasurable_reason: string
  /**
   * The commit whose tree the reviewer judged (ADR-160). EMPTY when not
   * recorded — a review from before this was kept, or a pre-commit review of
   * uncommitted work, which judged no commit. "Is this review of the current
   * head?" then has no answer, and the screen says so rather than guessing
   * from the branch's analysed commit, which moves with every analysis.
   */
  reviewed_sha: string
  /** The model that judged it; EMPTY when not recorded. */
  reviewer_model: string
  /**
   * Who ANSWERED, per the host worker's endpoint (ADR-166): units per model it named.
   * `{}` is "nobody named a model" — NOT "the chosen model answered"; a key other than
   * `reviewer_model` is another model answering under its name.
   */
  answered_by: Record<string, number>
  /**
   * Where the reviewed change STARTS, and the commit that merged it when it was merged
   * (ADR-169): a branch review judges the branch's own change, from where it left its base
   * line. EMPTY — or absent, from a gateway older than the field — when not recorded; the
   * page then names only the head.
   */
  reviewed_from_sha?: string
  merged_in_sha?: string
  /**
   * Why the files this run did NOT reuse were reviewed again, counted per reason (ADR-170) —
   * the planner's own sentences ("no stored result for this file", "a finding it raised was
   * never confirmed by the second pass"). `{}` when every file was reused, or when the stored
   * review predates the record; `reused === selected` tells the two apart, and the page must
   * not collapse them.
   */
  rechecked_because: Record<string, number>
}

/**
 * A person's press of Review that could not start a run yet — the line was not analysed — kept
 * by review-service until a run starts, and for a day after it closed (ADR-184). Transcribed
 * from `api_gateway/routes/review_activity.py::ReviewRequestSchema`.
 */
export interface ReviewRequest {
  /**
   * `open`, `dispatched`, `refused` or `expired` — `ReviewRequestState`'s name, lower-cased.
   * EMPTY for a state this build does not know. What the page does with each is decided in ONE
   * table, `REQUEST_SHOWN` (`lib/review-request.ts`).
   */
  state: string
  /** The user id of whoever pressed last. */
  requested_by: string
  /** ISO-8601 of the last press; `null` when not recorded. */
  requested_at: string | null
  /** How often the automatic review asked for it since. */
  attempts: number
  /** review-service's own sentence for the last refusal, or why the request closed. */
  last_reason: string
  /** `null` while it is open. */
  closed_at: string | null
  /** The run it started, when it closed as dispatched. */
  run_id: string
}

/** What is going on with the line's review RIGHT NOW (ADR-184) — asked on every open. */
export interface ReviewActivity {
  /** A run of this line going now; EMPTY when none is. */
  run_id: string
  /** Latest attempt if it ended without a result, empty after completion, absent without a receipt. */
  incomplete_run_id?: string | null
  /** Its model calls answered and planned so far (ADR-169); both 0 until anything is planned. */
  calls_done: number
  calls_total: number
  /** `null`: nobody asked for this line in the last day. */
  request: ReviewRequest | null
  /**
   * Non-empty when whether anybody asked could not be READ — which the page must not show as
   * "nobody asked".
   */
  request_unreadable_reason: string
}

export interface ReviewState {
  /** `null` when no run has ever stored state for this line. */
  coverage: ReviewCoverage | null
  /** Non-empty when the READ failed — "we could not tell", not "nobody looked". */
  unavailable_reason: string
  findings: ReviewFinding[]
  /**
   * Marks on this change whose finding this review does not raise (ADR-162): the
   * reviewer stopped raising it, or raised it again in other words — then it is in
   * `findings` as a new, unmarked finding, and the page says so.
   */
  unmatched_dismissals: FindingDismissal[]
  /**
   * What is going on with this line right now (ADR-184): the run going and a person's request.
   * `null` — or absent, from a gateway older than the field — when review-service does not say,
   * which is a different fact from a present activity with nothing going on.
   */
  activity?: ReviewActivity | null
}

/**
 * How often the line is asked again while a run is going or a request waits. The request is
 * served by the automatic review, which looks every five minutes, and the run's own progress is
 * followed by its poll — so this only has to notice the moment either changes hands.
 */
const ACTIVITY_POLL_MS = 15_000

/**
 * The line's review state, or `undefined` while the query has not answered.
 *
 * `branch` goes in the path because the route takes `branch:path` — a branch
 * name legitimately contains slashes, and a plain segment would match only its
 * first part, silently answering about a branch nobody asked for.
 */
export function useReviewState(projectId: string, repoId: string, branch: string) {
  return useQuery({
    queryKey: ['review-state', projectId, repoId, branch],
    // Asked again while something is going on, so a request served after the person left
    // becomes the run it started, and the run becomes its review, without a reload.
    //
    // `refetchIntervalInBackground` is left false on purpose: a hidden tab pauses this, and that
    // is right here. Nothing on the panel counts time locally while it waits — a run's progress
    // comes from the run's own poll, which does keep reading in the background — and on return
    // the interval asks again within one step, well before the five-minute staleTime would.
    refetchInterval: (query) => (activityIsLive(query.state.data?.activity) ? ACTIVITY_POLL_MS : false),
    queryFn: async () => {
      const { data } = await apiClient.get<ReviewState>(
        `/projects/${projectId}/repos/${repoId}/branches/${encodeURI(branch)}/review-state`,
      )
      return data
    },
    enabled: !!projectId && !!repoId && !!branch,
  })
}
