import { useState } from 'react'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'

export interface KnowledgeFormValues {
  type: string
  title: string
  content: string
  format: string
  tags: string[]
  affected_patterns: string[]
}

interface KnowledgeFormProps {
  mode: 'create' | 'edit'
  initialValues?: Partial<KnowledgeFormValues>
  onChange: (values: KnowledgeFormValues, isValid: boolean) => void
  idPrefix?: string
}

const TYPE_OPTIONS = [
  { value: 'note', label: 'Note' },
  { value: 'decision', label: 'Decision' },
  { value: 'diagram', label: 'Diagram' },
  { value: 'changelog', label: 'Changelog' },
]

const FORMAT_OPTIONS = [
  { value: 'markdown', label: 'Markdown' },
  { value: 'mermaid', label: 'Mermaid' },
  { value: 'plantuml', label: 'PlantUML' },
]

export function KnowledgeForm({
  mode,
  initialValues,
  onChange,
  idPrefix = 'kf',
}: KnowledgeFormProps) {
  const [title, setTitle] = useState(initialValues?.title ?? '')
  const [type, setType] = useState(initialValues?.type ?? 'note')
  const [format, setFormat] = useState(initialValues?.format ?? 'markdown')
  const [content, setContent] = useState(initialValues?.content ?? '')
  const [tagsText, setTagsText] = useState((initialValues?.tags ?? []).join(', '))
  const [patternsText, setPatternsText] = useState(
    (initialValues?.affected_patterns ?? []).join('\n'),
  )

  const effectiveFormat =
    mode === 'create' && type === 'diagram' && format === 'markdown' ? 'mermaid' : format

  const emit = (next: Partial<KnowledgeFormValues>) => {
    const merged: KnowledgeFormValues = {
      type: next.type ?? type,
      title: next.title ?? title,
      content: next.content ?? content,
      format: next.format ?? effectiveFormat,
      tags: next.tags ?? parseTags(tagsText),
      affected_patterns: next.affected_patterns ?? parsePatterns(patternsText),
    }
    onChange(merged, !!merged.title.trim() && !!merged.content.trim())
  }

  return (
    <div className="space-y-3">
      <div>
        <Label htmlFor={`${idPrefix}-title`}>Title</Label>
        <Input
          id={`${idPrefix}-title`}
          value={title}
          onChange={(e) => {
            setTitle(e.target.value)
            emit({ title: e.target.value })
          }}
          placeholder="e.g., Switch to Mermaid for diagrams"
        />
      </div>

      <div className="grid grid-cols-2 gap-2">
        <div>
          <Label htmlFor={`${idPrefix}-type`}>Type</Label>
          {mode === 'edit' ? (
            <Input value={type} disabled className="bg-muted" />
          ) : (
            <select
              id={`${idPrefix}-type`}
              className="w-full rounded-md border bg-transparent px-2 py-1.5 text-sm"
              value={type}
              onChange={(e) => {
                setType(e.target.value)
                emit({ type: e.target.value })
              }}
            >
              {TYPE_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>
          )}
        </div>
        <div>
          <Label htmlFor={`${idPrefix}-format`}>Format</Label>
          <select
            id={`${idPrefix}-format`}
            className="w-full rounded-md border bg-transparent px-2 py-1.5 text-sm"
            value={effectiveFormat}
            onChange={(e) => {
              setFormat(e.target.value)
              emit({ format: e.target.value })
            }}
          >
            {FORMAT_OPTIONS.map((opt) => (
              <option key={opt.value} value={opt.value}>
                {opt.label}
              </option>
            ))}
          </select>
        </div>
      </div>

      <div>
        <Label htmlFor={`${idPrefix}-content`}>Content</Label>
        <textarea
          id={`${idPrefix}-content`}
          className="w-full rounded-md border bg-transparent px-3 py-2 text-sm font-mono min-h-[200px]"
          value={content}
          onChange={(e) => {
            setContent(e.target.value)
            emit({ content: e.target.value })
          }}
          placeholder={
            effectiveFormat === 'mermaid'
              ? 'graph TD\n  A[Start] --> B[End]'
              : '## Summary\n\nDescribe the decision, note, or change...'
          }
        />
      </div>

      <div>
        <Label htmlFor={`${idPrefix}-tags`}>Tags (comma-separated)</Label>
        <Input
          id={`${idPrefix}-tags`}
          value={tagsText}
          onChange={(e) => {
            setTagsText(e.target.value)
            emit({ tags: parseTags(e.target.value) })
          }}
          placeholder="architecture, grpc, performance"
        />
      </div>

      <div>
        <Label htmlFor={`${idPrefix}-patterns`}>
          Affected Patterns (FQN regex, one per line)
        </Label>
        <textarea
          id={`${idPrefix}-patterns`}
          className="w-full rounded-md border bg-transparent px-3 py-2 text-sm font-mono min-h-[60px]"
          value={patternsText}
          onChange={(e) => {
            setPatternsText(e.target.value)
            emit({ affected_patterns: parsePatterns(e.target.value) })
          }}
          placeholder={'.*api-gateway.*\n.*parser-service.*'}
        />
      </div>
    </div>
  )
}

function parseTags(text: string): string[] {
  return text
    .split(',')
    .map((t) => t.trim())
    .filter(Boolean)
}

function parsePatterns(text: string): string[] {
  return text
    .split('\n')
    .map((p) => p.trim())
    .filter(Boolean)
}
