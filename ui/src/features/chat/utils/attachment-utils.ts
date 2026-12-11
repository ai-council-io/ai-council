import type { LucideIcon } from 'lucide-react'
import { FileText, FileCode, File } from 'lucide-react'
import {
  type Attachment,
  IMAGE_MIME_TYPES,
  MAX_ATTACHMENTS,
  MAX_SINGLE_FILE_BYTES,
  MAX_TOTAL_BYTES,
} from '../types'

const CODE_EXTENSIONS = new Set([
  'py', 'ts', 'tsx', 'js', 'jsx', 'rs', 'go', 'java', 'c', 'cpp', 'h', 'hpp',
  'cs', 'rb', 'php', 'swift', 'kt', 'scala', 'sh', 'bash', 'zsh', 'sql',
  'html', 'css', 'scss', 'less', 'vue', 'svelte',
])

const TEXT_EXTENSIONS = new Set([
  'txt', 'md', 'rst', 'pdf', 'csv', 'tsv', 'json', 'yaml', 'yml', 'toml',
  'xml', 'ini', 'cfg', 'conf', 'log', 'env', 'gitignore', 'dockerignore',
  'editorconfig', 'prettierrc',
])

export function formatFileSize(bytes: number): string {
  if (bytes === 0) return '0 B'
  if (bytes < 1024) return `${bytes} B`
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`
}

export function getFileExtension(name: string): string {
  const dot = name.lastIndexOf('.')
  return dot >= 0 ? name.slice(dot + 1).toLowerCase() : ''
}

export function getFileIcon(mimeType: string, name: string): LucideIcon {
  const ext = getFileExtension(name)
  if (CODE_EXTENSIONS.has(ext)) return FileCode
  if (TEXT_EXTENSIONS.has(ext)) return FileText
  if (mimeType.startsWith('text/')) return FileText
  return File
}

export function readFileAsAttachment(file: globalThis.File): Promise<Attachment> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader()
    reader.onload = () => {
      const result = reader.result as string
      const base64 = result.split(',')[1]
      resolve({
        type: IMAGE_MIME_TYPES.has(file.type) ? 'image' : 'file',
        data: base64,
        mimeType: file.type || 'application/octet-stream',
        name: file.name,
        size: file.size,
      })
    }
    reader.onerror = () => reject(new Error(`Failed to read file: ${file.name}`))
    reader.readAsDataURL(file)
  })
}

export function validateAttachment(
  file: globalThis.File,
  existing: Attachment[],
): { valid: boolean; error?: string } {
  if (existing.length >= MAX_ATTACHMENTS) {
    return { valid: false, error: `Maximum ${MAX_ATTACHMENTS} attachments per message` }
  }

  if (file.size > MAX_SINGLE_FILE_BYTES) {
    return { valid: false, error: `File "${file.name}" exceeds 20 MB limit (${formatFileSize(file.size)})` }
  }

  const currentTotal = existing.reduce((sum, a) => sum + a.size, 0)
  if (currentTotal + file.size > MAX_TOTAL_BYTES) {
    return { valid: false, error: `Total attachments would exceed 50 MB limit` }
  }

  return { valid: true }
}
