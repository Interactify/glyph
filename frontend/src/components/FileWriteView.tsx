import { memo, useEffect, useMemo, useRef, useState } from 'react'
import { highlightHtml, useGrammar } from '../lib/highlight'
import { fmtBytes } from '../lib/fileCockpit'
import { langFromPath, type FileWriteKind, type ParsedFileWrite } from '../lib/streamFileWrite'
import { CopyBtn } from './CopyBtn'
import { Icon } from './Icon'

const MAX_LINES = 2000
const LIVE_HIGHLIGHT_CAP = 24_000

const KIND_STYLE: Record<FileWriteKind, { label: string; bg: string; color: string; border: string }> = {
  write: {
    label: 'WRITE',
    bg: 'var(--accent-soft)',
    color: 'var(--accent)',
    border: 'var(--border-soft)',
  },
  append: {
    label: 'APPEND',
    bg: 'var(--info-bg)',
    color: 'var(--info)',
    border: 'var(--info-border)',
  },
  edit: {
    label: 'EDIT',
    bg: 'var(--warn-bg)',
    color: 'var(--warn)',
    border: 'var(--warn-border)',
  },
}

/**
 * Syntax-highlighted code viewer with a pixel-aligned line-number gutter, or a colored
 * unified diff view for `edit` operations. Shared by live streaming cards, completed tool
 * details, and the IDE cockpit preview so file writes look great everywhere.
 */
