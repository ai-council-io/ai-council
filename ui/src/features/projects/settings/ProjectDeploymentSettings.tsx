import { useEffect, useState } from 'react'
import { FileKey, KeyRound, Loader2, Plus, Trash2 } from 'lucide-react'
import { toast } from 'sonner'

import { Button } from '@/components/ui/button'
import {
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
} from '@/components/ui/card'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import {
  CHECK_COMMANDS_EVIDENCE_KEY,
  CHECK_COMMANDS_KEY,
  useDeleteDeploymentSecret,
  useDeploymentSecrets,
  useSaveCheckCommands,
  useSaveDeploymentManifest,
  useUpsertDeploymentSecret,
  type DeploymentSecret,
} from './api/use-deployment'
import { useProjectSettingsContext } from './use-settings-context'

/**
 * What a new teammate is handed on day one — recorded once, given to every task.
 *
 * A worker in a fresh clone cannot run the project, because the things every
 * developer receives out of band are by definition absent from the repository.
 * Faced with that, it reverse-engineers the environment and, when it cannot,
 * fakes the verification instead. This screen is where that gap is closed.
 *
 * Values are write-only here. The list endpoint returns metadata and nothing
 * else, so the screen can show what is stored and where it lands but never its
 * content — a licence key rendered back into a page is precisely the leak the
 * design avoids.
 */
