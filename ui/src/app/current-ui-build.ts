const ENTRY_SCRIPT = 'script[type="module"][src^="/assets/"][src$=".js"]'

/** An unavailable or unrecognised index cannot establish that the UI build changed. */
export async function hasNewUiBuild() {
  const runningEntry = document.querySelector(ENTRY_SCRIPT)?.getAttribute('src')
  if (!runningEntry) return false

  try {
    const response = await fetch('/index.html', { cache: 'no-store', signal: AbortSignal.timeout(3_000) })
    if (!response.ok) return false
    const index = new DOMParser().parseFromString(await response.text(), 'text/html')
    const deployedEntry = index.querySelector(ENTRY_SCRIPT)?.getAttribute('src')
    return Boolean(deployedEntry && deployedEntry !== runningEntry)
  } catch {
    return false
  }
}
