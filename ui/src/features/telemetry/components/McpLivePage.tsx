import { useCallback, useEffect, useMemo, useState } from 'react'
import { useQuery } from '@tanstack/react-query'

import { Card } from '@/components/ui/card'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { EmptyState } from '@/components/common/EmptyState'
import { Activity, AlertTriangle, ArrowLeft, Clock, CheckCircle2, XCircle, Zap, Settings, BarChart3, TrendingUp } from 'lucide-react'
import {
  getActiveSessions,
  getSessionTimeline,
  getTelemetryScope,
} from '../api/telemetryApi'
import type {
  ActiveSessionSummary,
  ResolvedAddress,
  SessionTimelineResponse,
  TimelineEntry,
  TimelineGap,
  WithheldProject,
} from '../types/telemetry'
import { McpConfigPanel } from './McpConfigPanel'
import { SlowestToolsPanel } from './SlowestToolsPanel'
import { ToolStatsTab } from './ToolStatsTab'
import { EffectivenessPanel } from './EffectivenessPanel'
import { TenantLensNotice } from './TenantLensNotice'

function formatMs(ms: number): string {
  if (!ms) return '–'
  if (ms < 1000) return `${ms}ms`
  return `${(ms / 1000).toFixed(1)}s`
}

const EMPTY_SESSIONS: ActiveSessionSummary[] = []

type Tab = 'sessions' | 'effectiveness' | 'config' | 'stats'

function formatTimestamp(ts: number): string {
  if (!ts) return '-'
  return new Date(ts * 1000).toLocaleString()
}

