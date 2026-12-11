import { useState } from 'react'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { parseGlobs } from '../lib/path-globs'

export interface ConventionFormValues {
  name: string
  description: string
  severity: string
  category: string
  scope: string
  audience: string
  bindingJson: string
  /** scope='path' only: one glob per line, as the operator types them. Kept as
   *  text rather than an array so the field round-trips exactly what was typed —
   *  a list editor that re-renders its own parse loses a half-written line. */
  pathGlobsText: string
}

interface ConventionFormProps {
  initialValues?: Partial<ConventionFormValues>
  onChange: (values: ConventionFormValues, isValid: boolean, bindingError: string | null) => void
  idPrefix?: string
}

const SEVERITY_OPTIONS = [
  { value: 'must', label: 'Must' },
  { value: 'should', label: 'Should' },
  { value: 'note', label: 'Note' },
]

const CATEGORY_OPTIONS = [
  { value: 'architecture', label: 'Architecture' },
  { value: 'code', label: 'Code' },
  { value: 'naming', label: 'Naming' },
  { value: 'security', label: 'Security' },
  { value: 'performance', label: 'Performance' },
]

const SCOPE_OPTIONS = [
  { value: 'entity', label: 'Entity' },
  { value: 'project', label: 'Project' },
  { value: 'path', label: 'Path' },
]

/** How many conditions an entity rule's JSON lists: `null` when it is not a
 *  list of conditions at all. Only the SHAPE an entity rule needs is judged here —
 *  each condition's own fields are the server's to check, and its refusal names
 *  the field (ADR-140). */
function listedConditions(json: string): number | null {
  try {
    const parsed: unknown = JSON.parse(json)
    if (parsed && typeof parsed === 'object' && 'conditions' in parsed) {
      const conditions = (parsed as { conditions: unknown }).conditions
      return Array.isArray(conditions) ? conditions.length : null
    }
  } catch {
    // Reported separately as invalid JSON.
  }
  return null
}

// Who reads the rule. `authoring` is the default because a consumer that has
// never heard of this axis must keep behaving as it did before the axis existed.
const AUDIENCE_OPTIONS = [
  { value: 'authoring', label: 'Authoring' },
  { value: 'review', label: 'Code review' },
  { value: 'both', label: 'Authoring and review' },
]

