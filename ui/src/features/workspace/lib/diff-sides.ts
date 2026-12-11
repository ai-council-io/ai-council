// Kept out of TaskDiffViewer.tsx so that file exports only its component
// (Fast Refresh).

/**
 * True when a per-file unified-diff block has no «before» side, i.e. the file
 * is created from nothing and split view would show an empty left pane:
 *   - ``new file mode`` — git's explicit new-file header, or
 *   - ``--- /dev/null`` — the old side is /dev/null, or
 *   - a ``@@ -0,0 ...`` hunk — the entire prior file was empty.
 * Anchor-independent and matches exactly what is rendered, unlike the
 * ``change_type`` label (which ``git diff --name-status`` can report as
 * MODIFIED for these same cases).
 */
export function diffHasNoBeforeSide(fullText: string): boolean {
  return (
    /(?:^|\n)new file mode /.test(fullText) ||
    /(?:^|\n)--- \/dev\/null(?:\s|$)/.test(fullText) ||
    /(?:^|\n)@@ -0,0 /.test(fullText)
  )
}