export const FileCodeView = memo(function FileCodeView({
  file,
  live = false,
  maxHeightClass = 'max-h-72',
  fillHeight = false,
}: {
  file: ParsedFileWrite
  live?: boolean
  maxHeightClass?: string
  fillHeight?: boolean
}) {
  const scrollRef = useRef<HTMLDivElement>(null)
  const pinnedRef = useRef(true)

  const { lang } = useMemo(() => langFromPath(file.path), [file.path])
  const grammarReady = useGrammar(lang)

  // Track whether the user is near the bottom so auto-scroll follows live streaming
  // without yanking someone who scrolled up to inspect earlier lines.
  const onScroll = () => {
    const el = scrollRef.current
    if (!el) return
    pinnedRef.current = el.scrollHeight - el.scrollTop - el.clientHeight < 36
  }

  useEffect(() => {
    if (!live || !pinnedRef.current) return
    const el = scrollRef.current
    if (el) el.scrollTop = el.scrollHeight
  }, [live, file.content, file.find, file.replace])

  const heightCls = fillHeight ? 'flex-1 min-h-0' : maxHeightClass

  if (file.kind === 'edit') {
    const findLines = file.find ? file.find.split('\n') : []
    const replaceLines = file.replace ? file.replace.split('\n') : []
    const truncatedFind = findLines.length > MAX_LINES
    const truncatedReplace = replaceLines.length > MAX_LINES
    const shownFind = truncatedFind ? findLines.slice(0, MAX_LINES) : findLines
    const shownReplace = truncatedReplace ? replaceLines.slice(0, MAX_LINES) : replaceLines
    const cursorOnFind = live && file.activeField === 'find'
    const cursorOnReplace = live && (file.activeField === 'replace' || (!cursorOnFind && replaceLines.length > 0))

    return (
      <div
        ref={scrollRef}
        onScroll={onScroll}
        data-file-diff=""
        className={`${heightCls} overflow-auto bg-[var(--rail)] font-mono text-[11px] leading-[1.6] select-text`}
      >
        {shownFind.length === 0 && shownReplace.length === 0 ? (
          <div className="px-3 py-2 text-[var(--faint)]">
            {live ? (
              <span className="glyph-shimmer">
                preparing edit…
                <span aria-hidden="true" className="g-cursor ml-1 text-[var(--accent)]" />
              </span>
            ) : (
              '(empty edit)'
            )}
          </div>
        ) : (
          <div className="min-w-max py-1.5">
            {shownFind.map((ln, i) => {
              const isLast = i === shownFind.length - 1
              return (
                <div
                  key={`f-${i}`}
                  data-diff-line="removed"
                  className="flex px-2"
                  style={{ background: 'color-mix(in srgb, var(--danger) 10%, transparent)' }}
                >
                  <span
                    aria-hidden="true"
                    className="sys w-5 shrink-0 select-none text-center font-semibold"
                    style={{ color: 'var(--danger)' }}
                  >
                    -
                  </span>
                  <span className="whitespace-pre pr-3" style={{ color: 'var(--text)' }}>
                    {ln || ' '}
                    {cursorOnFind && isLast && (
                      <span aria-hidden="true" className="g-cursor text-[var(--danger)]" />
                    )}
                  </span>
                </div>
              )
            })}
            {truncatedFind && (
              <div className="px-3 py-0.5 text-[10px] text-[var(--faint)]">
                … {findLines.length - MAX_LINES} more removed lines
              </div>
            )}
            {shownReplace.map((ln, i) => {
              const isLast = i === shownReplace.length - 1
              return (
                <div
                  key={`r-${i}`}
                  data-diff-line="added"
                  className="flex px-2"
                  style={{ background: 'color-mix(in srgb, var(--success) 10%, transparent)' }}
                >
                  <span
                    aria-hidden="true"
                    className="sys w-5 shrink-0 select-none text-center font-semibold"
                    style={{ color: 'var(--success)' }}
                  >
                    +
                  </span>
                  <span className="whitespace-pre pr-3" style={{ color: 'var(--text)' }}>
                    {ln || ' '}
                    {cursorOnReplace && isLast && (
                      <span aria-hidden="true" className="g-cursor text-[var(--success)]" />
                    )}
                  </span>
                </div>
              )
            })}
            {truncatedReplace && (
              <div className="px-3 py-0.5 text-[10px] text-[var(--faint)]">
                … {replaceLines.length - MAX_LINES} more added lines
              </div>
            )}
          </div>
        )}
      </div>
    )
  }

  // Write / Append code view with aligned line-number gutter + syntax highlighting.
  const allLines = useMemo(() => (file.content ? file.content.split('\n') : []), [file.content])
  const truncated = allLines.length > MAX_LINES
  const shownText = useMemo(
    () => (truncated ? allLines.slice(0, MAX_LINES).join('\n') : file.content),
    [truncated, allLines, file.content],
  )
  const shownLineCount = truncated ? MAX_LINES : allLines.length

  const allowHighlight = grammarReady && !!lang && (!live || shownText.length <= LIVE_HIGHLIGHT_CAP)
  const highlighted = useMemo(
    () => (allowHighlight && lang && shownText ? highlightHtml(lang, shownText) : null),
    [allowHighlight, lang, shownText],
  )

  const gutter = useMemo(() => {
    if (shownLineCount === 0) return ''
    const nums: string[] = new Array(shownLineCount)
    for (let i = 0; i < shownLineCount; i++) nums[i] = String(i + 1)
    return nums.join('\n')
  }, [shownLineCount])

  return (
    <div
      ref={scrollRef}
      onScroll={onScroll}
      data-file-code=""
      className={`${heightCls} overflow-auto bg-[var(--rail)] font-mono text-[11px] leading-[1.6] select-text`}
    >
      {shownLineCount === 0 ? (
        <div className="px-3 py-2 text-[var(--faint)]">
          {live ? (
            <span className="glyph-shimmer">
              {file.activeField === 'path' ? 'choosing path…' : 'starting file…'}
              <span aria-hidden="true" className="g-cursor ml-1 text-[var(--accent)]" />
            </span>
          ) : (
            '(empty file)'
          )}
        </div>
      ) : (
        <div className="flex min-w-max">
          <pre
            aria-hidden="true"
            className="sys m-0 shrink-0 select-none border-r border-[var(--border)] px-2.5 py-2 text-right text-[var(--faint)]"
          >
            {gutter}
          </pre>
          <pre className="m-0 flex-1 py-2 pl-3 pr-4 whitespace-pre text-[var(--text)]">
            {highlighted != null ? (
              <code
                className={lang ? `hljs language-${lang}` : 'hljs'}
                dangerouslySetInnerHTML={{ __html: highlighted }}
              />
            ) : (
              <code>{shownText}</code>
            )}
            {live && <span aria-hidden="true" className="g-cursor text-[var(--accent)]" />}
          </pre>
        </div>
      )}
      {truncated && (
        <div className="border-t border-[var(--border)] px-3 py-1 text-[10px] text-[var(--faint)]">
          Showing the first {MAX_LINES.toLocaleString('en')} of {allLines.length.toLocaleString('en')} lines — copy takes all of it.
        </div>
      )}
    </div>
  )
})

/**
 * Live streaming file-write card rendered while Slipstream / the LLM is actively generating
 * a file write, append, or edit tool call. Expanded by default so the user can watch code
 * stream in line-by-line, with a collapse toggle, live line/byte stats, and copy button.
 */
