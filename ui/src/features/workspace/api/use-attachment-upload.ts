/**
 * Workspace attachment upload hook (P6.5, T6.10.h).
 *
 * Posts a multipart upload to `/api/v1/tasks/{id}/attachments`.  The
 * api-gateway forwards the bytes to the council-agent which writes them
 * inside the task's stand directory and returns the absolute path.
 *
 * Wire shape (matches `AttachmentUploadResponse` in
 * `services/api-gateway/src/api_gateway/schemas/tasks.py`):
 *
 *   { path, stored_filename, size_bytes, original_filename, mime_type }
 *
 * The hook intentionally lives outside the `use-task-ws.ts` hook —
 * uploads are HTTP, the chat surface is WebSocket, and mixing the two
 * lifecycles into one hook would tangle reconnect logic with multipart
 * progress.  Callers (ChatInputArea) compose them via state.
 */
import { useCallback } from 'react'

import { apiClient } from '@/lib/api-client'


export interface UploadedAttachment {
  /** Absolute path on the VM inside the task's stand directory. */
  path: string
  /** Sanitised on-disk filename. */
  storedFilename: string
  /** Bytes the agent actually wrote. */
  sizeBytes: number
  /** User-supplied filename echoed back. */
  originalFilename: string
  /** MIME type the upload advertised (may be empty). */
  mimeType: string
}


export interface AttachmentUploadError extends Error {
  /** HTTP status from the api-gateway response.  Undefined on transport
   *  failures (network down before the request landed). */
  status?: number
  /** Server-side detail message — surfaced verbatim to the user via the
   *  attachment chip's error tooltip. */
  detail?: string
}


/**
 * Upload one file for the given task.  Returns the absolute on-disk
 * path the UI must cite in the next `user_message.attachments` array.
 *
 * Throws an :class:`AttachmentUploadError` on failure — caller surfaces
 * the message via the chip's error state.  Status mapping mirrors the
 * api-gateway: 400 (bad shape), 403 (ownership), 404 (task gone),
 * 409 (no VM), 413 (oversize), 502 (agent rejected), 503 (agent down).
 */
export function useAttachmentUpload(): {
  upload: (taskId: string, file: File) => Promise<UploadedAttachment>
} {
  const upload = useCallback(
    async (taskId: string, file: File): Promise<UploadedAttachment> => {
      const form = new FormData()
      form.append('file', file, file.name)
      try {
        const { data } = await apiClient.post(
          `/tasks/${encodeURIComponent(taskId)}/attachments`,
          form,
          { headers: { 'Content-Type': 'multipart/form-data' } },
        )
        return {
          path: data.path as string,
          storedFilename: data.stored_filename as string,
          sizeBytes: data.size_bytes as number,
          originalFilename: data.original_filename as string,
          mimeType: data.mime_type as string,
        }
      } catch (err: unknown) {
        const error = new Error(
          'Attachment upload failed',
        ) as AttachmentUploadError
        // Axios-shaped error path — extract status + detail when present.
        if (
          err !== null &&
          typeof err === 'object' &&
          'response' in err
        ) {
          const resp = (err as { response?: { status?: number; data?: { detail?: string } } }).response
          if (resp !== undefined) {
            error.status = resp.status
            error.detail = resp.data?.detail
            error.message = resp.data?.detail ?? `HTTP ${resp.status}`
          }
        }
        throw error
      }
    },
    [],
  )

  return { upload }
}
