import { useState } from 'react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Plus } from 'lucide-react'
import { KnowledgeForm, type KnowledgeFormValues } from './KnowledgeForm'
import type { KnowledgeCreateInput } from '@/types/api'
import type { SendResult } from '@/lib/send-result'

interface CreateKnowledgeDialogProps {
  // The server's word, never "the request left": the dialog closes and clears only on
  // `{ok: true}`, and a refusal (a diagram that will not parse, ADR-054) keeps the text where the
  // person left it, with the reason beside it.
  onSubmit: (data: KnowledgeCreateInput) => Promise<SendResult>
  isPending: boolean
}

const EMPTY: KnowledgeFormValues = {
  type: 'note',
  title: '',
  content: '',
  format: 'markdown',
  tags: [],
  affected_patterns: [],
}

export function CreateKnowledgeDialog({ onSubmit, isPending }: CreateKnowledgeDialogProps) {
  const [open, setOpen] = useState(false)
  const [values, setValues] = useState<KnowledgeFormValues>(EMPTY)
  const [isValid, setIsValid] = useState(false)
  const [formKey, setFormKey] = useState(0)
  const [refusal, setRefusal] = useState<string | null>(null)

  const handleSubmit = async () => {
    setRefusal(null)
    const result = await onSubmit(values)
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
      <DialogContent className="max-w-2xl">
        <DialogHeader>
          <DialogTitle>Create Knowledge Entry</DialogTitle>
        </DialogHeader>

        <KnowledgeForm
          key={formKey}
          mode="create"
          idPrefix="create"
          onChange={(next, valid) => {
            setValues(next)
            setIsValid(valid)
          }}
        />

        {refusal && (
          <p role="alert" className="text-sm text-destructive whitespace-pre-wrap">
            {refusal}
          </p>
        )}

        <DialogFooter>
          <Button variant="outline" onClick={() => handleOpenChange(false)}>
            Cancel
          </Button>
          <Button onClick={() => void handleSubmit()} disabled={!isValid || isPending}>
            {isPending ? 'Creating...' : 'Create'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
