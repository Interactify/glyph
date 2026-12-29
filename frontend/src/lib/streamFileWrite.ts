import { displayToolName } from './actionView'
import { shortPath } from './describeStep'

export type FileWriteKind = 'write' | 'append' | 'edit'
export type ActiveWriteField = 'path' | 'content' | 'find' | 'replace' | null

export type ParsedFileWrite = {
  tool: string
  kind: FileWriteKind
  path: string
  folder: string
  name: string
  content: string
  find: string
  replace: string
  activeField: ActiveWriteField
  lines: number
  addedLines: number
  removedLines: number
  bytes: number
}

const EDIT_TOOLS = new Set(['edit', 'edit_file', 'patch_file'])
const WRITE_TOOLS = new Set(['write', 'write_file', 'create_file', 'update_file'])
const APPEND_TOOLS = new Set(['append_file'])

const encoder = typeof TextEncoder !== 'undefined' ? new TextEncoder() : null

export function utf8Bytes(text: string): number {
  if (!text) return 0
  if (encoder) return encoder.encode(text).length
  return text.length
}

function countLines(text: string): number {
  if (!text) return 0
  let n = 1
  for (let i = 0; i < text.length; i++) {
    if (text.charCodeAt(i) === 10) n++
  }
  return n
}

/**
 * Single-pass streaming JSON top-level string extractor.
 *
 * Reads a partial JSON object (e.g. `{"action":"write","path":"a.ts","content":"const x = 1\n`)
 * without requiring closing quotes or braces. Properly decodes JSON escape sequences and stops
 * cleanly before an incomplete escape (`\` or `\u12`) at EOF so live streaming never flashes raw
 * backslashes. Never throws.
 */
export function extractPartialJsonStrings(raw: string): {
  values: Record<string, string>
  activeKey: string | null
} {
  const values: Record<string, string> = {}
  let activeKey: string | null = null
  const len = raw.length
  let i = 0

  const skipWs = () => {
    while (i < len) {
      const c = raw.charCodeAt(i)
      if (c === 32 || c === 9 || c === 10 || c === 13) i++
      else break
    }
  }

  const readString = (): { value: string; closed: boolean } => {
    // Assumes raw[i] === '"'
    i++
    let out = ''
    let start = i
    while (i < len) {
      const c = raw.charCodeAt(i)
      if (c === 34) { // '"'
        out += raw.slice(start, i)
        i++
        return { value: out, closed: true }
      }
      if (c === 92) { // '\\'
        out += raw.slice(start, i)
        if (i + 1 >= len) {
          // Incomplete escape at EOF — leave out the trailing backslash until next chunk arrives.
          i = len
          return { value: out, closed: false }
        }
        const esc = raw[i + 1]
        if (esc === 'u') {
          if (i + 6 > len) {
            // Incomplete \uXXXX at EOF
            i = len
            return { value: out, closed: false }
          }
          const hex = raw.slice(i + 2, i + 6)
          const code = parseInt(hex, 16)
          if (!Number.isNaN(code)) {
            out += String.fromCharCode(code)
            i += 6
            start = i
            continue
          }
        }
        switch (esc) {
          case '"': out += '"'; break
          case '\\': out += '\\'; break
          case '/': out += '/'; break
          case 'b': out += '\b'; break
          case 'f': out += '\f'; break
          case 'n': out += '\n'; break
          case 'r': out += '\r'; break
          case 't': out += '\t'; break
          default: out += esc; break
        }
        i += 2
        start = i
        continue
      }
      i++
    }
    out += raw.slice(start, i)
    return { value: out, closed: false }
  }

  const skipNonStringValue = (): boolean => {
    const startChar = raw[i]
    if (startChar === '{' || startChar === '[') {
      let depth = 0
      let inStr = false
      while (i < len) {
        const ch = raw[i]
        if (inStr) {
          if (ch === '\\') { i += 2; continue }
          if (ch === '"') inStr = false
          i++
          continue
        }
        if (ch === '"') { inStr = true; i++; continue }
        if (ch === '{' || ch === '[') depth++
        else if (ch === '}' || ch === ']') {
          depth--
          if (depth === 0) { i++; return true }
        }
        i++
      }
      return false
    }
    // Primitive (number, boolean, null)
    while (i < len) {
      const ch = raw[i]
      if (ch === ',' || ch === '}' || ch === ' ' || ch === '\t' || ch === '\n' || ch === '\r') {
        return true
      }
      i++
    }
    return false
  }

  skipWs()
  if (i >= len || raw[i] !== '{') return { values, activeKey }
  i++

  while (i < len) {
    skipWs()
    if (i >= len || raw[i] === '}') break
    if (raw[i] === ',') { i++; continue }
    if (raw[i] !== '"') break

    const key = readString()
    if (!key.closed) break
    skipWs()
    if (i >= len || raw[i] !== ':') break
    i++
    skipWs()
    if (i >= len) break

    if (raw[i] === '"') {
      const val = readString()
      values[key.value] = val.value
      if (!val.closed) {
        activeKey = key.value
        break
      }
    } else {
      if (!skipNonStringValue()) break
    }
  }

  return { values, activeKey }
}

