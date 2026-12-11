import type { ReactNode } from 'react'
import { Gauge } from 'lucide-react'
import { toast } from 'sonner'
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { LoadingSpinner } from '@/components/common/LoadingSpinner'
import { extractApiError } from '@/lib/api-errors'
import type { ContextDeliveryLimits } from '@/types/api'
import { ContextDeliveryForm } from './ContextDeliveryForm'
import { CHANNELS } from '../lib/context-delivery'

/** A stable key for one stored value: the form starts over only when the server's value moves. */
function serialize(limits: ContextDeliveryLimits): string {
  return CHANNELS.map(({ key }) => `${key}=${limits[key] ?? ''}`).join('&')
}

interface SaveMutation {
  mutate: (
    limits: ContextDeliveryLimits,
    options: { onSuccess: () => void; onError: (err: unknown) => void },
  ) => void
  isPending: boolean
}

/**
 * The "Context delivery" card (ADR-149) — one person's limits, on their own Profile or on their
 * page in Users & Access. The caller brings the reading and the saving; this owns the words.
 */
export function ContextDeliveryCard({
  description,
  limits,
  isLoading,
  loadError,
  editable,
  save,
  readOnlyNote,
}: Readonly<{
  description: ReactNode
  limits: ContextDeliveryLimits | undefined
  isLoading: boolean
  loadError: unknown
  editable: boolean
  save: SaveMutation
  readOnlyNote: ReactNode
}>) {
  let body: ReactNode
  if (isLoading) {
    body = (
      <div className="flex justify-center py-6">
        <LoadingSpinner />
      </div>
    )
  } else if (loadError || !limits) {
    body = (
      <p className="text-sm text-destructive" data-testid="context-delivery-error">
        {extractApiError(loadError, 'The limits could not be loaded')}
      </p>
    )
  } else {
    body = (
      <ContextDeliveryForm
        key={serialize(limits)}
        value={limits}
        editable={editable}
        saving={save.isPending}
        onSave={(next) =>
          save.mutate(next, {
            onSuccess: () => toast.success('Limits saved'),
            onError: (err) => toast.error(extractApiError(err, 'The limits were not saved')),
          })
        }
        readOnlyNote={readOnlyNote}
      />
    )
  }

  return (
    <Card data-testid="context-delivery-card">
      <CardHeader>
        <div className="flex items-start gap-2">
          <Gauge className="mt-0.5 h-5 w-5 shrink-0 text-muted-foreground" aria-hidden="true" />
          <div>
            <CardTitle className="text-lg">Context delivery</CardTitle>
            <CardDescription className="max-w-3xl">{description}</CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  )
}