export const LiveFileWriteCard = memo(function LiveFileWriteCard({
  file,
  subagentLabel,
  onOpenSubagent,
}: {
  file: ParsedFileWrite
  /** When shown in the main conversation on behalf of a background sub-agent. */
  subagentLabel?: string
  onOpenSubagent?: () => void
}) {
  const [expanded, setExpanded] = useState(true)
  const kindMeta = KIND_STYLE[file.kind]
  const { badge } = useMemo(() => langFromPath(file.path), [file.path])
  const copyText = file.kind === 'edit' ? file.replace || file.find : file.content
  const accentColor = subagentLabel ? 'var(--purple)' : 'var(--accent)'

  const statusWhisper =
    file.activeField === 'path'
      ? 'Resolving file path…'
      : file.kind === 'edit'
        ? file.activeField === 'find'
          ? 'Locating lines to replace…'
          : 'Streaming replacement…'
        : file.kind === 'append'
          ? 'Streaming appended lines…'
          : 'Streaming file content…'

  return (
    <div
      data-live-file-write={file.kind}
      className="g-arrive max-w-[760px] min-w-0 border border-[var(--border-soft)] bg-[var(--panel)] overflow-hidden"
      style={{ borderLeftWidth: 2, borderLeftColor: accentColor }}
    >
      {subagentLabel && (
        <div className="flex items-center gap-1.5 border-b border-[var(--border)] bg-[var(--bg)] px-2.5 py-1 text-[10.5px]">
          <span aria-hidden="true" className="text-[var(--purple)]">◆</span>
          {onOpenSubagent ? (
            <button
              type="button"
              onClick={onOpenSubagent}
              className="truncate text-left text-[var(--muted)] hover:text-[var(--text)]"
              title="Open this sub-agent's thread"
            >
              {subagentLabel}
            </button>
          ) : (
            <span className="truncate text-[var(--muted)]">{subagentLabel}</span>
          )}
          <span className="sys ml-auto shrink-0 text-[10px] text-[var(--faint)]">sub-agent</span>
        </div>
      )}

      {/* Header bar with live scan band */}
      <div className="g-scan flex items-center gap-2 px-2.5 py-1.5 text-xs min-w-0">
        <span
          aria-hidden="true"
          className="g-blink inline-block h-2 w-2 shrink-0"
          style={{ background: accentColor }}
        />
        <span
          className="sys shrink-0 border px-1.5 py-0.5 text-[9.5px] font-semibold tracking-wider uppercase"
          style={{ background: kindMeta.bg, color: kindMeta.color, borderColor: kindMeta.border }}
        >
          {kindMeta.label}
        </span>
        <Icon name="file" size={12} className="shrink-0 text-[var(--faint)]" />
        <button
          type="button"
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          title={file.path || 'Streaming file'}
          className="flex min-w-0 flex-1 items-baseline gap-0 text-left font-mono text-[11.5px] hover:text-[var(--text)]"
        >
          {file.folder && (
            <span className="truncate text-[var(--faint)]">{file.folder}/</span>
          )}
          <span className="shrink-0 font-semibold text-[var(--text)]">
            {file.name || (file.path ? file.path : '…')}
          </span>
        </button>

        {badge && (
          <span className="sys hidden sm:inline-block shrink-0 border border-[var(--border)] px-1 py-0.5 text-[9.5px] text-[var(--faint)]">
            {badge}
          </span>
        )}

        <span className="sys shrink-0 text-[10.5px] text-[var(--muted)]">
          {file.kind === 'edit' ? (
            <span className="inline-flex items-center gap-1.5">
              {file.addedLines > 0 && <span style={{ color: 'var(--success)' }}>+{file.addedLines}</span>}
              {file.removedLines > 0 && <span style={{ color: 'var(--danger)' }}>-{file.removedLines}</span>}
            </span>
          ) : (
            <>
              {file.lines} {file.lines === 1 ? 'line' : 'lines'}
              {file.bytes > 0 && <span className="text-[var(--faint)]"> · {fmtBytes(file.bytes)}</span>}
            </>
          )}
        </span>

        {copyText && <CopyBtn text={copyText} title="Copy streamed code" />}
        <button
          type="button"
          aria-label={expanded ? 'Collapse live file preview' : 'Expand live file preview'}
          aria-expanded={expanded}
          onClick={() => setExpanded((v) => !v)}
          className="shrink-0 px-0.5 text-[var(--faint)] hover:text-[var(--text)]"
        >
          {expanded ? '▾' : '▸'}
        </button>
      </div>

      {/* Live streaming code / diff body */}
      {expanded && (
        <>
          <div className="border-t border-[var(--border)]">
            <FileCodeView file={file} live />
          </div>
          <div className="sys flex items-center justify-between gap-2 border-t border-[var(--border)] bg-[var(--panel)] px-2.5 py-1 text-[10px] text-[var(--faint)]">
            <span className="glyph-shimmer truncate">{statusWhisper}</span>
            <span className="shrink-0">
              {badge ? `${badge} · ` : ''}
              {file.kind === 'edit' ? `-${file.removedLines} +${file.addedLines}` : `Ln ${file.lines}`}
            </span>
          </div>
        </>
      )}
    </div>
  )
})