function mapActiveField(key: string | null): ActiveWriteField {
  if (!key) return null
  if (key === 'path' || key === 'file_path' || key === 'filename') return 'path'
  if (key === 'content' || key === 'text' || key === 'code') return 'content'
  if (key === 'find' || key === 'old_text' || key === 'old_string' || key === 'search') return 'find'
  if (key === 'replace' || key === 'new_text' || key === 'new_string') return 'replace'
  return null
}

function splitPath(path: string): { folder: string; name: string } {
  if (!path) return { folder: '', name: '' }
  const norm = path.replace(/\\/g, '/')
  const idx = norm.lastIndexOf('/')
  if (idx < 0) return { folder: '', name: norm }
  return { folder: norm.slice(0, idx), name: norm.slice(idx + 1) || norm }
}

/**
 * Parse a streaming (possibly incomplete) file-writing tool call.
 * Returns null for non-write tools (e.g. `files` with `action: "read"` or `"list"`, or `shell`),
 * or before enough fields have arrived to know it is a write/append/edit.
 */
export function parseStreamingFileCall(tool: string, argsRaw: string): ParsedFileWrite | null {
  if (!tool) return null
  const base = displayToolName(tool).toLowerCase()
  const isFiles = base === 'files'
  const isKnownEdit = EDIT_TOOLS.has(base)
  const isKnownWrite = WRITE_TOOLS.has(base)
  const isKnownAppend = APPEND_TOOLS.has(base)
  if (!isFiles && !isKnownEdit && !isKnownWrite && !isKnownAppend) return null

  const { values, activeKey } = extractPartialJsonStrings(argsRaw || '')

  let kind: FileWriteKind | null = null
  if (isFiles) {
    const action = (values.action || '').toLowerCase()
    if (action === 'write') kind = 'write'
    else if (action === 'append') kind = 'append'
    else if (action === 'edit') kind = 'edit'
    else if (action === 'read' || action === 'list') return null
    else if (activeKey !== 'action') {
      // Action hasn't arrived yet (model emitted path/content before action): infer only from
      // write-specific fields so a `files read` never flashes as a write.
      if ('content' in values) kind = 'write'
      else if ('find' in values || 'replace' in values) kind = 'edit'
    }
  } else if (isKnownEdit) {
    kind = 'edit'
  } else if (isKnownAppend) {
    kind = 'append'
  } else if (isKnownWrite) {
    kind = 'write'
  }

  if (!kind) return null

  const path = values.path ?? values.file_path ?? values.filename ?? ''
  const content = values.content ?? values.text ?? values.code ?? ''
  const find = values.find ?? values.old_text ?? values.old_string ?? values.search ?? ''
  const replace = values.replace ?? values.new_text ?? values.new_string ?? ''

  // Wait until at least a path or body content has begun streaming so we never flash an empty card.
  if (!path && !content && !find && !replace) return null

  const { folder, name } = splitPath(path)
  const addedLines = kind === 'edit' ? countLines(replace) : countLines(content)
  const removedLines = kind === 'edit' ? countLines(find) : 0
  const body = kind === 'edit' ? replace : content

  return {
    tool,
    kind,
    path,
    folder,
    name,
    content,
    find,
    replace,
    activeField: mapActiveField(activeKey),
    lines: addedLines,
    addedLines,
    removedLines,
    bytes: utf8Bytes(body),
  }
}

