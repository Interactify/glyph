import type { FileWrite } from '../store/sessionState'
import { flattenTree, type BlueprintNode } from './blueprintTree'

// Elapsed ms → "m:ss". Clamps garbage (negative / NaN) to 0:00 so the header never shows "NaN".
export function formatElapsed(ms: number): string {
  if (!Number.isFinite(ms) || ms < 0) ms = 0
  const total = Math.floor(ms / 1000)
  const m = Math.floor(total / 60)
  const sec = total % 60
  return `${m}:${String(sec).padStart(2, '0')}`
}

export type FolderGroup = { folder: string; files: FileWrite[] }

// Group files by folder, keeping first-seen folder order and per-folder write order.
export function groupByFolder(files: FileWrite[]): FolderGroup[] {
  const order: string[] = []
  const map = new Map<string, FileWrite[]>()
  for (const f of files) {
    if (!map.has(f.folder)) { map.set(f.folder, []); order.push(f.folder) }
    map.get(f.folder)!.push(f)
  }
  return order.map((folder) => ({ folder, files: map.get(folder)! }))
}

// Task N/M from the blueprint: N = 1-based index of the current task (or done-count+1 fallback),
// M = the tasks in the plan. Tasks are the leaves, in tree order — a container is not one of them, and a
// cancelled task is no work (see planProgress). Null when there is no plan.
export function taskProgress(nodes: BlueprintNode[], currentNodeId: string | null): { n: number; m: number } | null {
  const rows = flattenTree(nodes).filter((r) => r.node.children.length === 0 && r.node.status !== 'cancelled')
  if (rows.length === 0) return null
  const m = rows.length
  const idx = currentNodeId ? rows.findIndex((r) => r.node.id === currentNodeId) : -1
  if (idx >= 0) return { n: idx + 1, m }
  const done = rows.filter((r) => r.node.status === 'done').length
  return { n: Math.min(done + 1, m), m }
}

const MAX_PREVIEW_LINES = 2000

// Cap a very large file so the preview stays responsive.
export function capPreview(content: string, maxLines = MAX_PREVIEW_LINES): string {
  const lines = content.split('\n')
  if (lines.length <= maxLines) return content
  return lines.slice(0, maxLines).join('\n') + `\n… (${lines.length - maxLines} more lines)`
}

// Cheap, dependency-free "syntax dimming": comment lines render muted. No tokenizer.
export function isCommentLine(line: string): boolean {
  const t = line.trimStart()
  return t.startsWith('//') || t.startsWith('#') || t.startsWith('/*') || t.startsWith('*')
}

export function fmtBytes(n: number): string {
  if (n < 1024) return `${n} B`
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`
  return `${(n / (1024 * 1024)).toFixed(1)} MB`
}
