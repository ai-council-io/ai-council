// Clipboard helpers for the chat compose inputs.
//
// macOS apps that keep images in a private sandbox container — most notably
// Telegram Desktop — produce clipboard contents the browser cannot turn into
// usable image bytes:
//   * Safari/WebKit exposes a real `image/jpeg` File (correct name + size), but
//     reading it (FileReader / Blob.arrayBuffer) fails with NotReadableError
//     because the bytes live in another app's sandbox the web process can't read.
//   * Some browsers/apps instead expose only a `file://` URL string and no File.
// Drag-and-drop and the native file picker go through a real file-access grant,
// so they work. We detect both dead-ends to show an actionable hint instead of
// failing silently (chat) or with a cryptic upload error (workspace).

const IMAGE_FILE_URL_LINE =
  /^\s*file:\/\/.*\.(?:png|jpe?g|gif|webp|heic|heif|bmp|tiff?|avif)(?:\?.*)?\s*$/i

/** User-facing hint shown when a pasted image can't be turned into usable bytes. */
export const CLIPBOARD_IMAGE_HINT =
  "The browser couldn't read that pasted image — apps like Telegram on macOS keep it in a private folder the browser can't access. Drag the image into the input or use the attach button instead."

/**
 * True when the clipboard references an image only as a `file://` URL with no
 * usable File (a shape some browsers/apps produce). Callers fall back to this
 * after extracting zero image File items themselves.
 *
 * Defensive about `getData`: jsdom and some synthetic test events build a
 * `clipboardData` without it, in which case there is nothing to inspect.
 */
export function isImageFileUrlPaste(clipboardData: DataTransfer | null): boolean {
  if (!clipboardData || typeof clipboardData.getData !== 'function') return false
  // `text/uri-list` is the canonical type for copied file references; fall back
  // to `text/plain`, where some apps stash the same path.
  const text =
    clipboardData.getData('text/uri-list') || clipboardData.getData('text/plain')
  if (!text) return false
  // A uri-list may carry several lines (and `#` comment lines); treat it as a
  // match if any single line is a file:// URL pointing at an image.
  return text.split(/\r?\n/).some((line) => IMAGE_FILE_URL_LINE.test(line))
}

/**
 * Best-effort check that a pasted clipboard File's bytes are actually readable.
 *
 * Returns false when the underlying file is inaccessible to the browser process
 * (Safari + a sandboxed source such as Telegram → NotReadableError on read),
 * even though the File's metadata (name/type/size) looks valid. Drag-drop and
 * the file picker grant real read access, so files from those paths always pass.
 *
 * Reads only a small slice — enough to force the browser to open the file and
 * surface an access error without pulling the whole thing into memory.
 */
export async function isClipboardFileReadable(file: File): Promise<boolean> {
  try {
    const probe = file.slice(0, Math.min(file.size, 4096) || 1)
    await probe.arrayBuffer()
    return true
  } catch {
    return false
  }
}