/**
 * Parse a completed (or running) file-writing tool call's `args_raw` for rich rendering in
 * ToolAction / ActionDetail. Uses JSON.parse when complete and falls back to the streaming parser.
 */
export function parseCompletedFileWrite(tool: string, argsRaw?: string | null): ParsedFileWrite | null {
  if (!tool || !argsRaw) return null
  const base = displayToolName(tool).toLowerCase()
  const isFiles = base === 'files'
  const isKnownEdit = EDIT_TOOLS.has(base)
  const isKnownWrite = WRITE_TOOLS.has(base)
  const isKnownAppend = APPEND_TOOLS.has(base)
  if (!isFiles && !isKnownEdit && !isKnownWrite && !isKnownAppend) return null

  try {
    const obj = JSON.parse(argsRaw)
    if (obj && typeof obj === 'object' && !Array.isArray(obj)) {
      const a = obj as Record<string, unknown>
      let kind: FileWriteKind | null = null
      if (isFiles) {
        const act = typeof a.action === 'string' ? a.action.toLowerCase() : ''
        if (act === 'write' || act === 'append' || act === 'edit') kind = act
        else return null
      } else if (isKnownEdit) kind = 'edit'
      else if (isKnownAppend) kind = 'append'
      else if (isKnownWrite) kind = 'write'
      if (!kind) return null

      const str = (v: unknown) => (typeof v === 'string' ? v : '')
      const path = str(a.path) || str(a.file_path) || str(a.filename)
      const content = str(a.content) || str(a.text) || str(a.code)
      const find = str(a.find) || str(a.old_text) || str(a.old_string) || str(a.search)
      const replace = str(a.replace) || str(a.new_text) || str(a.new_string)
      if (!path && !content && !find && !replace) return null

      const { folder, name } = splitPath(path)
      const addedLines = kind === 'edit' ? countLines(replace) : countLines(content)
      const removedLines = kind === 'edit' ? countLines(find) : 0
      const body = kind === 'edit' ? replace : content
      return {
        tool,
        kind,
        path,
        folder,
        name,
        content,
        find,
        replace,
        activeField: null,
        lines: addedLines,
        addedLines,
        removedLines,
        bytes: utf8Bytes(body),
      }
    }
  } catch {
    // Fall back to streaming parser if args were truncated
  }
  return parseStreamingFileCall(tool, argsRaw)
}

/** One-line status text for RunningNow and SubagentRow while a file is actively streaming. */
export function describeStreamingWrite(w: ParsedFileWrite): string {
  const verb = w.kind === 'edit' ? 'editing' : w.kind === 'append' ? 'appending' : 'writing'
  const target = w.path ? shortPath(w.path) : 'file'
  if (w.kind === 'edit') {
    const parts: string[] = []
    if (w.addedLines > 0) parts.push(`+${w.addedLines}`)
    if (w.removedLines > 0) parts.push(`-${w.removedLines}`)
    return parts.length ? `${verb} ${target} · ${parts.join(' ')}` : `${verb} ${target}…`
  }
  if (w.lines > 0) return `${verb} ${target} · ${w.lines} ${w.lines === 1 ? 'line' : 'lines'}`
  return `${verb} ${target}…`
}

