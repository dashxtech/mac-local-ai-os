// Pictures for chats: upload to this Mac, markers in the message text.
import { ensureSession } from './session'

export type Picture = { id: string, name: string, mime: string, bytes: number, marker: string }

export const MARK_RE = /<image id="([a-f0-9]{32})" name="([^"<>\n]{0,120})"\s*\/>/g

export async function uploadPicture(file: File): Promise<Picture> {
  await ensureSession()
  const r = await fetch('/api/v1/ai/attachments/extract', {
    method: 'POST', body: file, headers: { 'X-Filename': encodeURIComponent(file.name || 'pasted.png') },
  })
  const d = await r.json().catch(() => ({}))
  if (!r.ok) throw new Error(typeof d.detail === 'string' ? d.detail : `Upload failed (${r.status})`)
  if (d.kind !== 'image') throw new Error('Not a picture')
  return d
}

export const pictureUrl = (id: string) => `/api/v1/ai/attachments/images/${id}`

/** Pictures in a message and the text without their markers. */
export function splitPictures(content: string) {
  const pics: { id: string, name: string }[] = []
  const text = content.replace(MARK_RE, (_m, id: string, name: string) => { pics.push({ id, name }); return '' }).trim()
  return { text, pics }
}

/** Image files from a paste or drop. */
export function imageFiles(list: FileList | DataTransferItemList | null | undefined): File[] {
  const out: File[] = []
  if (!list) return out
  for (const item of Array.from(list as ArrayLike<File | DataTransferItem>)) {
    const f = item instanceof File ? item : item.kind === 'file' ? item.getAsFile() : null
    if (f && f.type.startsWith('image/')) out.push(f)
  }
  return out
}
