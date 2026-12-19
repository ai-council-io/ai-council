// What every forge row of Settings → Git Forges is built with: its index, its status glyph and its
// write-only credential fields. One set for every forge, so the rows read the same way, including
// the cards a UI extension adds (ADR-230). The connect redirect and the date the rows
// print live in `lib/forge-connection.ts`.
import { Loader2 } from 'lucide-react'

import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

export function SectionIndex({ num, label }: { num: string; label: string }) {
  return (
    <div className="flex items-baseline gap-3">
      <span className="font-mono text-xs text-muted-foreground/60 tracking-[0.2em]">{num}</span>
      <h2 className="text-xl font-semibold tracking-tight">{label}</h2>
    </div>
  )
}

export function StatusDot({ active }: { active: boolean }) {
  return (
    <span
      className={active ? 'text-emerald-500 dark:text-emerald-400' : 'text-muted-foreground/40'}
      aria-hidden="true"
    >
      ●
    </span>
  )
}

/** Health-aware status glyph: spinner while probing, amber when the token is
 *  expired/unreachable, emerald when live, muted when not connected. */
export function ForgeHealthDot({
  connected,
  checking,
  expired,
  unreachable,
}: {
  connected: boolean
  checking: boolean
  expired: boolean
  unreachable: boolean
}) {
  if (checking) {
    return <Loader2 className="h-3 w-3 animate-spin text-muted-foreground" aria-label="checking connection" />
  }
  if (expired || unreachable) {
    return (
      <span className="text-amber-500 dark:text-amber-400" aria-hidden="true">
        ●
      </span>
    )
  }
  return <StatusDot active={connected} />
}

/** What a forge row's connection probe found, as the header reads it. */
export interface ForgeHealth {
  connected: boolean
  checking: boolean
  expired: boolean
  unreachable: boolean
  message?: string
}

function healthWords(h: ForgeHealth, remedy: string): { text: string; tone: string } {
  if (h.checking) return { text: 'checking…', tone: 'text-muted-foreground' }
  if (h.expired) return { text: `expired · ${remedy}`, tone: 'text-amber-700 dark:text-amber-400' }
  if (h.unreachable) return { text: 'unreachable', tone: 'text-amber-700/80 dark:text-amber-400/80' }
  if (h.connected) return { text: 'connected', tone: 'text-foreground' }
  return { text: 'not connected', tone: 'text-muted-foreground' }
}

/** The glyph and the word for a row's connection, side by side in its header. `remedy` names what
 *  ends an expiry, in the words of the button beside it: reconnect through OAuth, or a new token. */
export function ForgeHealthStatus({ health, remedy = 'reconnect' }: { health: ForgeHealth; remedy?: string }) {
  const words = healthWords(health, remedy)
  return (
    <div className="space-y-1">
      <div className="flex items-center gap-2 text-xs font-mono uppercase tracking-[0.18em]">
        <ForgeHealthDot {...health} />
        <span className={words.tone}>{words.text}</span>
      </div>
      {health.message && <p className="max-w-sm text-xs text-muted-foreground">{health.message}</p>}
    </div>
  )
}

/** A credential field's label and its write-only status: configured, or not set. */
function FieldHead({ label, configured }: { label: string; configured: boolean }) {
  return (
    <div className="flex items-baseline justify-between gap-4">
      <Label className="font-mono text-[10px] uppercase tracking-[0.18em] text-muted-foreground/80">{label}</Label>
      <span
        className="flex items-center gap-2 font-mono text-[10px] uppercase tracking-[0.18em]"
        aria-label={`${label} status`}
      >
        <StatusDot active={configured} />
        <span className={configured ? 'text-foreground' : 'text-muted-foreground/60'}>
          {configured ? 'configured' : 'not set'}
        </span>
      </span>
    </div>
  )
}

interface FieldProps {
  label: string
  configured: boolean
  value: string
  onChange: (v: string) => void
  placeholder?: string
  disabled?: boolean
}

// A single controlled field (label + write-only status badge + input). The fields of one form
// save TOGETHER (the PUT body needs them all), so state and the save action live in the form.
export function CredField({ label, configured, value, onChange, placeholder, disabled }: FieldProps) {
  return (
    <div className="grid gap-2.5">
      <FieldHead label={label} configured={configured} />
      <Input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        autoComplete="off"
        spellCheck={false}
        type="text"
        disabled={disabled}
      />
    </div>
  )
}

/** A secret or a token: masked, and named `new-password` so the browser fills nothing into it
 *  (`ui/src/app/secret-fields.guard.test.ts`). */
export function SecretField({ label, configured, value, onChange, placeholder, disabled }: FieldProps) {
  return (
    <div className="grid gap-2.5">
      <FieldHead label={label} configured={configured} />
      <Input
        value={value}
        onChange={(e) => onChange(e.target.value)}
        placeholder={placeholder}
        type="password"
        autoComplete="new-password"
        spellCheck={false}
        disabled={disabled}
      />
    </div>
  )
}