function formatRelative(ts: number): string {
  if (!ts) return '-'
  const diff = Math.floor(Date.now() / 1000 - ts)
  if (diff < 60) return `${diff}s ago`
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`
  return `${Math.floor(diff / 86400)}d ago`
}

export function SessionTable({
  sessions,
  onSelect,
}: {
  sessions: ActiveSessionSummary[]
  onSelect: (sessionId: string) => void
}) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-left text-muted-foreground">
            <th className="py-3 px-4 font-medium">Session ID</th>
            <th className="py-3 px-4 font-medium">User</th>
            <th className="py-3 px-4 font-medium">Started</th>
            <th className="py-3 px-4 font-medium">Last Activity</th>
            <th className="py-3 px-4 font-medium text-right">Tool Calls</th>
            <th className="py-3 px-4 font-medium text-right">Files</th>
            <th
              className="py-3 px-4 font-medium text-right"
              title="MCP tool call latency: p50 / p95 / max (this session)"
            >
              Latency p50/p95/max
            </th>
          </tr>
        </thead>
        <tbody>
          {sessions.map((s) => (
            <tr
              key={s.session_id}
              className="border-b cursor-pointer hover:bg-muted/50 transition-colors"
              onClick={() => onSelect(s.session_id)}
            >
              <td className="py-3 px-4 font-mono text-xs">
                {s.session_id.slice(0, 12)}...
              </td>
              {/*
                Who, and separately what they ran. The client used to stand in
                for the user whenever `user_name` was missing, so a column
                headed User answered a question nobody asked and a page of
                software names read as a page of people. The client is worth
                seeing — it is just not an answer to "who" — so it sits beside
                the name as a muted chip, and an unknown user says so.
              */}
              <td className="py-3 px-4">
                <div className="flex items-center gap-2">
                  {s.user_name ? (
                    <span className="font-medium">{s.user_name}</span>
                  ) : (
                    <span
                      className="text-muted-foreground italic"
                      title="No user was recorded for this session"
                    >
                      unknown
                    </span>
                  )}
                  {s.client_name && (
                    <Badge variant="secondary" className="font-normal">
                      {s.client_name}
                    </Badge>
                  )}
                </div>
              </td>
              <td className="py-3 px-4 text-muted-foreground">
                {formatRelative(s.started_at)}
              </td>
              <td className="py-3 px-4 text-muted-foreground">
                {formatRelative(s.last_activity_at)}
              </td>
              {/*
                The lost-events marker rides in THIS cell rather than in a column
                of its own, because this is the number it qualifies: the count is
                of the session's raw rows, so a lost event lowers it and moves the
                latencies beside it. A column would be empty on every healthy row
                and the marker would sit a table-width away from what it is about.

                Rendered only when non-zero, the idiom this page already uses for
                the same figure on ToolUsagePanel: "no gaps" is the normal state,
                and a permanent 0 is a line the eye stops reading.
              */}
              <td className="py-3 px-4 text-right tabular-nums">
                <span className="inline-flex items-center gap-1.5">
                  {s.tool_calls_so_far}
                  {s.dropped_events > 0 && (
                    <Badge
                      data-testid="session-dropped-badge"
                      variant="destructive"
                      /* Compact and no-wrap on purpose. At the default size this
                         badge broke across two lines inside a narrow numeric
                         column, doubled the row height and read louder than the
                         count it qualifies — the marker is a footnote on the
                         number, not a headline over it. Seen in the browser, not
                         reasoned about: the wrap is invisible to vitest. */
                      className="font-normal text-[10px] px-1.5 py-0 whitespace-nowrap"
                      title={
                        `${s.dropped_events} events were never delivered during ` +
                        'this session\u2019s span, so this count and the latencies ' +
                        'beside it are computed over less than what happened.'
                      }
                    >
                      {s.dropped_events} lost
                    </Badge>
                  )}
                </span>
              </td>
              <td className="py-3 px-4 text-right tabular-nums">
                {s.edited_files_count}
              </td>
              <td className="py-3 px-4 text-right tabular-nums text-xs text-muted-foreground">
                {s.tool_calls_so_far === 0 ? (
                  <span>–</span>
                ) : (
                  <span>
                    {formatMs(s.latency_p50_ms)} / {formatMs(s.latency_p95_ms)} /{' '}
                    <span className="text-foreground font-medium">
                      {formatMs(s.latency_max_ms)}
                    </span>
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  )
}

export function TimelineView({
  sessionId,
  onBack,
}: {
  sessionId: string
  onBack: () => void
}) {
  /*
    A session's feed is read like a log, so the page opens on the END of the trail and walks
    backwards on request. The largest session measured holds 8 658 rows (ADR-205, amendment
    2026-10-15); before this the panel asked for all of them on every poll.

    The rows live here rather than in the query cache because they ACCUMULATE: three roads
    write into one list — the first page, each "load earlier", and the poll, which asks only
    for what is newer than the newest row already held. Every fetch is anchored to a cursor
    this page holds, so the list can neither repeat a row nor leave a hole in the middle, and
    the poll's answer is almost always empty.
  */
  const [rows, setRows] = useState<TimelineEntry[]>([])
  const [gaps, setGaps] = useState<TimelineGap[]>([])
  const [names, setNames] = useState<Map<string, AddressName>>(new Map())
  const [olderCursor, setOlderCursor] = useState('')
  const [total, setTotal] = useState(0)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [firstLoad, setFirstLoad] = useState(true)

  const take = useCallback((feed: SessionTimelineResponse, where: 'earlier' | 'newer') => {
    const page = feed.entries ?? []
    setRows((held) => {
      // Keyed by the row's own cursor, never by its position: two rows share a microsecond
      // routinely, and a poll that re-sent one would otherwise double it on screen.
      const byCursor = new Map(held.map((row) => [row.cursor ?? `${row.at}`, row]))
      for (const row of page) byCursor.set(row.cursor ?? `${row.at}`, row)
      return [...byCursor.values()].sort((a, b) =>
        (a.cursor ?? '').localeCompare(b.cursor ?? '') || a.at - b.at,
      )
    })
    setGaps((held) => {
      const byPlace = new Map(held.map((gap) => [`${gap.first_at}-${gap.last_at}`, gap]))
      for (const gap of feed.gaps ?? []) byPlace.set(`${gap.first_at}-${gap.last_at}`, gap)
      return [...byPlace.values()]
    })
    setNames((held) => new Map([...held, ...addressNames(feed)]))
    if (feed.total_entries !== undefined) setTotal(feed.total_entries)
    // Only the backwards walk moves the older end; a poll's answer says nothing about it.
    if (where === 'earlier') setOlderCursor(feed.older_cursor ?? '')
  }, [])

  // The session can change under this component without it remounting, so everything the
  // page holds is dropped when it does — otherwise the previous session's rows stay on
  // screen under the new session's header.
  //
  // The reset runs DURING RENDER, not in the effect: React's sanctioned "adjust state when a
  // prop changes" pattern, which re-renders before committing instead of cascading after it.
  // Only the read stays in the effect, because a request is a side effect.
  const [loadedSessionId, setLoadedSessionId] = useState(sessionId)
  if (loadedSessionId !== sessionId) {
    setLoadedSessionId(sessionId)
    setRows([])
    setGaps([])
    setNames(new Map())
    setOlderCursor('')
    setTotal(0)
    setFirstLoad(true)
  }

  useEffect(() => {
    let cancelled = false
    void getSessionTimeline(sessionId).then((feed) => {
      if (!cancelled) {
        take(feed, 'earlier')
        setFirstLoad(false)
      }
    })
    return () => {
      cancelled = true
    }
  }, [sessionId, take])

  // The poll: only what is newer than the newest row on screen. An open page of a quiet
  // session therefore costs an empty answer, not the session.
  //
  // No `refetchIntervalInBackground` equivalent: the interval is cleared with the component,
  // and a hidden tab keeps polling — which is correct here only because the answer is small.
  const newestCursor = rows.length > 0 ? (rows[rows.length - 1].cursor ?? '') : ''
  useEffect(() => {
    if (firstLoad) return undefined
    const timer = setInterval(() => {
      void getSessionTimeline(
        sessionId,
        newestCursor ? { after: newestCursor } : undefined,
      ).then((feed) => take(feed, 'newer'))
    }, 10_000)
    return () => clearInterval(timer)
  }, [sessionId, newestCursor, firstLoad, take])

  const loadEarlier = () => {
    if (!olderCursor || loadingEarlier) return
    setLoadingEarlier(true)
    void getSessionTimeline(sessionId, { before: olderCursor })
      .then((feed) => take(feed, 'earlier'))
      .finally(() => setLoadingEarlier(false))
  }

  // The feed is walked in time order with the gaps laid among the entries, which is
  // the whole reason the wire carries INTERVALS rather than a total: a number in a
  // corner cannot say WHERE the session went quiet, and a hole in a sequence reads
  // exactly like a pause. The two lists stay separate in the data and are merged
  // only here, for rendering — anything counting `entries` still counts only things
  // that happened.
  const feed: Array<
    { at: number; gap: TimelineGap } | { at: number; entry: TimelineEntry }
  > = [
    ...rows.map((entry) => ({ at: entry.at, entry })),
    ...gaps.map((gap) => ({ at: gap.first_at, gap })),
  ].sort((a, b) => a.at - b.at)

  return (
    <div>
      <div className="flex items-center gap-3 mb-4">
        <Button variant="ghost" size="sm" onClick={onBack}>
          <ArrowLeft className="h-4 w-4 mr-1" />
          Back
        </Button>
        <h3 className="font-medium text-sm text-muted-foreground">
          Session: <span className="font-mono text-foreground">{sessionId}</span>
          {total > 0 && (
            // Said even when the whole session fits: "12 of 12" and "12" look alike to a
            // reader who does not know which one they are being shown.
            <span className="ml-2 text-xs">
              showing {rows.length.toLocaleString()} of {total.toLocaleString()} events
            </span>
          )}
        </h3>
      </div>

      {firstLoad && <LoadingSpinner />}

      {/*
        Under a known gap this sentence would be a claim about the SESSION built on
        our own failure to receive — the same inversion the weekly report carried
        until AF-371. It is only said when nothing was lost; with a gap on record
        the feed below renders the gap instead, which is the truthful answer.
      */}
      {!firstLoad && rows.length === 0 && gaps.length === 0 && (
        <EmptyState
          icon={<Clock className="h-8 w-8" />}
          title="No events yet"
          description="This session has no recorded events."
        />
      )}

      {olderCursor !== '' && (
        <div className="mb-2 flex justify-center">
          <Button variant="outline" size="sm" onClick={loadEarlier} disabled={loadingEarlier}>
            {loadingEarlier ? 'Loading…' : `Load earlier events`}
          </Button>
        </div>
      )}

      {feed.length > 0 && (
        <div className="space-y-1">
          {feed.map((item, idx) =>
            'gap' in item ? (
              <GapRow key={`gap-${item.gap.first_at}-${idx}`} gap={item.gap} />
            ) : (
              <TimelineRow
                key={item.entry.cursor ?? `${item.at}-${idx}`}
                entry={item.entry}
                names={names}
              />
            ),
          )}
        </div>
      )}
    </div>
  )
}

/**
 * A hole where events should have been.
 *
 * Deliberately NOT styled as another entry: an entry says something happened, and
 * this says the opposite — a dashed rule with no timestamp of its own on the right,
 * because it does not mark a moment, it spans one.
 */
function GapRow({ gap }: { gap: TimelineGap }) {
  return (
    <div
      data-testid="timeline-gap"
      className="flex items-start gap-3 py-2 px-3 rounded-md border border-dashed border-destructive/40 bg-destructive/5"
    >
      <div className="mt-0.5 shrink-0">
        <AlertTriangle className="h-4 w-4 text-destructive" />
      </div>
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2 flex-wrap">
          {/*
            Agreement on BOTH halves. A gap of one is the ordinary case at the
            edge of a flush, and "1 events never arrived" was on screen live —
            the singular path is the one nobody looks at, which is exactly why
            it needs its own test rather than an eye.
          */}
          {/*
            `text-red-700` in light, the token in dark. Measured in the browser
            with a passing known-answer control (black-on-white 21, white-on-white
            1): `text-destructive` on this `/5` tint reads 4.36 against the 4.5
            threshold, `text-red-700` reads 5.87, and dark is already 6.98 on the
            token. Same repair the amber/emerald badges took, for the same reason
            — a light-theme foreground one step short on a tinted ground.
          */}
          <span className="font-medium text-sm text-red-700 dark:text-destructive">
            {gap.event_count === 1
              ? '1 event never arrived'
              : `${gap.event_count} events never arrived`}
          </span>
          {gap.reason && (
            <Badge variant="outline" className="text-[10px] px-1.5 py-0">
              {gap.reason}
            </Badge>
          )}
        </div>
        <div className="mt-1 text-xs text-muted-foreground tabular-nums">
          {formatTimestamp(gap.first_at)} – {formatTimestamp(gap.last_at)}
        </div>
      </div>
    </div>
  )
}

/**
 * What one address is known to name — and the four ways it can be unknown.
 *
 * `undefined` (not in the map) stays what it always was: the resolver does not read that kind,
 * so the address itself is the honest thing to show. The others are facts, and each had been
 * rendered as that same silent digest until 2026-10-15:
 *
 *  - `gone` — the resolver reads that kind and the entry is not there. Only it may say this.
 *  - `refused` — this address's PROJECT was not named for this caller, with the cause in
 *    words. One deleted project used to blank the names of every other project in the feed.
 *
 * There is no `pending`: the names arrive with the rows, so a row is never on screen without
 * its answer. While the feed was assembled in the browser this state existed and had to be
 * said out loud, because a row waiting for a name looked exactly like one that cannot have
 * one.
 */
type AddressName = ResolvedAddress | { gone: true } | { refused: string }

/** The addresses a row carries, named where the feed can name them. */
function Addresses({
  value,
  names,
}: {
  value: string
  names?: Map<string, AddressName>
}) {
  const addresses = value.split(',').filter(Boolean)
  if (addresses.length === 0) return null
  return (
    <span className="inline-flex flex-wrap gap-x-2 gap-y-0.5 align-top">
      {addresses.map((address) => {
        const named = names?.get(address)
        // Asks for the shape that HAS a name, not for the absence of one marker: the
        // unknowns are four now, and `!('gone' in named)` quietly sent three of them into
        // the branch that renders `named.title`.
        if (named && 'title' in named) {
          return (
            <span key={address} className="inline-flex items-baseline gap-1 min-w-0">
              {/*
                The hover shows the full NAME first: the text is clipped at 42 characters and
                an operator reading a truncated title wants the rest of it, not the digest
                they already could not read. The address follows on its own line, for whoever
                needs to go looking for the entry.
              */}
              <span
                className="truncate max-w-[42ch]"
                title={`${named.title}\n${shortAddress(address)}`}
              >
                {named.title || shortAddress(address)}
              </span>
              <code className="font-mono text-[10px] opacity-60 shrink-0">
                {named.kind === 'convention' ? 'rule' : named.type || named.kind}
              </code>
            </span>
          )
        }
        return (
          <span key={address} className="inline-flex items-baseline gap-1 min-w-0">
            <code className="font-mono text-[11px] break-all">{shortAddress(address)}</code>
            {named && 'gone' in named && (
              // Said only where the resolver reads that kind. A convention once appeared in
              // this bucket and the access panel told an operator that 12 live rules "no
              // longer exist" — the one sentence this row must not invent.
              <span className="shrink-0 opacity-70">— no longer in the base</span>
            )}
            {named && 'refused' in named && (
              <span className="shrink-0 opacity-70">— {named.refused}</span>
            )}
          </span>
        )
      })}
    </span>
  )
}

/**
 * The keys whose values are comma-joined addresses, taken from the ROW.
 *
 * This used to be a list here — `['recalled', 'knowledge_named']` — and a list is a thing
 * somebody has to remember: it was written for the two rows that prompted it and silently
 * skipped `delivered` and `addressed` (every `knowledge_delivered` row) and the four render
 * tiers, which went on showing digests. The producer declares it now (`address_keys`), because
 * the code that puts a key in `attributes` is the one place that knows what it put there.
 *
 * A server that does not send the field yet leaves every row with none, and the feed then shows
 * addresses as it always did — never a guess from a list this component kept.
 */
function addressKeysOf(entry: TimelineEntry): string[] {
  return entry.address_keys ?? []
}

/**
 * What the feed's answer says about each address it carries.
 *
 * A map rather than four lists, because the renderer asks about ONE address at a time. The
 * four answers are kept apart on purpose: a title, an entry that is gone, an address of a
 * kind nothing resolves, and a project whose names were withheld — with the cause in words,
 * because a deleted project, a missing grant and a service that did not answer send three
 * different people to three different places.
 *
 * Addresses of a withheld project are marked by their `<project>::` prefix, which is the same
 * thing the gateway used to decide what to withhold.
 */
function addressNames(feed: SessionTimelineResponse | undefined): Map<string, AddressName> {
  const out = new Map<string, AddressName>()
  if (!feed) return out
  for (const item of feed.names ?? []) out.set(item.address, item)
  for (const address of feed.vanished ?? []) out.set(address, { gone: true })
  // A refusal about the PROJECT is written last, over any `gone`: a project nobody can read
  // resolves no candidates, so its addresses also arrive as vanished — and "this entry no
  // longer exists" would blame the entry for the project's absence.
  // `unresolvable_kind` is deliberately NOT recorded: the feed has nothing to say about
  // those, and saying nothing is what printing the address already does.
  const refusals = new Map<string, string>(
    (feed.withheld ?? []).map((item: WithheldProject) => [item.project_id, item.reason]),
  )
  if (refusals.size > 0) {
    for (const entry of feed.entries) {
      for (const key of entry.address_keys ?? []) {
        for (const address of (entry.attributes[key] ?? '').split(',').filter(Boolean)) {
          const reason = refusals.get(address.slice(0, address.indexOf('::')))
          if (reason) out.set(address, { refused: reason })
        }
      }
    }
  }
  return out
}

/** `<uuid>::knowledge/decision/habc…` reads as `knowledge/decision/habc…`. */
function shortAddress(address: string): string {
  const cut = address.indexOf('::')
  return cut === -1 ? address : address.slice(cut + 2)
}

/**
 * A recollection the hook OFFERED the agent, in words a person can read.
 *
 * The raw event name is `knowledge_recalled` and the raw payload is three numbers; printed as
 * `k: v` pairs they say nothing to the operator this page exists for. Two things have to travel
 * WITH the claim rather than in a page header, because a disclaimer's distance from what it
 * disclaims decides whether it is read:
 *
 *  - offered is not read. The hint reaches the model's context; whether the agent opened the
 *    entry is a different question this row cannot answer.
 *  - the word is not recorded. It is a token out of the agent's own reasoning, so it never
 *    leaves the hook — and an operator who is not told that reads the row as missing data.
 */
function RecallDetail({
  attributes,
  names,
}: {
  attributes: Record<string, string>
  names: Map<string, AddressName>
}) {
  const uses = attributes.uses
  const recalled = attributes.recalled ?? ''
  return (
    <>
      <div className="mt-1 text-xs text-muted-foreground">
        {uses
          ? `The agent had used the word ${uses} times before this.`
          : 'How often the agent had used the word was not recorded.'}{' '}
        Offered, which is not the same as read — and the word itself stays in the hook.
      </div>
      {recalled && (
        <div className="mt-1 text-xs text-muted-foreground">
          <Addresses value={recalled} names={names} />
        </div>
      )}
    </>
  )
}

/**
 * What happened to the completion checklist at the end of a turn, in words.
 *
 * The raw row is `completion_checkpoint` with `outcome: missed`, which tells an operator nothing
 * about what was missed or what it cost. Two things travel with the claim rather than in a page
 * header: a miss is FAIL-OPEN (nothing was blocked, and the next turn tries again), and the agent
 * was told, so this is not a silent loss.
 */
function CheckpointDetail({ attributes }: { attributes: Record<string, string> }) {
  const missed = attributes.outcome === 'missed'
  const waited = Number(attributes.waited_ms ?? '0')
  // Milliseconds under a second, seconds above it: `(0.15).toFixed(1)` is "0.1", and a
  // delivery that took 150 ms printed as "0.1 s" is a rounding a reader cannot check.
  const took = waited <= 0 ? null : waited < 1000 ? `${waited} ms` : `${(waited / 1000).toFixed(1)} s`
  return (
    <div className="mt-1 text-xs text-muted-foreground">
      {missed
        ? `The checklist did not arrive${took ? ` — the server did not answer within ${took}` : ''}. Nothing was blocked, and the agent was told; the next end of a turn tries again.`
        : `The checklist reached the agent${took ? ` in ${took}` : ''}.`}
    </div>
  )
}

/** The keys a checkpoint row says itself. */
const CHECKPOINT_KEYS = new Set(['outcome', 'waited_ms', 'curl_rc'])

/** The keys a recall row puts into its own sentence, so the generic list does not repeat them. */
const RECALL_KEYS = new Set(['uses', 'recalled', 'hints'])

/**
 * What an EMPTY attribute value means, where it means something.
 *
 * `agent_id: ` printed as a bare empty pair says nothing, and it is on 486 of 498
 * `knowledge_delivered` rows in a day — so nearly every row carried a line that reads as
 * missing data. It is not missing: the producer writes `""` for the main agent
 * (`routes/conventions.py`, "Written as "" for the main agent"), and a row older than that key
 * reads the same way. Any other empty value is dropped rather than printed as a blank pair.
 */
const EMPTY_MEANS: Record<string, string> = { agent_id: 'main agent' }

/**
 * What a row of addresses is SAYING, for the keys where the key is not the sentence.
 *
 * `addressed` is the one that had to be fixed: it means "these arrived carrying the anchor that
 * matched — the reason a reader can see" (`api_gateway.telemetry_delivery.Delivered`), and
 * beside Profile's own wording about entries an agent already holds, an administrator read it
 * as "sent as an address instead of a body" — the opposite claim, on the same screen
 * (2026-10-15, scene 8 of the 0.1 film).
 *
 * A key with no phrase here keeps printing as itself, which is what every key did before, so
 * nothing depends on this map being complete — the render tiers of a report (`whole`,
 * `quoted`, `named`, `not_shown`) are words already and stay as they are.
 */
const ADDRESS_ROW_SAYS: Record<string, string> = {
  delivered: 'Delivered',
  addressed: 'Delivered saying why they apply here',
  withheld: 'Held back — already shown in full earlier',
}

function TimelineRow({
  entry,
  names,
}: {
  entry: TimelineEntry
  names: Map<string, AddressName>
}) {
  const isRecall = entry.kind === 'hook_event' && entry.label === 'knowledge_recalled'
  const isCheckpoint = entry.kind === 'hook_event' && entry.label === 'completion_checkpoint'
  const named = entry.attributes.knowledge_named
  // Every other key the ROW says holds addresses — `delivered` and `addressed` on a delivery,
  // the four tiers on a render report. They used to fall through to the generic `k: v` list
  // and print digests; the two that had a renderer were the two somebody remembered.
  const addressRows = addressKeysOf(entry)
    .filter((key) => key !== 'knowledge_named' && !(isRecall && RECALL_KEYS.has(key)))
    .map((key) => [key, entry.attributes[key] ?? ''] as const)
    .filter(([, value]) => value !== '')
  // Only what this row renders ITSELF is taken out of the generic `k: v` list. Nothing else is
  // hidden: `project_id` and `delivery_id` still show on the rows that have always shown them,
  // because a row quietly losing a field it used to carry is a change nobody asked for.
  const spoken = new Set([
    'knowledge_named',
    ...addressRows.map(([key]) => key),
    ...(isRecall ? RECALL_KEYS : []),
    ...(isCheckpoint ? CHECKPOINT_KEYS : []),
  ])
  const rest = Object.entries(entry.attributes)
    .filter(([key]) => !spoken.has(key))
    // An empty value is printed only where emptiness MEANS something (`EMPTY_MEANS`); the
    // rest would be a key with nothing after it, which a reader can only take for a gap.
    .filter(([key, value]) => value !== '' || key in EMPTY_MEANS)
    .map(([key, value]) => [key, value === '' ? EMPTY_MEANS[key] : value] as const)
  // Agreement on BOTH halves, for the reason the gap row above carries a comment about: the
  // singular path is the one nobody looks at, and `1 recollections offered` was how that
  // defect read on screen.
  const hints = Number(entry.attributes.hints ?? '1')
  const label = isRecall
    ? hints > 1
      ? `${hints} recollections offered`
      : 'Recollection offered'
    : isCheckpoint
      ? entry.attributes.outcome === 'missed'
        ? 'Completion checklist missed'
        : 'Completion checklist delivered'
      : entry.label
  return (
    <div className="flex items-start gap-3 py-2 px-3 rounded-md hover:bg-muted/30 transition-colors">
      <div className="mt-0.5 shrink-0">
        {entry.kind === 'tool_call' ? (
          entry.success ? (
            <CheckCircle2 className="h-4 w-4 text-green-500" />
          ) : (
            <XCircle className="h-4 w-4 text-destructive" />
          )
        ) : (
          <Zap className="h-4 w-4 text-blue-500" />
        )}
      </div>
      <div className="flex-1 min-w-0">
        <div className="flex items-center gap-2">
          <span className="font-medium text-sm">{label}</span>
          <Badge variant="outline" className="text-[10px] px-1.5 py-0">
            {entry.kind}
          </Badge>
          {entry.duration_ms > 0 && (
            <span className="text-xs text-muted-foreground">
              {entry.duration_ms}ms
            </span>
          )}
        </div>
        {isRecall && <RecallDetail attributes={entry.attributes} names={names} />}
        {isCheckpoint && <CheckpointDetail attributes={entry.attributes} />}
        {/*
          What the agent fetched ITSELF, under the call that fetched it. The feed's whole point
          is the difference between this and the hook rows above it, and until now this side was
          invisible: the timeline did not select the column, so a background session — which
          runs no hooks — showed tool calls and no knowledge at all.

          "named" and not "read": `get_knowledge` and `brief_me_on` hand bodies over, while
          `list_knowledge` only names entries, and one word has to be true of both.
        */}
        {named && (
          <div className="mt-1 text-xs text-muted-foreground">
            Named <Addresses value={named} names={names} />
          </div>
        )}
        {addressRows.map(([key, value]) => (
          <div key={key} className="mt-1 text-xs text-muted-foreground">
            {ADDRESS_ROW_SAYS[key] ?? key} <Addresses value={value} names={names} />
          </div>
        ))}
        {rest.length > 0 && (
          /*
            Wrapping, and breaking inside a value, because one attribute decides whether the
            others can be read at all: `kinds` arrives as `knowledge,knowledge,…` — 354
            characters with no space in them, so there is no break opportunity, the line runs
            ~1 500 px past this card's clipped box, and every pair after it (`agent_id`,
            `candidates`, `project_id`, `delivery_id`) is pushed off-screen. Measured in
            Chrome 2026-10-15: widest span right edge 3 493 px inside a 1 995 px box.
          */
          <div className="mt-1 flex flex-wrap gap-x-3 text-xs text-muted-foreground">
            {rest.map(([k, v]) => (
              <span key={k} className="break-all">
                {k}: {v}
              </span>
            ))}
          </div>
        )}
      </div>
      <span className="text-xs text-muted-foreground whitespace-nowrap tabular-nums">
        {formatTimestamp(entry.at)}
      </span>
    </div>
  )
}

const TABS: { key: Tab; label: string; icon: typeof Activity }[] = [
  { key: 'sessions', label: 'Sessions', icon: Activity },
  { key: 'effectiveness', label: 'Effectiveness', icon: TrendingUp },
  { key: 'config', label: 'Configuration', icon: Settings },
  { key: 'stats', label: 'Tool Stats', icon: BarChart3 },
]

export function McpLivePage() {
  const [activeTab, setActiveTab] = useState<Tab>('sessions')
  const [selectedSession, setSelectedSession] = useState<string | null>(null)

  const { data, isLoading } = useQuery({
    queryKey: ['active-sessions'],
    queryFn: () => getActiveSessions(),
    refetchInterval: 10_000,
    // No `refetchIntervalInBackground`: this is a panel, and the pause a
    // hidden tab imposes is CORRECT here — nobody is waiting on an outcome.
    // What bounds the staleness on RETURN is this interval, not a focus
    // refetch: nothing here sets `refetchOnWindowFocus`, so it keeps the
    // library default of true — and that only fires on STALE data, which
    // `defaultQueryOptions`' five-minute `staleTime` prevents. Stated rather
    // than left to the default, because the default is also what a site that
    // DOES need the flag looks like.
  })

  // Which tenant lens the gateway RESOLVED for this caller (AF-383). Asked of
  // the server rather than derived from the role here: "may this caller span
  // tenants" has one definition, and a copy of it in the browser would sooner or
  // later caption a lens the panels did not apply.
  //
  // No refetchInterval — the answer moves only when the caller's active company
  // does, and that reloads the page.
  const { data: lens } = useQuery({
    queryKey: ['telemetry-scope'],
    queryFn: getTelemetryScope,
  })

  const sessions = useMemo(() => data?.sessions ?? EMPTY_SESSIONS, [data])

  if (selectedSession) {
    return (
      <div className="p-6">
        <Card className="p-4">
          <TimelineView
            sessionId={selectedSession}
            onBack={() => setSelectedSession(null)}
          />
        </Card>
      </div>
    )
  }

  return (
    <div className="p-6 space-y-4">
      <div className="flex items-center justify-between">
        <div className="flex items-center gap-2">
          <Activity className="h-5 w-5 text-primary" />
          <h2 className="text-lg font-semibold">MCP Live</h2>
        </div>
        <Badge variant="outline">
          {sessions.length} active
        </Badge>
      </div>

      {/* Which tenant lens produced everything below (AF-383). Above the tab bar
          on purpose: it qualifies every tab, not the one in front of you. */}
      {lens && <TenantLensNotice lens={lens} />}

      {/* Tab bar. It scrolls ITSELF on a narrow screen: four tabs are wider than a phone, and a
          row that cannot scroll widens the page's scroll container instead, so opening a tab near
          the edge slid the whole page sideways (e2e/mobile.spec.ts). The scrollbar is thin, not
          hidden: on a narrow desktop window it is the only way a mouse reaches the last tab. */}
      <div className="flex gap-1 border-b overflow-x-auto [scrollbar-width:thin]">
        {TABS.map(({ key, label, icon: Icon }) => (
          <button
            key={key}
            onClick={() => setActiveTab(key)}
            className={`flex shrink-0 items-center gap-1.5 whitespace-nowrap px-4 py-2 text-sm font-medium border-b-2 transition-colors cursor-pointer ${
              activeTab === key
                ? 'border-primary text-primary'
                : 'border-transparent text-muted-foreground hover:text-foreground'
            }`}
          >
            <Icon className="h-4 w-4" />
            {label}
          </button>
        ))}
      </div>

      {/* Tab content */}
      {activeTab === 'sessions' && (
        <div className="space-y-4">
          <SlowestToolsPanel />
          <Card className="p-0 overflow-hidden">
            {isLoading && (
              <div className="p-8">
                <LoadingSpinner />
              </div>
            )}

            {!isLoading && sessions.length === 0 && (
              <EmptyState
                icon={<Activity className="h-8 w-8" />}
                title="No active sessions"
                description="There are no active MCP sessions at the moment."
              />
            )}

            {!isLoading && sessions.length > 0 && (
              <SessionTable sessions={sessions} onSelect={setSelectedSession} />
            )}
          </Card>
        </div>
      )}

      {activeTab === 'effectiveness' && <EffectivenessPanel />}
      {activeTab === 'config' && <McpConfigPanel />}
      {activeTab === 'stats' && <ToolStatsTab />}
    </div>
  )
}

export default McpLivePage
