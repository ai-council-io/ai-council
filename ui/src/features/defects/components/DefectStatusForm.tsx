import { useState } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import { useMoveDefect } from '../api/use-defects'
import { NEXT_STATUS, changeRefusal, type DefectRow, type Status } from '../lib/defect-register'
import { STATUS_WORD, statusPhrase } from '../lib/status-word'

const EVIDENCE_LABEL: Partial<Record<Status, string>> = {
  fixed: 'What changed, and what proves it',
  duplicate: 'The entry this one duplicates',
}

const EVIDENCE_HINT: Partial<Record<Status, string>> = {
  fixed: 'A test seen red on the old code and green on the new, or a live run. Not a commit.',
  duplicate: 'Its FQN or short id.',
}

interface FormProps {
  projectId: string
  branch: string
  row: DefectRow
}

/**
 * Change one defect's status from its panel (DF-8.2), by the rules `update_defect` follows: a closed defect
 * only reopens, "fixed" and "duplicate" need evidence, "won't fix" needs a reason. The reason and the evidence
 * go into the entry's body under a dated heading; the title never changes. The panel mounts it per defect and
 * status, so what was typed for one defect never shows under another, and a saved change starts a fresh form.
 */
export function DefectStatusForm(props: Readonly<FormProps>) {
  const form = useStatusForm(props)
  return (
    <div className="space-y-3" data-testid="defect-status-form">
      <h3 className="text-sm font-medium">Change the status</h3>
      <p className="text-xs text-muted-foreground">It is {statusPhrase(props.row.statusLabel)} now.</p>
      <StatusChoice choices={NEXT_STATUS[props.row.status]} value={form.change.status} onChange={form.setStatus} />
      <StatusFields form={form} />
      {form.move.isError && (
        <p role="alert" className="text-sm text-destructive wrap-anywhere" data-testid="defect-move-error">
          {extractApiError(form.move.error, 'The status was not changed.')}
        </p>
      )}
      <Button size="sm" onClick={form.save} disabled={!!form.refusal || form.move.isPending} title={form.refusal || undefined}>
        {form.move.isPending ? 'Saving…' : `Mark ${STATUS_WORD[form.change.status].toLowerCase()}`}
      </Button>
    </div>
  )
}

function useStatusForm({ projectId, branch, row }: FormProps) {
  const [status, setStatus] = useState<Status>(NEXT_STATUS[row.status][0])
  const [note, setNote] = useState('')
  const [evidence, setEvidence] = useState('')
  const move = useMoveDefect(projectId, branch)
  const change = { status, note, evidence }
  const save = () =>
    move.mutate(
      { fqn: row.fqn, change },
      { onSuccess: () => toast.success(`${row.id}: ${statusPhrase(row.statusLabel)} → ${statusPhrase(status)}`) },
    )
  return { change, setStatus, setNote, setEvidence, move, save, refusal: changeRefusal(row, change) }
}

function StatusFields({ form }: Readonly<{ form: ReturnType<typeof useStatusForm> }>) {
  const { status, note, evidence } = form.change
  return (
    <>
      <div className="grid min-w-0 gap-1.5">
        <Label htmlFor="defect-note">{status === 'wontfix' ? 'Why it will not be fixed' : 'Note (optional)'}</Label>
        <Textarea id="defect-note" rows={2} value={note} onChange={(e) => form.setNote(e.target.value)} />
      </div>
      {EVIDENCE_LABEL[status] && (
        <div className="grid min-w-0 gap-1.5">
          <Label htmlFor="defect-evidence">{EVIDENCE_LABEL[status]}</Label>
          <Textarea id="defect-evidence" rows={3} value={evidence} onChange={(e) => form.setEvidence(e.target.value)} />
          <p className="text-xs text-muted-foreground">{EVIDENCE_HINT[status]}</p>
        </div>
      )}
    </>
  )
}

interface ChoiceProps {
  choices: readonly Status[]
  value: Status
  onChange: (s: Status) => void
}

function StatusChoice({ choices, value, onChange }: Readonly<ChoiceProps>) {
  return (
    <div className="flex flex-wrap gap-1.5" role="radiogroup" aria-label="New status">
      {choices.map((s) => (
        <button
          key={s}
          type="button"
          role="radio"
          aria-checked={value === s}
          onClick={() => onChange(s)}
          className={cn(
            'rounded-md border px-2.5 py-1 text-sm transition-colors',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring',
            value === s ? 'border-foreground/40 bg-muted font-medium' : 'hover:bg-muted/50',
          )}
        >
          {STATUS_WORD[s]}
        </button>
      ))}
    </div>
  )
}
