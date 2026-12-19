import { useId, useState, type ReactNode } from 'react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { cn } from '@/lib/utils'
import type { ContextDeliveryLimits } from '@/types/api'
import {
  CHANNELS,
  DEFAULT_REDELIVERY_WINDOW_MINUTES,
  WINDOW,
  formatChars,
  limitError,
  modeOf,
  windowError,
  windowModeOf,
  worstCase,
  type Channel,
  type ChannelSpec,
  type Mode,
  type WindowMode,
} from '../lib/context-delivery'

type Draft = Record<Channel, { mode: Mode; text: string }>
type WindowDraft = { mode: WindowMode; text: string }

function toDraft(limits: ContextDeliveryLimits): Draft {
  const draft = {} as Draft
  for (const { key, presets } of CHANNELS) {
    const value = limits[key]
    draft[key] = {
      mode: modeOf(value),
      text: value !== null && value > 0 ? String(value) : String(presets[0]),
    }
  }
  return draft
}

function toWindowDraft(limits: ContextDeliveryLimits): WindowDraft {
  const value = limits.knowledge_redelivery_minutes
  // Switching to "Minutes" from the installation's window offers an hour: 20 would restate the
  // default under another name.
  return { mode: windowModeOf(value), text: value !== null && value > 0 ? String(value) : '60' }
}

/**
 * Everything a draft stands for, or `null` while any value it sets is not valid. The window is
 * part of the SAME object: the whole object is written on save, so a window left out of it would
 * be reset to the installation's by an edit to any other limit.
 */
function toLimits(draft: Draft, window: WindowDraft): ContextDeliveryLimits | null {
  const limits = {} as ContextDeliveryLimits
  for (const { key } of CHANNELS) {
    const { mode, text } = draft[key]
    if (mode === 'none') limits[key] = null
    else if (mode === 'off') limits[key] = 0
    else if (limitError(text)) return null
    else limits[key] = Number(text.trim())
  }
  if (window.mode === 'installation') limits.knowledge_redelivery_minutes = null
  else if (window.mode === 'always') limits.knowledge_redelivery_minutes = 0
  else if (windowError(window.text)) return null
  else limits.knowledge_redelivery_minutes = Number(window.text.trim())
  return limits
}

function sameLimits(a: ContextDeliveryLimits, b: ContextDeliveryLimits): boolean {
  return CHANNELS.every(({ key }) => a[key] === b[key])
    && a.knowledge_redelivery_minutes === b.knowledge_redelivery_minutes
}

const MODES: readonly { mode: Mode; label: string }[] = [
  { mode: 'none', label: 'No limit' },
  { mode: 'limit', label: 'Limit' },
  { mode: 'off', label: 'Off' },
]

function hint(spec: ChannelSpec, mode: Mode, text: string): string {
  if (mode === 'none') {
    return spec.ceiling === null
      ? `No limit: ${spec.unbounded}.`
      : `No limit: up to ${formatChars(spec.ceiling)} characters, this channel's own maximum.`
  }
  if (mode === 'off') return `Off: ${spec.off}`
  if (limitError(text)) return ''
  const amount = formatChars(Number(text.trim()))
  if (spec.key === 'session_total') return `Up to ${amount} characters for the whole conversation.`
  if (spec.key === 'file_knowledge') return `Up to ${amount} characters per file, titles included.`
  return `Up to ${amount} characters. A rule arrives whole or not at all.`
}

