import { Monitor } from 'lucide-react'
import { toast } from 'sonner'

import { Card, CardContent, CardDescription, CardHeader, CardTitle } from '@/components/ui/card'
import { useMyMachines, useRemoveMachine, type HookMachine } from '@/features/machines/api/use-machines'
import { MachineList } from '@/features/machines/components/MachineList'
import { extractApiError } from '@/lib/api-errors'

/**
 * The computers Council's hooks were installed on with one's own keys (HK-D11), as each last
 * reported itself — the same rows System health shows the administrator, without the owner. A
 * removed computer comes back with its next report, so removing needs no confirmation.
 */
export function MyComputersSection({ canManage }: Readonly<{ canManage: boolean }>) {
  return (
    <Card>
      <CardHeader>
        <div className="flex items-center gap-2">
          <Monitor className="h-5 w-5 text-muted-foreground" />
          <div>
            <CardTitle className="text-lg">My computers</CardTitle>
            <CardDescription>
              Where AI Council&apos;s hooks are installed with your API keys, whether anything needs fixing, and what works in each agent
            </CardDescription>
          </div>
        </div>
      </CardHeader>
      <CardContent>
        <MyComputers canManage={canManage} />
      </CardContent>
    </Card>
  )
}

function MyComputers({ canManage }: Readonly<{ canManage: boolean }>) {
  const { data, isLoading, isError } = useMyMachines()
  const remove = useRemoveMachine()

  const onRemove = (machine: HookMachine) => {
    remove.mutate(machine.machine_id, {
      onSuccess: () => toast.success('Computer removed. It comes back with its next report.'),
      onError: (err) => toast.error(extractApiError(err, 'The computer could not be removed')),
    })
  }

  if (isLoading) return <p className="text-sm text-muted-foreground">Reading your computers…</p>
  if (isError || !data) {
    return (
      <p className="text-sm text-muted-foreground">
        Your computers could not be read just now — this says nothing about whether AI Council works on them.
      </p>
    )
  }
  return (
    <MachineList
      machines={data.machines}
      onRemove={canManage ? onRemove : undefined}
      removingId={remove.isPending ? remove.variables : undefined}
    />
  )
}
