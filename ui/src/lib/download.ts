/**
 * Saving bytes that arrived through `apiClient` — the one way to download something that needs
 * the Authorization header, which a plain `<a download href>` cannot send.
 */

const EXTENDED_RE = /filename\*=UTF-8''([^;]+)/i
const PLAIN_RE = /filename="([^"]+)"/

/**
 * The file name a `Content-Disposition` header suggests.
 *
 * The gateway sends both forms (RFC 6266): `filename*=UTF-8''…` carries the real name in any
 * alphabet, `filename="…"` an ASCII approximation for old clients. Reading only the plain form
 * saved a Cyrillic project's bundle under the approximation.
 */
export function filenameFromDisposition(header: string | undefined, fallback: string): string {
  if (!header) return fallback
  const extended = EXTENDED_RE.exec(header)
  if (extended) {
    try {
      return decodeURIComponent(extended[1].trim())
    } catch {
      // A malformed escape: the plain form, or the fallback, is still a usable name.
    }
  }
  const plain = PLAIN_RE.exec(header)
  return plain ? plain[1] : fallback
}

/**
 * Hand a blob to the browser as a download.
 *
 * The revoke is deferred to the next task because Safari starts reading the blob URL after
 * `click()` returns: a synchronous revoke can land first and save an empty file. The anchor and
 * the URL are cleaned up even when a DOM call throws.
 */
export function saveBlob(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob)
  const link = document.createElement('a')
  link.href = url
  link.download = filename
  try {
    document.body.appendChild(link)
    link.click()
  } finally {
    if (link.parentNode) {
      link.parentNode.removeChild(link)
    }
    setTimeout(() => URL.revokeObjectURL(url), 0)
  }
}