function ChannelRow({
  spec,
  entry,
  editable,
  onChange,
}: Readonly<{
  spec: ChannelSpec
  entry: { mode: Mode; text: string }
  editable: boolean
  onChange: (next: { mode: Mode; text: string }) => void
}>) {
  const titleId = useId()
  const error = entry.mode === 'limit' ? limitError(entry.text) : null
  return (
    <div className="grid grid-cols-1 gap-3 py-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-6">
      <div className="min-w-0 space-y-1">
        <p id={titleId} className="text-sm font-medium">{spec.title}</p>
        <p className="text-sm text-muted-foreground">{spec.what}</p>
        {!error && (
          <p className="text-xs text-muted-foreground" data-testid={`hint-${spec.key}`}>
            {hint(spec, entry.mode, entry.text)}
          </p>
        )}
      </div>
      <div className="flex flex-col gap-2 sm:items-end">
        <div
          role="radiogroup"
          aria-labelledby={titleId}
          className="inline-flex w-fit max-w-full flex-wrap rounded-md border bg-muted/40 p-0.5"
        >
          {MODES.map(({ mode, label }) => (
            <button
              key={mode}
              type="button"
              role="radio"
              aria-checked={entry.mode === mode}
              disabled={!editable}
              onClick={() => onChange({ ...entry, mode })}
              className={cn(
                'rounded px-3 py-1 text-xs font-medium transition-colors',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                'disabled:cursor-not-allowed',
                entry.mode === mode
                  ? 'bg-background text-foreground shadow-sm'
                  : 'text-muted-foreground hover:text-foreground disabled:hover:text-muted-foreground',
              )}
            >
              {label}
            </button>
          ))}
        </div>
        {entry.mode === 'limit' && (
          <div className="flex flex-col gap-1.5 sm:items-end">
            <div className="flex items-center gap-2">
              <Input
                aria-label={`${spec.title}, characters`}
                aria-invalid={Boolean(error)}
                inputMode="numeric"
                disabled={!editable}
                value={entry.text}
                onChange={(e) => onChange({ ...entry, text: e.target.value })}
                className="h-8 w-28 text-right tabular-nums"
              />
              <span className="text-xs text-muted-foreground">characters</span>
            </div>
            {editable && (
              <div className="flex flex-wrap gap-1 sm:justify-end">
                {spec.presets.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    onClick={() => onChange({ ...entry, text: String(preset) })}
                    className={cn(
                      'rounded border px-2 py-0.5 text-xs tabular-nums text-muted-foreground',
                      'hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                      entry.text.trim() === String(preset) && 'border-foreground/40 text-foreground',
                    )}
                  >
                    {formatChars(preset)}
                  </button>
                ))}
              </div>
            )}
            {error && <p className="text-xs text-destructive" role="alert">{error}</p>}
          </div>
        )}
      </div>
    </div>
  )
}

const WINDOW_MODES: readonly { mode: WindowMode; label: string }[] = [
  { mode: 'installation', label: 'Installation' },
  { mode: 'minutes', label: 'Minutes' },
  { mode: 'always', label: 'Every time' },
]

function windowHint(entry: WindowDraft): string {
  if (entry.mode === 'installation') {
    return `The installation's window: ${DEFAULT_REDELIVERY_WINDOW_MINUTES} minutes unless your administrator changed it.`
  }
  if (entry.mode === 'always') {
    return 'Every entry arrives in full each time it applies, even one handed over a minute ago.'
  }
  if (windowError(entry.text)) return ''
  const minutes = Number(entry.text.trim())
  return `Not sent again in full for ${formatChars(minutes)} minutes after it arrived. An edit to it reaches the agent when that time is up.`
}

/** The redelivery window (ADR-157): minutes, not characters, so it is its own row. */
function WindowRow({
  entry,
  editable,
  onChange,
}: Readonly<{
  entry: WindowDraft
  editable: boolean
  onChange: (next: WindowDraft) => void
}>) {
  const titleId = useId()
  const error = entry.mode === 'minutes' ? windowError(entry.text) : null
  return (
    <div className="grid grid-cols-1 gap-3 py-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:gap-6">
      <div className="min-w-0 space-y-1">
        <p id={titleId} className="text-sm font-medium">{WINDOW.title}</p>
        <p className="text-sm text-muted-foreground">{WINDOW.what}</p>
        {!error && (
          <p className="text-xs text-muted-foreground" data-testid={`hint-${WINDOW.key}`}>
            {windowHint(entry)}
          </p>
        )}
      </div>
      <div className="flex flex-col gap-2 sm:items-end">
        <div
          role="radiogroup"
          aria-labelledby={titleId}
          className="inline-flex w-fit max-w-full flex-wrap rounded-md border bg-muted/40 p-0.5"
        >
          {WINDOW_MODES.map(({ mode, label }) => (
            <button
              key={mode}
              type="button"
              role="radio"
              aria-checked={entry.mode === mode}
              disabled={!editable}
              onClick={() => onChange({ ...entry, mode })}
              className={cn(
                'rounded px-3 py-1 text-xs font-medium transition-colors',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                'disabled:cursor-not-allowed',
                entry.mode === mode
                  ? 'bg-background text-foreground shadow-sm'
                  : 'text-muted-foreground hover:text-foreground disabled:hover:text-muted-foreground',
              )}
            >
              {label}
            </button>
          ))}
        </div>
        {entry.mode === 'minutes' && (
          <div className="flex flex-col gap-1.5 sm:items-end">
            <div className="flex items-center gap-2">
              <Input
                aria-label={`${WINDOW.title}, minutes`}
                aria-invalid={Boolean(error)}
                inputMode="numeric"
                disabled={!editable}
                value={entry.text}
                onChange={(e) => onChange({ ...entry, text: e.target.value })}
                className="h-8 w-28 text-right tabular-nums"
              />
              <span className="text-xs text-muted-foreground">minutes</span>
            </div>
            {editable && (
              <div className="flex flex-wrap gap-1 sm:justify-end">
                {WINDOW.presets.map((preset) => (
                  <button
                    key={preset}
                    type="button"
                    onClick={() => onChange({ ...entry, text: String(preset) })}
                    className={cn(
                      'rounded border px-2 py-0.5 text-xs tabular-nums text-muted-foreground',
                      'hover:text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
                      entry.text.trim() === String(preset) && 'border-foreground/40 text-foreground',
                    )}
                  >
                    {preset} min
                  </button>
                ))}
              </div>
            )}
            {error && <p className="text-xs text-destructive" role="alert">{error}</p>}
          </div>
        )}
      </div>
    </div>
  )
}

