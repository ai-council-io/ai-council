import { useEffect, useState } from 'react'
import { toast } from 'sonner'
import { Check, UserPlus } from 'lucide-react'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { SearchInput } from '@/components/common/SearchInput'
import { Label } from '@/components/ui/label'
import { Badge } from '@/components/ui/badge'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { cn } from '@/lib/utils'
import {
  useAddMember,
  useUserSearch,
  type UserSearchResult,
} from '@/features/companies/api/use-company-members'
import { useRoles } from '@/features/admin/roles/api/use-roles'
import { extractApiError } from '@/lib/api-errors'

type Mode = 'existing' | 'new'

/**
 * The single "Add user" flow for a company: pick an existing account (any
 * company, by email/name) or create a brand-new one, then optionally grant
 * roles and Manager — all in one submit. Backs the resolve-or-create endpoint.
 */
export function AddUserDialog({
  companyId,
  canAppointManager,
}: Readonly<{ companyId: string; canAppointManager: boolean }>) {
  const add = useAddMember(companyId)
  const { data: rolesData } = useRoles(companyId)
  const roles = rolesData?.roles ?? []

  const [open, setOpen] = useState(false)
  const [mode, setMode] = useState<Mode>('existing')

  // "Existing" mode: debounced search + selected candidate.
  const [term, setTerm] = useState('')
  const [debounced, setDebounced] = useState('')
  const [picked, setPicked] = useState<UserSearchResult | null>(null)
  useEffect(() => {
    const t = setTimeout(() => setDebounced(term), 250)
    return () => clearTimeout(t)
  }, [term])
  const { data: candidates } = useUserSearch(companyId, debounced, open && mode === 'existing')

  // "New" mode fields.
  const [email, setEmail] = useState('')
  const [name, setName] = useState('')
  const [password, setPassword] = useState('')

  // Shared: roles + manager.
  const [roleIds, setRoleIds] = useState<string[]>([])
  const [isManager, setIsManager] = useState(false)

  const reset = () => {
    setMode('existing'); setTerm(''); setDebounced(''); setPicked(null)
    setEmail(''); setName(''); setPassword('')
    setRoleIds([]); setIsManager(false)
  }

  const toggleRole = (id: string) =>
    setRoleIds((prev) => (prev.includes(id) ? prev.filter((r) => r !== id) : [...prev, id]))

  const canSubmit =
    !add.isPending &&
    (mode === 'existing'
      ? Boolean(picked)
      : Boolean(email.trim()) && password.length >= 8)

  const submit = () => {
    const payload =
      mode === 'existing'
        ? { email: picked!.email }
        : { email: email.trim(), name: name.trim() || undefined, password }
    add.mutate(
      { ...payload, is_company_manager: canAppointManager && isManager, role_ids: roleIds },
      {
        onSuccess: () => {
          toast.success(
            mode === 'existing'
              ? `Added ${picked!.email} to the company`
              : `Created ${email.trim()} in the company`,
          )
          setOpen(false)
          reset()
        },
        onError: (err) => toast.error(extractApiError(err, 'Failed to add user')),
      },
    )
  }

  return (
    <Dialog open={open} onOpenChange={(v) => { setOpen(v); if (!v) reset() }}>
      <DialogTrigger asChild>
        <Button size="sm" disabled={!companyId}>
          <UserPlus className="mr-1.5 h-4 w-4" />
          Add user
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-md">
        <DialogHeader>
          <DialogTitle>Add user to company</DialogTitle>
          <DialogDescription>
            Pick an existing account or create a new one, then grant roles.
          </DialogDescription>
        </DialogHeader>

        {/* Mode toggle */}
        <div className="flex gap-2">
          <Button
            type="button" size="sm"
            variant={mode === 'existing' ? 'default' : 'outline'}
            onClick={() => setMode('existing')}
          >
            Existing user
          </Button>
          <Button
            type="button" size="sm"
            variant={mode === 'new' ? 'default' : 'outline'}
            onClick={() => setMode('new')}
          >
            New user
          </Button>
        </div>

        <div className="space-y-3 py-1">
          {mode === 'existing' ? (
            <div className="space-y-1.5">
              <Label htmlFor="user-search">Find user</Label>
              <SearchInput
                id="user-search"
                value={term}
                onValueChange={(next) => { setTerm(next); setPicked(null) }}
                placeholder="Search by email or name…"
                autoFocus
              />
              {/* Compact fixed height (scrollable): stable while typing AND sized
                  to match the New-user form so switching modes doesn't jump. */}
              <div className="h-[138px] overflow-y-auto rounded-md border">
                {(candidates ?? []).length === 0 ? (
                  <p className="px-3 py-3 text-center text-xs text-muted-foreground">
                    No matches.
                  </p>
                ) : (
                  (candidates ?? []).map((c) => (
                    <button
                      key={c.id}
                      type="button"
                      onClick={() => setPicked(c)}
                      className={cn(
                        'flex w-full items-center gap-2 px-3 py-2 text-left text-sm hover:bg-muted',
                        picked?.id === c.id && 'bg-muted',
                      )}
                    >
                      <span className="flex-1 truncate">
                        <span className="font-medium">{c.email}</span>
                        {c.name && (
                          <span className="ml-1.5 text-muted-foreground">{c.name}</span>
                        )}
                      </span>
                      {picked?.id === c.id && <Check className="h-4 w-4 shrink-0" />}
                    </button>
                  ))
                )}
              </div>
            </div>
          ) : (
            <>
              <div className="space-y-1.5">
                <Label htmlFor="new-email">Email</Label>
                <Input
                  id="new-email" type="email" value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="user@example.com" autoFocus
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="new-name">Name</Label>
                <Input
                  id="new-name" value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder="Full name (optional)"
                />
              </div>
              <div className="space-y-1.5">
                <Label htmlFor="new-password">Password</Label>
                <Input
                  id="new-password" type="password" autoComplete="new-password" value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  placeholder="Min 8 characters"
                />
                {password.length > 0 && password.length < 8 && (
                  <p className="text-xs text-destructive">Must be at least 8 characters</p>
                )}
              </div>
            </>
          )}

          {/* Roles */}
          {roles.length > 0 && (
            <div className="space-y-1.5">
              <Label>Roles</Label>
              <div className="flex flex-wrap gap-1.5">
                {roles.map((r) => {
                  const on = roleIds.includes(r.id)
                  return (
                    <button key={r.id} type="button" onClick={() => toggleRole(r.id)}>
                      <Badge variant={on ? 'default' : 'outline'} className="cursor-pointer gap-1">
                        {on && <Check className="h-3 w-3" />}
                        {r.name}
                      </Badge>
                    </button>
                  )
                })}
              </div>
            </div>
          )}

          {/* Manager — only a manager appoints one (ADR-120); the gateway refuses the rest. */}
          {canAppointManager && (
          <div className="flex items-center justify-between rounded-md border px-3 py-2">
            <div>
              <Label className="text-sm">Company Manager</Label>
              <p className="text-xs text-muted-foreground">Full control within this company.</p>
            </div>
            <Button
              type="button" size="sm"
              variant={isManager ? 'default' : 'outline'}
              onClick={() => setIsManager((v) => !v)}
            >
              {isManager ? 'Manager' : 'Member'}
            </Button>
          </div>
          )}
        </div>

        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
          <Button onClick={submit} disabled={!canSubmit}>
            {add.isPending ? 'Adding…' : 'Add user'}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