export default function ProjectDeploymentSettings() {
  const { project, canManage } = useProjectSettingsContext()
  const secretsQuery = useDeploymentSecrets(project.id)
  const upsert = useUpsertDeploymentSecret(project.id)
  const remove = useDeleteDeploymentSecret(project.id)
  const saveManifest = useSaveDeploymentManifest(project.id)

  const storedManifest = String(
    (project.settings as Record<string, unknown> | undefined)
      ?.deployment_manifest ?? '',
  )
  // What the agent said it observed when it recorded the recipe. Read-only:
  // it is a record of what happened, not a field to fill in. A recipe read off
  // a compose file and one that actually brought the stack up look identical
  // here, and the difference is the whole reason to show this.
  const storedEvidence = String(
    (project.settings as Record<string, unknown> | undefined)
      ?.deployment_manifest_evidence ?? '',
  )
  const [manifest, setManifest] = useState(storedManifest)
  useEffect(() => { setManifest(storedManifest) }, [storedManifest])

  // The checks ride in the same settings blob, as a list of lines. One check per line is the
  // field's format rather than a parse of prose: each line is printed verbatim at the end of
  // every turn, to the agent and to whoever is watching the terminal.
  const saveChecks = useSaveCheckCommands(project.id)
  const settingsBlob = project.settings as Record<string, unknown> | undefined
  const storedChecksRaw = settingsBlob?.[CHECK_COMMANDS_KEY]
  const storedChecks = Array.isArray(storedChecksRaw)
    ? storedChecksRaw.map(String).join('\n')
    : String(storedChecksRaw ?? '')
  const storedChecksEvidence = String(settingsBlob?.[CHECK_COMMANDS_EVIDENCE_KEY] ?? '')
  const [checks, setChecks] = useState(storedChecks)
  useEffect(() => { setChecks(storedChecks) }, [storedChecks])
  const checkLines = checks.split('\n').map((line) => line.trim()).filter(Boolean)

  const secrets = secretsQuery.data?.secrets ?? []
  const files = secrets.filter((s) => s.kind === 'file')
  const variables = secrets.filter((s) => s.kind === 'variable')

  return (
    <>
      <Card>
        <CardHeader>
          <CardTitle>How to run this project</CardTitle>
          <CardDescription>
            Free text, read by the agent before it tries to start or verify
            anything. Commands, how to tell it came up, traps worth knowing.
            An agent that works out a better recipe records it here itself —
            but only after a run has actually proved it.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <Textarea
            value={manifest}
            onChange={(e) => setManifest(e.target.value)}
            disabled={!canManage}
            rows={10}
            placeholder={
              'docker compose -f infrastructure/docker-compose.yml up -d\n\n'
              + 'Ready when http://localhost/health answers 200 — usually ~40s.'
            }
            className="font-mono text-xs"
          />
          <Button
            size="sm"
            disabled={!canManage || manifest === storedManifest || saveManifest.isPending}
            onClick={() => {
              saveManifest.mutate(manifest, {
                onSuccess: () => toast.success('Deployment notes saved'),
                onError: (e) => toast.error(e.message),
              })
            }}
          >
            {saveManifest.isPending && <Loader2 className="mr-2 h-3 w-3 animate-spin" />}
            Save notes
          </Button>
          {storedManifest.trim() && (
            <p className="text-xs text-muted-foreground wrap-anywhere">
              <span className="font-medium">How this was established: </span>
              {storedEvidence.trim() || 'not stated by whoever recorded it.'}
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>How this project is checked</CardTitle>
          <CardDescription>
            One check per line. Every agent gets these at the end of a turn, and
            so do you, on screen — each line is printed exactly as written, so
            put the command in it. Leave this empty and the checklist falls back
            to the lint and test commands on the Quality commands page; with
            neither recorded it asks for the project&apos;s tests and linters
            without naming a command, because nothing is guessed from the build
            files — a command nobody ran is not knowledge. An agent that works
            the commands out and runs them records them here itself.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-3">
          <Textarea
            value={checks}
            onChange={(e) => setChecks(e.target.value)}
            disabled={!canManage}
            rows={5}
            placeholder={
              'the module tests pass — `./mvnw -pl core test`\n'
              + 'the build is clean — `./mvnw -q -DskipTests verify`'
            }
            className="font-mono text-xs"
          />
          <Button
            size="sm"
            disabled={!canManage || checks === storedChecks || saveChecks.isPending}
            onClick={() => {
              saveChecks.mutate(checkLines, {
                onSuccess: () => toast.success(
                  checkLines.length === 0
                    ? 'Checks cleared'
                    : `Saved ${checkLines.length} check${checkLines.length === 1 ? '' : 's'}`,
                ),
                onError: (e) => toast.error(e.message),
              })
            }}
          >
            {saveChecks.isPending && <Loader2 className="mr-2 h-3 w-3 animate-spin" />}
            Save checks
          </Button>
          {storedChecks.trim() && (
            <p className="text-xs text-muted-foreground wrap-anywhere">
              <span className="font-medium">How these were established: </span>
              {storedChecksEvidence.trim() || 'not stated by whoever recorded them.'}
            </p>
          )}
        </CardContent>
      </Card>

      <Card>
        <CardHeader>
          <CardTitle>Files and variables</CardTitle>
          <CardDescription>
            Placed into every task&apos;s workspace before the agent starts, so
            it never has to obtain them. Stored encrypted and never shown again —
            not here, and not to the agent.
          </CardDescription>
        </CardHeader>
        <CardContent className="space-y-6">
          <SecretGroup
            title="Files"
            icon={FileKey}
            empty="No files. A gitignored .env usually belongs here."
            items={files}
            canManage={canManage}
            onDelete={(name) =>
              remove.mutate({ kind: 'file', name }, {
                onError: (e) => toast.error(e.message),
              })
            }
          />
          <SecretGroup
            title="Variables"
            icon={KeyRound}
            empty="No variables. A licence key or an API token usually belongs here."
            items={variables}
            canManage={canManage}
            onDelete={(name) =>
              remove.mutate({ kind: 'variable', name }, {
                onError: (e) => toast.error(e.message),
              })
            }
          />
          {canManage && (
            <AddSecretForm
              pending={upsert.isPending}
              onAdd={(input) =>
                upsert.mutate(input, {
                  onSuccess: () => toast.success(`Saved ${input.name}`),
                  onError: (e) => toast.error(e.message),
                })
              }
            />
          )}
        </CardContent>
      </Card>
    </>
  )
}


function SecretGroup({
  title, icon: Icon, empty, items, canManage, onDelete,
}: {
  title: string
  icon: typeof FileKey
  empty: string
  items: DeploymentSecret[]
  canManage: boolean
  onDelete: (name: string) => void
}) {
  return (
    <div className="space-y-2">
      <div className="flex items-center gap-2 text-sm font-medium">
        <Icon className="h-4 w-4 text-muted-foreground" />
        {title}
      </div>
      {items.length === 0 ? (
        <p className="text-sm text-muted-foreground">{empty}</p>
      ) : (
        <ul className="divide-y divide-border/60 rounded-sm border border-border/60">
          {items.map((s) => (
            <li key={`${s.kind}:${s.name}`} className="flex items-start gap-3 p-3">
              <div className="min-w-0 flex-1 space-y-1">
                <p className="font-mono text-sm wrap-anywhere">{s.name}</p>
                {s.kind === 'file' && (
                  <p className="text-xs text-muted-foreground wrap-anywhere">
                    {s.target_path
                      ? <>lands at <code className="font-mono">{s.target_path}</code></>
                      // Not an error: the agent works the path out and records
                      // it once a run has proved where it belongs.
                      : 'destination not established yet — staged outside the worktree'}
                  </p>
                )}
                {s.description && (
                  <p className="text-xs text-muted-foreground wrap-anywhere">{s.description}</p>
                )}
              </div>
              {canManage && (
                <Button
                  size="sm"
                  variant="ghost"
                  aria-label={`Remove ${s.name}`}
                  onClick={() => onDelete(s.name)}
                >
                  <Trash2 className="h-3.5 w-3.5" />
                </Button>
              )}
            </li>
          ))}
        </ul>
      )}
    </div>
  )
}


function AddSecretForm({
  pending, onAdd,
}: {
  pending: boolean
  onAdd: (input: {
    kind: 'file' | 'variable'
    name: string
    target_path: string
    description: string
    value: string
  }) => void
}) {
  const [kind, setKind] = useState<'file' | 'variable'>('variable')
  const [name, setName] = useState('')
  const [targetPath, setTargetPath] = useState('')
  const [description, setDescription] = useState('')
  const [value, setValue] = useState('')

  const canSubmit = name.trim().length > 0 && value.length > 0 && !pending

  return (
    <div className="space-y-3 rounded-sm border border-dashed border-border/60 p-4">
      <div className="flex gap-2">
        {(['variable', 'file'] as const).map((k) => (
          <Button
            key={k}
            type="button"
            size="sm"
            variant={kind === k ? 'default' : 'outline'}
            onClick={() => setKind(k)}
          >
            {k}
          </Button>
        ))}
      </div>

      <div className="space-y-1.5">
        <Label htmlFor="secret-name">
          {kind === 'variable' ? 'Environment variable name' : 'File name'}
        </Label>
        <Input
          id="secret-name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder={kind === 'variable' ? 'LICENSE_KEY' : '.env'}
          className="font-mono text-sm"
        />
      </div>

      {kind === 'file' && (
        <div className="space-y-1.5">
          <Label htmlFor="secret-path">Path in the repository (optional)</Label>
          <Input
            id="secret-path"
            value={targetPath}
            onChange={(e) => setTargetPath(e.target.value)}
            placeholder="infrastructure/.env"
            className="font-mono text-sm"
          />
          <p className="text-xs text-muted-foreground">
            Leave it empty if you are not sure. The agent works out where the
            file belongs and records the path once a run has proved it — better
            than a confident guess it will keep tripping over.
          </p>
        </div>
      )}

      <div className="space-y-1.5">
        <Label htmlFor="secret-description">What is this?</Label>
        <Input
          id="secret-description"
          value={description}
          onChange={(e) => setDescription(e.target.value)}
          placeholder="AI Council licence + DB creds, mirrors infrastructure/.env.example"
        />
        <p className="text-xs text-muted-foreground">
          Read by the agent. This is its main clue when it has to place a file
          itself, so a bare filename is rarely enough.
        </p>
      </div>

      <div className="space-y-1.5">
        <Label htmlFor="secret-value">
          {kind === 'variable' ? 'Value' : 'File contents'}
        </Label>
        <Textarea
          id="secret-value"
          value={value}
          onChange={(e) => setValue(e.target.value)}
          rows={kind === 'file' ? 6 : 2}
          className="font-mono text-xs"
        />
        <p className="text-xs text-muted-foreground">
          Stored encrypted. It will not be shown again — replace it by saving
          the same name with a new value.
        </p>
      </div>

      <Button
        size="sm"
        disabled={!canSubmit}
        onClick={() => {
          onAdd({
            kind,
            name: name.trim(),
            target_path: kind === 'file' ? targetPath.trim() : '',
            description: description.trim(),
            value,
          })
          setName(''); setTargetPath(''); setDescription(''); setValue('')
        }}
      >
        {pending
          ? <Loader2 className="mr-2 h-3 w-3 animate-spin" />
          : <Plus className="mr-2 h-3 w-3" />}
        Add
      </Button>
    </div>
  )
}
