import { useNavigate } from 'react-router'
import { NewTaskDialog } from './NewTaskDialog'

/**
 * Route wrapper for /workspace/new-task.
 *
 * Renders the NewTaskDialog with `open=true` and treats dialog-close
 * as "user backed out" → navigate back to the workspace hub. Same
 * pattern shadcn typically uses when a modal lives at its own URL
 * rather than as part of an outer surface — keeps the URL deep-linkable
 * (e.g. for the Cmd+K "new task" affordance).
 *
 * The route is reachable only from inside /workspace (sidebar link +
 * Cmd+K palette), so backing out must land on /workspace — the same
 * destination TaskDetailPage/TileBar use when leaving a sub-route.
 * Sending the user to / (dashboard) would eject them out of the
 * workspace entirely, which reads as "cancel threw me to the home
 * screen".
 */
export default function NewTaskPage() {
  const navigate = useNavigate()
  return (
    <NewTaskDialog
      open
      onOpenChange={(next) => {
        if (!next) navigate('/workspace', { replace: true })
      }}
    />
  )
}
