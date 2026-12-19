import { useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Plus } from 'lucide-react'
import { ConventionForm, type ConventionFormValues } from './ConventionForm'
import { parseGlobs } from '../lib/path-globs'
import { parseBindingConditions } from '../lib/binding-conditions'
import type { ConventionCreateInput } from '../api/use-conventions'
import type { SendResult } from '@/lib/send-result'

interface CreateConventionDialogProps {
  // The server's word, never "the request left": the dialog closes and clears only on
  // `{ok: true}`, and a refusal (ADR-141 — the name is already a rule here) keeps the text where
  // the person left it, with the reason beside it.
  onSubmit: (data: ConventionCreateInput) => Promise<SendResult>
  isPending: boolean
}

const EMPTY: ConventionFormValues = {
  name: '',
  description: '',
  severity: 'should',
  category: 'architecture',
  scope: 'entity',
  audience: 'authoring',
  bindingJson: '',
  pathGlobsText: '',
}

export function CreateConventionDialog({ onSubmit, isPending }: CreateConventionDialogProps) {
  const [open, setOpen] = useState(false)
  const [values, setValues] = useState<ConventionFormValues>(EMPTY)
  const [isValid, setIsValid] = useState(false)
  const [formKey, setFormKey] = useState(0)
  const [refusal, setRefusal] = useState<string | null>(null)

  const handleSubmit = async () => {
    const data: ConventionCreateInput = {
      name: values.name,
      description: values.description,
      severity: values.severity,
      category: values.category,
      scope: values.scope,
      audience: values.audience,
      // The server accepts binding conditions only for entity scope (ADR-140).
      binding_conditions:
        values.scope === 'entity' ? parseBindingConditions(values.bindingJson) : null,
      path_globs: values.scope === 'path' ? parseGlobs(values.pathGlobsText) : [],
    }
    setRefusal(null)
    const result = await onSubmit(data)
    if (!result.ok) {
      // The form is keyed by `formKey` and keeps its own text: leaving the key alone and the
      // dialog open is what keeps the person's words.
      setRefusal(result.reason)
      return
    }
    setOpen(false)
    setValues(EMPTY)
    setFormKey((k) => k + 1)
  }

  const handleOpenChange = (next: boolean) => {
    setOpen(next)
    if (!next) {
      setValues(EMPTY)
      setRefusal(null)
      setFormKey((k) => k + 1)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>
        <Button size="sm">
          <Plus className="h-4 w-4 mr-1" />
          Create
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-lg">
        <DialogHeader>
          <DialogTitle>Create Convention</DialogTitle>
          <DialogDescription className="sr-only">Entity scope requires binding conditions. Use Project or Path scope to apply the convention more broadly.</DialogDescription>
        </DialogHeader>
        <ConventionForm
          key={formKey}
          idPrefix="create"
          onChange={(next, valid) => {
            setValues(next)
            setIsValid(valid)
          }}
        />

        {refusal && (
          <p role="alert" className="text-sm text-destructive">
            {refusal}
          </p>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)}>Cancel</Button>
          <Button onClick={() => void handleSubmit()} disabled={!isValid || isPending}>
            {isPending ? 'Creating...' : 'Create'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
