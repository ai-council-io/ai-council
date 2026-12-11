import type { ReactNode } from 'react'
import { AlertTriangle, CheckCircle2, CircleDashed } from 'lucide-react'
import type { OutsideComponent, VocabularyVerdict } from '../lib/component-vocabulary'

const ICON = 'mt-px h-3.5 w-3.5 shrink-0'

/**
 * The legend under the strip of where defects are: whether the components the defects name are the project's own
 * (DF-7.3), as `list_defects` says it. A foreign one is marked in the strip itself, and pressed there; this line
 * names them and says what to do. Nothing is printed while the vocabulary is still being read.
 */
export function ComponentVocabularyLine({ verdict }: Readonly<{ verdict: VocabularyVerdict }>) {
  if (verdict.state === 'reading') return null
  if (verdict.state === 'unread' || verdict.state === 'unanalysed') {
    return (
      <Legend icon={<CircleDashed className={ICON} />}>
        {verdict.state === 'unread'
          ? `The project’s component names could not be read (${verdict.cause}), so no component is called unknown here — not that none is.`
          : 'The project has not been analysed, so there is no list of its components yet and no component is called unknown.'}
      </Legend>
    )
  }
  if (verdict.outside.length === 0) {
    return (
      <Legend icon={<CheckCircle2 className={`${ICON} text-emerald-600 dark:text-emerald-400`} />}>
        Every component a defect names is an architecture group or a top directory of this project.
      </Legend>
    )
  }
  return <ForeignComponents outside={verdict.outside} />
}

function ForeignComponents({ outside }: Readonly<{ outside: OutsideComponent[] }>) {
  const n = outside.length
  const named = outside.map((o) => `${o.component} (${o.entries})`).join(', ')
  return (
    <Legend icon={<AlertTriangle className={`${ICON} text-amber-600 dark:text-amber-400`} />}>
      {n} {n === 1 ? 'component is' : 'components are'} neither an architecture group nor a top directory of this
      project: {named}. Nothing was refused; a misspelt one is corrected by giving the defect its right component.
    </Legend>
  )
}

function Legend({ icon, children }: Readonly<{ icon: ReactNode; children: ReactNode }>) {
  return (
    <p data-testid="defects-vocabulary" className="flex items-start gap-1.5 text-xs text-muted-foreground">
      {icon}
      <span className="min-w-0 wrap-anywhere">{children}</span>
    </p>
  )
}
