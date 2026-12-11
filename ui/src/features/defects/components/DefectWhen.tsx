import { tabOf } from '../lib/board'
import { ageDays, type DefectRow } from '../lib/defect-register'

/**
 * How long ago a defect matters: an open one by its age since it was written, a closed one by when it was closed —
 * the last write of its text (DF-8.3), since a closed defect is changed only to reopen it or to add to its record.
 */
export function DefectWhen({ row, today }: Readonly<{ row: DefectRow; today: Date }>) {
  if (tabOf(row) === 'closed') {
    const since = ageDays(row.updatedAt, today)
    return (
      <span className="tabular-nums" title="Days since the entry was last changed — its closing, or a later note">
        {since === null ? 'closed, date unknown' : `closed ${since} d ago`}
      </span>
    )
  }
  const age = ageDays(row.createdAt, today)
  return (
    <span className="tabular-nums" title="Days since the entry was written">
      {age === null ? 'age unknown' : `${age} d`}
    </span>
  )
}
