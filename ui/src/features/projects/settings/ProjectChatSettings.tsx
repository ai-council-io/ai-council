import { useId, useState } from 'react'
import { MessagesSquare } from 'lucide-react'
import { toast } from 'sonner'
import { GrantName } from '@/components/common/PermissionNote'
import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { grantLabel } from '@/features/admin/roles/catalog'
import { Notice } from '@/features/review/components/Notice'
import { extractApiError } from '@/lib/api-errors'
import { cn } from '@/lib/utils'
import type { Project } from '@/types/api'
import {
  useChatSettings,
  useSaveChatModel,
  type ChatSettings,
} from './api/use-chat-settings'
import { useProjectSettingsContext } from './use-settings-context'

/** Settings > AI chat: the route element. */
export default function ProjectChatSettings() {
  const { project, canManage } = useProjectSettingsContext()
  return <ChatSettingsSection project={project} mayChange={canManage} />
}

/**
 * Which model answers this project's AI chat.
 *
 * The choices are the HOST's: the bridge offers what `claude` CLI's own settings name,
 * and the page draws what the server offers — it holds no list of its own. A project
 * that never chose runs the installation's default (the first model offered).
 *
 * A stored value the installation no longer offers refuses the chat until another is
 * chosen, so the page says that rather than drawing the stale value as healthy — the
 * same rule the reviewer setting follows (ADR-165).
 */
export function ChatSettingsSection({
  project,
  mayChange,
}: Readonly<{ project: Pick<Project, 'id' | 'owner_id'>; mayChange: boolean }>) {
  const read = useChatSettings(project.id)

  let body
  if (read.isPending) {
    body = <p className="text-sm text-muted-foreground">Reading the models…</p>
  } else if (read.isError) {
    // Never an empty form: a form with nothing selected reads as "no model", and a
    // Save from it would overwrite a choice the page never saw. The bridge runs on the
    // host, so an unreachable server is also a real refusal here.
    body = (
      <p className="text-sm text-destructive">
        {extractApiError(read.error, 'Could not read this project’s chat model')}
      </p>
    )
  } else {
    body = (
      <ChatModelForm
        // A saved answer replaces the stored state, and the form starts over from it.
        key={read.data.model}
        projectId={project.id}
        stored={read.data}
        mayChange={mayChange}
      />
    )
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle className="flex items-center gap-2 text-base">
          <MessagesSquare className="h-4 w-4" />
          AI chat
        </CardTitle>
        <CardDescription>
          The model that answers this project’s AI chat. The list is what this
          installation’s Claude Code configuration names.
        </CardDescription>
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  )
}

function ChatModelForm({
  projectId,
  stored,
  mayChange,
}: Readonly<{ projectId: string; stored: ChatSettings; mayChange: boolean }>) {
  const modelLabel = useId()
  const [model, setModel] = useState(stored.model)
  // The server's sentence for a refused save. The choice stays where the person left it.
  const [refusal, setRefusal] = useState('')
  const save = useSaveChatModel(projectId)

  const storedModelOffered = stored.models.some((m) => m.id === stored.model)
  const changed = model !== stored.model
  const locked = !mayChange || save.isPending

  const submit = () => {
    setRefusal('')
    save.mutate(model, {
      onSuccess: () => toast.success('Chat model saved. The next message runs with it.'),
      onError: (err) => setRefusal(extractApiError(err, 'Could not save the chat model')),
    })
  }

  return (
    <div className="space-y-5">
      {stored.unusable_reason && (
        <Notice tone="caution">
          <p className="font-medium">
            AI chat of this project is refused until another model is chosen.
          </p>
          <p className="text-muted-foreground">{stored.unusable_reason}</p>
        </Notice>
      )}
      {!stored.chosen && (
        <p className="text-sm text-muted-foreground">
          This project has not chosen a model yet — the chat runs with the default marked
          below.
        </p>
      )}

      <div className="space-y-2">
        <p id={modelLabel} className="text-sm font-medium">
          Model
        </p>
        {!storedModelOffered && (
          <div className="flex flex-wrap items-baseline gap-x-3 rounded-md border border-dashed px-3 py-2">
            <span className="font-mono text-xs">{stored.model}</span>
            <span className="text-xs text-muted-foreground">No longer offered — choose another</span>
          </div>
        )}
        <div role="radiogroup" aria-labelledby={modelLabel} className="grid gap-2 sm:grid-cols-2">
          {stored.models.map((option) => (
            <label
              key={option.id}
              className={cn(
                'flex cursor-pointer items-center gap-3 rounded-md border px-3 py-2 transition-colors',
                'hover:bg-muted/30 has-[:checked]:border-foreground/40 has-[:checked]:bg-muted/40',
                'has-[:focus-visible]:ring-2 has-[:focus-visible]:ring-ring',
                'has-[:disabled]:cursor-not-allowed has-[:disabled]:hover:bg-transparent',
              )}
            >
              <input
                type="radio"
                name={`chat-model-${projectId}`}
                value={option.id}
                checked={model === option.id}
                onChange={() => {
                  setRefusal('')
                  setModel(option.id)
                }}
                disabled={locked}
                className="h-4 w-4 shrink-0 accent-foreground"
              />
              <span className="min-w-0 flex-1">
                <span className="block text-sm font-medium">{option.label}</span>
                <span className="block truncate font-mono text-xs text-muted-foreground">
                  {option.id}
                </span>
              </span>
              {option.is_default && (
                <span className="shrink-0 text-xs text-muted-foreground">Default</span>
              )}
            </label>
          ))}
        </div>
        <p className="text-xs text-muted-foreground">{stored.source}</p>
      </div>

      <div className="space-y-1 text-xs text-muted-foreground">
        <p>
          The choice applies to the next message — the chat reads it before every turn,
          so no restart is needed.
        </p>
        <p>
          A project that never chooses runs the installation default (the first model
          offered). A saved model this installation no longer offers refuses the chat
          and names the setting in the refusal.
        </p>
      </div>

      {mayChange ? (
        <div className="flex flex-wrap items-center gap-3">
          <Button
            variant="outline"
            onClick={submit}
            disabled={!changed || save.isPending}
          >
            {save.isPending ? 'Saving…' : 'Save model'}
          </Button>
          {refusal && (
            <p role="alert" className="text-sm text-destructive">
              {refusal}
            </p>
          )}
        </div>
      ) : (
        <p className="text-xs text-muted-foreground">
          Changing it needs{' '}
          <GrantName>{grantLabel('project_feature', 'settings', 'edit')}</GrantName>.
        </p>
      )}
    </div>
  )
}
