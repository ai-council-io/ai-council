import { useCallback, useEffect, useState } from 'react'
import { toast } from 'sonner'
import { copyText } from './files'

/**
 * Copy a diagram's source, and say for two seconds that it was copied. A refusal is said out
 * loud: on an install served over plain http the page has no clipboard at all.
 */
export function useCopySource(source: string): [copied: boolean, copy: () => void] {
  const [copied, setCopied] = useState(false)

  useEffect(() => {
    if (!copied) return
    const timer = setTimeout(() => setCopied(false), 2000)
    return () => clearTimeout(timer)
  }, [copied])

  const copy = useCallback(() => {
    void copyText(source).then((ok) => {
      if (ok) setCopied(true)
      else toast.error('Could not copy the diagram source: the browser did not allow clipboard access on this page.')
    })
  }, [source])

  return [copied, copy]
}