export function ConventionForm({
  initialValues,
  onChange,
  idPrefix = 'cf',
}: ConventionFormProps) {
  const [name, setName] = useState(initialValues?.name ?? '')
  const [description, setDescription] = useState(initialValues?.description ?? '')
  const [severity, setSeverity] = useState(initialValues?.severity ?? 'should')
  const [category, setCategory] = useState(initialValues?.category ?? 'architecture')
  const [scope, setScope] = useState(initialValues?.scope ?? 'entity')
  const [audience, setAudience] = useState(initialValues?.audience ?? 'authoring')
  const [bindingJson, setBindingJson] = useState(initialValues?.bindingJson ?? '')
  const [pathGlobsText, setPathGlobsText] = useState(initialValues?.pathGlobsText ?? '')

  const validate = (json: string): string | null => {
    if (!json.trim()) return null
    try {
      JSON.parse(json)
      return null
    } catch (err) {
      return err instanceof Error ? err.message : 'Invalid JSON'
    }
  }

  const emit = (next: Partial<ConventionFormValues>) => {
    const merged: ConventionFormValues = {
      name: next.name ?? name,
      description: next.description ?? description,
      severity: next.severity ?? severity,
      category: next.category ?? category,
      scope: next.scope ?? scope,
      audience: next.audience ?? audience,
      bindingJson: next.bindingJson ?? bindingJson,
      pathGlobsText: next.pathGlobsText ?? pathGlobsText,
    }
    // Conditions are an entity rule's only way to bind, and a field the other
    // scopes do not show: leftover JSON there must neither block saving nor be sent.
    const isEntity = merged.scope === 'entity'
    const bindingError = isEntity ? validate(merged.bindingJson) : null
    const listed = listedConditions(merged.bindingJson)
    const isValid =
      !!merged.name.trim() &&
      !!merged.description.trim() &&
      (!isEntity || (bindingError === null && listed !== null && listed > 0)) &&
      (merged.scope !== 'path' || parseGlobs(merged.pathGlobsText).length > 0)
    onChange(merged, isValid, bindingError)
  }

  const bindingError = validate(bindingJson)
  const listed = listedConditions(bindingJson)
  const globs = parseGlobs(pathGlobsText)

  return (
    <div className="space-y-3">
      <div>
        <Label htmlFor={`${idPrefix}-name`}>Name</Label>
        <Input
          id={`${idPrefix}-name`}
          value={name}
          onChange={(e) => {
            setName(e.target.value)
            emit({ name: e.target.value })
          }}
          placeholder="No smart API gateway"
        />
      </div>

      <div>
        <Label htmlFor={`${idPrefix}-desc`}>Description</Label>
        <textarea
          id={`${idPrefix}-desc`}
          className="w-full rounded-md border bg-transparent px-3 py-2 text-sm min-h-[100px]"
          value={description}
          onChange={(e) => {
            setDescription(e.target.value)
            emit({ description: e.target.value })
          }}
          placeholder="API Gateway must be a thin proxy..."
        />
      </div>

      <div className="grid grid-cols-3 gap-2">
        <div>
          <Label htmlFor={`${idPrefix}-severity`}>Severity</Label>
          <select
            id={`${idPrefix}-severity`}
            className="w-full rounded-md border bg-transparent px-2 py-1.5 text-sm"
            value={severity}
            onChange={(e) => {
              setSeverity(e.target.value)
              emit({ severity: e.target.value })
            }}
          >
            {SEVERITY_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <Label htmlFor={`${idPrefix}-category`}>Category</Label>
          <select
            id={`${idPrefix}-category`}
            className="w-full rounded-md border bg-transparent px-2 py-1.5 text-sm"
            value={category}
            onChange={(e) => {
              setCategory(e.target.value)
              emit({ category: e.target.value })
            }}
          >
            {CATEGORY_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
        <div>
          <Label htmlFor={`${idPrefix}-scope`}>Scope</Label>
          <select
            id={`${idPrefix}-scope`}
            className="w-full rounded-md border bg-transparent px-2 py-1.5 text-sm"
            value={scope}
            onChange={(e) => {
              setScope(e.target.value)
              emit({ scope: e.target.value })
            }}
          >
            {SCOPE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div className="grid grid-cols-3 gap-2">
        <div>
          <Label htmlFor={`${idPrefix}-audience`}>Audience</Label>
          <select
            id={`${idPrefix}-audience`}
            className="w-full rounded-md border bg-transparent px-2 py-1.5 text-sm"
            value={audience}
            onChange={(e) => {
              setAudience(e.target.value)
              emit({ audience: e.target.value })
            }}
          >
            {AUDIENCE_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
        {/* The one field here whose consequence is invisible in the list, so it
            gets the sentence the others do not need. */}
        <p className="col-span-2 self-end pb-1.5 text-xs text-muted-foreground">
          A code-review rule is checked when a change is reviewed and never
          reaches an agent writing code.
        </p>
      </div>

      {scope === 'path' && (
        <div>
          <Label htmlFor={`${idPrefix}-globs`}>Paths this rule governs</Label>
          <textarea
            id={`${idPrefix}-globs`}
            className={`w-full rounded-md border bg-transparent px-3 py-2 text-sm font-mono min-h-[76px] ${
              globs.length === 0 ? 'border-destructive' : ''
            }`}
            value={pathGlobsText}
            onChange={(e) => {
              setPathGlobsText(e.target.value)
              emit({ pathGlobsText: e.target.value })
            }}
            placeholder={'scripts/hooks/**\nscripts/install-hooks.sh'}
          />
          {/* The empty state is the loud one on purpose: it is the only way to
              save a rule that can never be delivered, and nothing downstream
              would say so afterwards. */}
          {globs.length === 0 ? (
            <p className="text-xs text-destructive mt-1">
              No paths yet — this rule would reach no file. Add one glob per line.
            </p>
          ) : (
            <p className="text-xs text-muted-foreground mt-1">
              {globs.length} {globs.length === 1 ? 'path' : 'paths'}, read from the
              repository root — a path matches with or without the repository directory in
              front, and a glob starting with a repository&apos;s name governs that repository
              only. <code>**</code> spans directories, <code>*</code> stops at one, and both
              ends are anchored — so <code>docs/*.md</code> claims neither{' '}
              <code>docs/adr/x.md</code> nor <code>other/docs/x.md</code>.
            </p>
          )}
        </div>
      )}

      {scope === 'entity' && (
        <div>
          <Label htmlFor={`${idPrefix}-binding`}>Binding conditions (JSON)</Label>
          <textarea
            id={`${idPrefix}-binding`}
            className={`w-full rounded-md border bg-transparent px-3 py-2 text-sm font-mono min-h-[100px] ${
              bindingError || !listed ? 'border-destructive' : ''
            }`}
            value={bindingJson}
            onChange={(e) => {
              setBindingJson(e.target.value)
              emit({ bindingJson: e.target.value })
            }}
            placeholder='{"operator":"AND","conditions":[{"type":"fqn_match","pattern":"services/api-gateway/src/"}]}'
          />
          {/* Loud in the same way as an empty path list: an entity rule with no
              conditions can be written but reaches no one, and nothing downstream
              would say so while the author is still here. */}
          {bindingError ? (
            <p className="text-xs text-destructive mt-1">Invalid JSON: {bindingError}</p>
          ) : !bindingJson.trim() || listed === 0 ? (
            <p className="text-xs text-destructive mt-1">
              No conditions yet — an entity rule binds only through its conditions, so
              it would reach no one. Add one, or choose Project or Path scope.
            </p>
          ) : listed === null ? (
            <p className="text-xs text-destructive mt-1">
              Not a list of conditions — write{' '}
              <code>{'{"operator":"AND","conditions":[{"type":"fqn_match","pattern":"…"}]}'}</code>
            </p>
          ) : (
            <p className="text-xs text-muted-foreground mt-1">
              {listed} {listed === 1 ? 'condition' : 'conditions'}. Each names its kind
              in <code>type</code>; an FQN pattern matches a substring and carries the
              repository segment (<code>file/&lt;repo&gt;/…</code>).
            </p>
          )}
        </div>
      )}
    </div>
  )
}