const EXT_LANG: Record<string, { lang: string | null; badge: string }> = {
  ts: { lang: 'typescript', badge: 'TS' },
  tsx: { lang: 'typescript', badge: 'TSX' },
  mts: { lang: 'typescript', badge: 'TS' },
  cts: { lang: 'typescript', badge: 'TS' },
  js: { lang: 'javascript', badge: 'JS' },
  jsx: { lang: 'javascript', badge: 'JSX' },
  mjs: { lang: 'javascript', badge: 'JS' },
  cjs: { lang: 'javascript', badge: 'JS' },
  py: { lang: 'python', badge: 'PY' },
  rs: { lang: 'rust', badge: 'RS' },
  go: { lang: 'go', badge: 'GO' },
  css: { lang: 'css', badge: 'CSS' },
  scss: { lang: 'scss', badge: 'SCSS' },
  less: { lang: 'less', badge: 'LESS' },
  html: { lang: 'xml', badge: 'HTML' },
  htm: { lang: 'xml', badge: 'HTML' },
  xml: { lang: 'xml', badge: 'XML' },
  svg: { lang: 'xml', badge: 'SVG' },
  json: { lang: 'json', badge: 'JSON' },
  jsonc: { lang: 'json', badge: 'JSON' },
  md: { lang: 'markdown', badge: 'MD' },
  markdown: { lang: 'markdown', badge: 'MD' },
  sh: { lang: 'bash', badge: 'SH' },
  bash: { lang: 'bash', badge: 'SH' },
  zsh: { lang: 'bash', badge: 'ZSH' },
  yml: { lang: 'yaml', badge: 'YAML' },
  yaml: { lang: 'yaml', badge: 'YAML' },
  toml: { lang: 'ini', badge: 'TOML' },
  ini: { lang: 'ini', badge: 'INI' },
  sql: { lang: 'sql', badge: 'SQL' },
  rb: { lang: 'ruby', badge: 'RB' },
  php: { lang: 'php', badge: 'PHP' },
  java: { lang: 'java', badge: 'JAVA' },
  kt: { lang: 'kotlin', badge: 'KT' },
  kts: { lang: 'kotlin', badge: 'KT' },
  swift: { lang: 'swift', badge: 'SWIFT' },
  c: { lang: 'c', badge: 'C' },
  h: { lang: 'c', badge: 'H' },
  cpp: { lang: 'cpp', badge: 'CPP' },
  cc: { lang: 'cpp', badge: 'CPP' },
  hpp: { lang: 'cpp', badge: 'HPP' },
  cs: { lang: 'csharp', badge: 'C#' },
  lua: { lang: 'lua', badge: 'LUA' },
  r: { lang: 'r', badge: 'R' },
  graphql: { lang: 'graphql', badge: 'GQL' },
  gql: { lang: 'graphql', badge: 'GQL' },
  diff: { lang: 'diff', badge: 'DIFF' },
  patch: { lang: 'diff', badge: 'PATCH' },
  gd: { lang: null, badge: 'GD' },
  tscn: { lang: null, badge: 'TSCN' },
  tres: { lang: null, badge: 'TRES' },
  txt: { lang: 'plaintext', badge: 'TXT' },
}

/** Infer highlight.js grammar + short display badge from a file path. */
export function langFromPath(path: string): { lang: string | null; badge: string } {
  if (!path) return { lang: null, badge: '' }
  const base = path.replace(/\\/g, '/').split('/').pop() || ''
  const lower = base.toLowerCase()
  if (lower === 'makefile' || lower === 'gnumakefile') return { lang: 'makefile', badge: 'MAKE' }
  if (lower === 'dockerfile') return { lang: 'bash', badge: 'DOCKER' }
  const dot = lower.lastIndexOf('.')
  if (dot < 0 || dot === lower.length - 1) return { lang: null, badge: '' }
  const ext = lower.slice(dot + 1)
  return EXT_LANG[ext] ?? { lang: null, badge: ext.toUpperCase().slice(0, 6) }
}