function Figure({ label, value }: Readonly<{ label: string; value: number | null }>) {
  let shown = 'No cap'
  if (value === 0) shown = 'Nothing'
  else if (value !== null) shown = `up to ${formatChars(value)}`
  return (
    <div className="min-w-0 bg-card px-3 py-2.5">
      <p className="text-xs text-muted-foreground">{label}</p>
      <p className="truncate text-base font-semibold tabular-nums">{shown}</p>
    </div>
  )
}

/**
 * One person's context-delivery settings, read or edited: five limits in characters (ADR-149) and
 * the knowledge redelivery window in minutes (ADR-157).
 *
 * The draft lives here and is thrown away only by the person (Discard) or by a new value from the
 * server — never by a failed save: text a person typed stays until the server has taken it.
 * Callers remount it with `key` when the value belongs to someone else (another user's page).
 */
export function ContextDeliveryForm({
  value,
  editable,
  saving,
  onSave,
  readOnlyNote,
}: Readonly<{
  value: ContextDeliveryLimits
  editable: boolean
  saving: boolean
  onSave: (next: ContextDeliveryLimits) => void
  readOnlyNote?: ReactNode
}>) {
  const [draft, setDraft] = useState<Draft>(() => toDraft(value))
  const [windowDraft, setWindowDraft] = useState<WindowDraft>(() => toWindowDraft(value))
  const next = toLimits(draft, windowDraft)
  const dirty = next === null || !sameLimits(next, value)
  const figures = worstCase(next ?? value)

  return (
    <div className="space-y-4">
      <div>
        <div
          className="grid grid-cols-1 gap-px overflow-hidden rounded-md border bg-border sm:grid-cols-3"
          data-testid="context-delivery-worst-case"
        >
          <Figure label="Each prompt" value={figures.prompt} />
          <Figure label="Each file an agent opens" value={figures.fileRead} />
          <Figure label="Whole conversation" value={figures.session} />
        </div>
        <p className="mt-1.5 text-xs text-muted-foreground">
          The most these channels can add on their own, in characters. Short notices from other
          hooks, and what an agent asks for with its tools, are not counted.
        </p>
      </div>

      <div className="divide-y">
        {CHANNELS.map((spec) => (
          <ChannelRow
            key={spec.key}
            spec={spec}
            entry={draft[spec.key]}
            editable={editable}
            onChange={(entry) => setDraft((d) => ({ ...d, [spec.key]: entry }))}
          />
        ))}
        <WindowRow entry={windowDraft} editable={editable} onChange={setWindowDraft} />
      </div>

      {editable ? (
        <div className="flex flex-wrap items-center gap-3 border-t pt-4">
          <Button
            onClick={() => next && onSave(next)}
            disabled={!dirty || next === null || saving}
          >
            {saving ? 'Saving…' : 'Save limits'}
          </Button>
          {dirty && (
            <Button
              variant="ghost"
              onClick={() => {
                setDraft(toDraft(value))
                setWindowDraft(toWindowDraft(value))
              }}
              disabled={saving}
            >
              Discard changes
            </Button>
          )}
          <p className="text-xs text-muted-foreground">
            Running sessions pick up saved limits within a minute.
          </p>
        </div>
      ) : (
        readOnlyNote
      )}
    </div>
  )
}
