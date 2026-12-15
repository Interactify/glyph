import { useEffect, useState } from 'react'
import { useSessionState, fileCounts, type FileWrite } from '../store/sessionState'
import { useBlueprint } from '../store/blueprint'
import { RunningAtOnce } from './RunningAtOnce'
import { formatElapsed, groupByFolder, taskProgress, capPreview, isCommentLine, fmtBytes } from '../lib/fileCockpit'

// Ticks once a second while running; freezes when running goes false (interval stops → `now` frozen).
function useElapsed(startedAt: number, running: boolean): number {
  const [now, setNow] = useState(() => Date.now())
  useEffect(() => {
    if (!running) return
    setNow(Date.now())
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [running, startedAt])
  return startedAt ? Math.max(0, now - startedAt) : 0
}

function statusMark(status: FileWrite['status']): { glyph: string; color: string } {
  if (status === 'done') return { glyph: '✓', color: 'var(--success)' }
  if (status === 'error') return { glyph: '✗', color: 'var(--danger)' }
  return { glyph: '', color: 'var(--accent)' }
}

// ── File preview (monospace, comment lines dimmed, long files capped) ──────────
function Preview({ file }: { file: FileWrite | null }) {
  if (!file) {
    return <div style={{ color: 'var(--faint)', fontSize: 11, padding: '10px 12px' }}>Select a file to preview.</div>
  }
  const lines = capPreview(file.content).split('\n')
  return (
    <div style={{ overflow: 'auto', height: '100%', background: 'var(--bg)' }}>
      <div style={{ padding: '6px 10px', borderBottom: '1px solid var(--border-soft)', fontSize: 10.5,
                    color: 'var(--muted)', position: 'sticky', top: 0,
                    background: 'var(--bg)' }}>
        {file.path}
      </div>
      <pre style={{ margin: 0, padding: '8px 10px', fontSize: 11,
                    lineHeight: 1.55, whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
        {lines.map((ln, i) => (
          <div key={i} style={{ color: isCommentLine(ln) ? 'var(--faint)' : 'var(--text)' }}>{ln || ' '}</div>
        ))}
      </pre>
    </div>
  )
}

export function IdeCockpit({ sessionId, running }: { sessionId: string; running: boolean }) {
  const files           = useSessionState((s) => s.get(sessionId).files)
  const runStartedAt    = useSessionState((s) => s.get(sessionId).runStartedAt)
  const currentActivity = useSessionState((s) => s.get(sessionId).currentActivity)
  const streamBuffer    = useSessionState((s) => s.get(sessionId).streamBuffer)
  const nodes = useBlueprint((s) => s.nodes)

  const [selected, setSelected] = useState<number | null>(null)
  const elapsed = useElapsed(runStartedAt, running)
  const { count } = fileCounts(files)
  const groups = groupByFolder(files)
  const prog = taskProgress(nodes, currentActivity?.node_id ?? null)

  // Default selection follows the current writing file (or the last one) until the user clicks.
  const writingIx = files.findIndex((f) => f.status === 'writing')
  const defaultIx = writingIx >= 0 ? writingIx : files.length - 1
  const sel = selected ?? defaultIx
  const previewFile = files[sel] ?? null

  return (
    <div style={{ display: 'flex', flexDirection: 'column', minWidth: 0, height: '100%' }}>
      {/* Header — progress pulse */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 8, padding: '8px 12px',
                    borderBottom: '1px solid var(--border-soft)', flexWrap: 'wrap' }}>
        {/* A square, as every live mark in Terminal Night; it pulses through g-pulse so the
            person's Motion setting reaches it (redesign A2 Task 5). */}
        <span aria-hidden data-pulse={running ? 'true' : 'false'} className={running ? 'g-pulse' : undefined}
              style={{ width: 8, height: 8, background: 'var(--accent)', flexShrink: 0 }} />
        <span style={{ fontWeight: 650, fontSize: 12.5, color: 'var(--text)' }}>
          {currentActivity?.title || (running ? 'Writing files…' : 'Files')}
        </span>
        <RunningAtOnce sessionId={sessionId} />
        <span style={{ color: 'var(--faint)', fontSize: 11 }}>
          {prog ? `· task ${prog.n}/${prog.m} ` : ''}· {count} files · {formatElapsed(elapsed)}
        </span>
      </div>

      {/* Body — file tree | preview */}
      <div style={{ display: 'grid', gridTemplateColumns: '180px 1fr', flex: 1, minHeight: 0 }}>
        {/* File tree */}
        <div style={{ overflowY: 'auto', borderRight: '1px solid var(--border-soft)', padding: '8px 6px', minWidth: 0 }}>
          {groups.length === 0 ? (
            <div style={{ color: 'var(--faint)', fontSize: 11, padding: '2px 6px' }}>
              {running ? 'Waiting for the first file…' : 'No files yet.'}
            </div>
          ) : groups.map((g) => (
            <div key={g.folder || '(root)'} style={{ marginBottom: 6 }}>
              <div className="eyebrow" style={{ padding: '0 6px 2px' }}>{g.folder || '/'}</div>
              {g.files.map((f) => {
                const ix = files.indexOf(f)
                const mark = statusMark(f.status)
                const isSel = ix === sel
                const isWriting = f.status === 'writing'
                return (
                  <button key={ix} type="button" data-file-status={f.status} onClick={() => setSelected(ix)}
                    className="g-row"
                    style={{ display: 'flex', alignItems: 'center', gap: 6, width: '100%', textAlign: 'left',
                             border: `1px solid ${isSel ? 'var(--border-soft)' : 'transparent'}`, padding: '3px 6px', cursor: 'pointer',
                             background: isSel ? 'var(--border)' : 'transparent',
                             fontSize: 11,
                             color: isWriting ? 'var(--accent)' : f.status === 'error' ? 'var(--danger)' : 'var(--text)',
                             fontWeight: isWriting ? 650 : 400 }}>
                    {isWriting ? (
                      <span aria-hidden data-pulse="true" className="g-pulse" style={{ width: 6, height: 6,
                        background: 'var(--accent)', flexShrink: 0 }} />
                    ) : (
                      <span style={{ color: mark.color, width: 8, flexShrink: 0 }}>{mark.glyph}</span>
                    )}
                    <span style={{ flex: 1, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{f.name}</span>
                    {f.status === 'done' && (
                      <span style={{ color: 'var(--faint)', fontSize: 9.5, flexShrink: 0 }}>{fmtBytes(f.bytes)}</span>
                    )}
                  </button>
                )
              })}
            </div>
          ))}
        </div>

        {/* Preview */}
        <Preview file={previewFile} />
      </div>

      {/* Stream ticker — the primary "still alive" signal during gaps between writes */}
      <div style={{ borderTop: '1px solid var(--border-soft)', padding: '7px 12px', maxHeight: 84,
                    overflow: 'hidden', display: 'flex', flexDirection: 'column', justifyContent: 'flex-end',
                    background: 'var(--panel)' }}>
        <div style={{ fontSize: 10.5, lineHeight: 1.5,
                      whiteSpace: 'pre-wrap', wordBreak: 'break-word' }}>
          {streamBuffer ? (
            <>
              <span className={running ? 'glyph-shimmer' : undefined} style={running ? undefined : { color: 'var(--faint)' }}>
                {streamBuffer.split('\n').slice(-4).join('\n').trim()}
              </span>
              {running && <span aria-hidden className="g-cursor" style={{ color: 'var(--accent)' }} />}
            </>
          ) : running ? (
            <span style={{ color: 'var(--faint)' }}>generating…</span>
          ) : null}
        </div>
      </div>
    </div>
  )
}
