import { useEffect, useState } from 'react'
import { useCrons } from '../store/crons'
import { useToasts } from '../store/toasts'
import { api, type Cron, type RhythmPreview } from '../lib/api'
import { EmptyState } from './EmptyState'
import { RowMenu } from './RowMenu'
import { Button, CARD, INPUT, PanelHeader, ROW } from './ui'

// Schedules are said in words ("every Monday morning", "hver fredag kl. 16") and parsed by the
// server, in code: the preview shows how the words read — a time they did not say is assumed out
// loud, and a frequency they did not say is never guessed. Interval crons made before read as before.

export function fmtInterval(sec: number): string {
  if (sec % 3600 === 0) return `every ${sec / 3600} h`
  if (sec % 60 === 0) return `every ${sec / 60} min`
  return `every ${sec}s`
}

function nextRun(c: Cron): string {
  if (c.next_run_local) return c.next_run_local
  if (!c.next_run) return ''
  return new Date(c.next_run * 1000).toLocaleString()
}

/** The live reading of the words as they are typed. */
function usePreview(words: string): RhythmPreview | null {
  const [preview, setPreview] = useState<RhythmPreview | null>(null)
  useEffect(() => {
    const w = words.trim()
    if (!w) { setPreview(null); return }
    let live = true
    const t = setTimeout(() => {
      api.parseCronWords(w).then((p) => { if (live) setPreview(p) }).catch(() => { if (live) setPreview(null) })
    }, 250)
    return () => { live = false; clearTimeout(t) }
  }, [words])
  return preview
}

export function CronPanel({ projectId }: { projectId: string | null }) {
  const crons = useCrons((s) => s.crons)
  const load = useCrons((s) => s.load)
  const [text, setText] = useState('')
  const [words, setWords] = useState('')
  const preview = usePreview(words)

  useEffect(() => {
    if (projectId) load(projectId)
  }, [projectId, load])

  const ready = Boolean(text.trim() && words.trim() && preview?.ok)
  const add = async () => {
    if (!ready) return
    const err = await useCrons.getState().createInWords(text.trim(), words.trim())
    if (err) { useToasts.getState().push(err, 'error'); return }
    setText('')
    setWords('')
  }
  const runNow = async (id: string) => {
    const err = await useCrons.getState().runNow(id)
    useToasts.getState().push(err || 'Started — it runs as a new session', err ? 'error' : 'success')
  }

  const input = `${INPUT} px-2 py-1 text-[13px]`

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Cron jobs — recurring tasks for the agent" />

      <div className="p-4 space-y-4">
        <div className={`${CARD} space-y-2 p-2`}>
          <input
            className={`w-full ${input}`}
            placeholder="Task to run on a schedule…"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
          <label className="block">
            <span className="mb-1 block text-[11px] text-[var(--muted)]">When — in your words</span>
            <input
              className={`w-full ${input}`}
              placeholder="every Monday morning · hver fredag kl. 16 · every 2 hours"
              value={words}
              onChange={(e) => setWords(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && add()}
            />
          </label>
          {preview && (
            <div data-preview="" className="text-[12px]">
              {preview.ok ? (
                <>
                  <div className="text-[var(--text)]">{preview.describe}</div>
                  {preview.next_runs[0] && (
                    <div className="sys text-[11px] text-[var(--faint)]">next: {preview.next_runs[0]}</div>
                  )}
                </>
              ) : (
                <div className="text-[var(--warn)]">The words do not say {preview.missing} — say it in your own words.</div>
              )}
            </div>
          )}
          <div className="flex justify-end">
            <Button onClick={add} disabled={!ready}>Add</Button>
          </div>
        </div>

        {crons.length === 0 && (
          <EmptyState title="No schedules yet"
            hint="Say when in your own words — daily reports, nightly checks, ideas every Monday morning." />
        )}
        <ul className="space-y-1">
          {crons.map((c) => (
            <li key={c.id} data-cron-row={c.id} className={`${ROW} flex items-center gap-2 text-[13px] px-2 py-1.5`}>
              <div className="flex-1 min-w-0">
                <div className={c.enabled ? '' : 'text-[var(--faint)]'}>
                  {c.words ? `“${c.words}”` : fmtInterval(c.interval_seconds)}
                  {c.work && c.work !== 'task' && <span className="ml-2 text-[11px] text-[var(--accent-2)]">{c.work}</span>}
                  {!c.enabled && <span className="ml-2 text-[11px]">paused</span>}
                </div>
                {c.task_text && <div className="text-[12px] text-[var(--muted)] truncate">{c.task_text}</div>}
                {c.describe && <div className="text-[11px] text-[var(--faint)]">{c.describe}</div>}
              </div>
              {c.enabled ? (
                <span className="sys text-xs text-[var(--faint)]" title="Next run">{nextRun(c)}</span>
              ) : null}
              {/* Run now, pause and delete are the person's decisions: the row's menu. */}
              <RowMenu label="Schedule actions" actions={[
                { key: 'run', label: 'Run now', icon: 'play', onSelect: () => { void runNow(c.id) } },
                { key: 'pause', label: c.enabled ? 'Pause' : 'Resume', icon: c.enabled ? 'stop' : 'cron',
                  onSelect: () => { void useCrons.getState().toggle(c) } },
                { key: 'delete', label: 'Delete', icon: 'delete', danger: true,
                  onSelect: () => { void useCrons.getState().remove(c.id) } },
              ]} />
            </li>
          ))}
        </ul>
      </div>
    </main>
  )
}
