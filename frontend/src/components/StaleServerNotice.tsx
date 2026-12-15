import { useEffect, useState } from 'react'
import { api, type UiBuild } from '../lib/api'
import { Button } from './ui'

const EVERY_MS = 60_000
const BUILD_POLL_MS = 1_000

const BAR = 'bg-[var(--warning-bg)] text-[var(--warning)] text-xs text-center py-1 px-3 border-b border-[var(--warning)]'

/**
 * "Restart Glyph" when the backend on disk is not the backend running (`/api/version` → `stale`),
 * and "rebuild the interface" when the served build is older than the frontend on disk (`ui_stale`).
 *
 * The two go stale independently. A merge after start leaves the server on old code, so a new route
 * answers 405 (the Changes tab's Discard said "Nothing was discarded"). And the interface is the
 * frontend/dist build, which nothing rebuilt: four features merged while it stayed a day old, so a
 * generated video had no player — and nothing on screen said why.
 */
export function StaleServerNotice({ connected, servesBuild = import.meta.env.PROD }: {
  connected: boolean
  /** The page is the built interface (frontend/dist). Under `npm run dev` Vite serves the sources
   *  live, so how old dist is says nothing about what is on screen — and asking to rebuild it
   *  after every merge was a nag about a file the window never loads (2026-10-09). */
  servesBuild?: boolean
}) {
  const [stale, setStale] = useState<{ loaded: string; commit: string } | null>(null)
  const [uiStale, setUiStale] = useState(false)
  const [build, setBuild] = useState<UiBuild | null>(null)
  useEffect(() => {
    if (!connected) return
    let live = true
    const check = () => {
      api.version().then((v) => {
        if (!live) return
        setStale(v.stale ? { loaded: v.loaded ?? '', commit: v.commit } : null)
        setUiStale(servesBuild && !!v.ui_stale)
        // A rebuild another tab started: follow it here too rather than offer a second one.
        if (servesBuild && v.ui_rebuilding) setBuild((b) => b ?? { state: 'running', started_at: null, finished_at: null, error: null, tail: [] })
      }).catch(() => {})
    }
    check()
    const id = setInterval(check, EVERY_MS)
    return () => { live = false; clearInterval(id) }
  }, [connected, servesBuild])

  const running = build?.state === 'running'
  useEffect(() => {
    if (!running) return
    let live = true
    const id = setInterval(() => {
      api.uiBuild().then((b) => { if (live) setBuild(b) }).catch(() => {})
    }, BUILD_POLL_MS)
    return () => { live = false; clearInterval(id) }
  }, [running])

  const rebuild = async () => {
    try {
      const r = await api.rebuildUi()
      // Refused because one already runs: that one is the answer, follow it.
      setBuild(r.ok || r.state === 'running' ? r : { ...r, state: 'failed' })
    } catch {
      setBuild({ state: 'failed', started_at: null, finished_at: null, error: 'Glyph did not answer', tail: [] })
    }
  }

  if (!connected) return null
  const showUi = uiStale || build !== null
  if (!stale && !showUi) return null
  return (
    <>
      {stale && (
        <div role="status" data-testid="stale-server" className={BAR}>
          ⚠ Glyph has been updated since it started (running <code className="sys">{stale.loaded}</code>, installed{' '}
          <code className="sys">{stale.commit}</code>). Restart Glyph — until then, new buttons may not work.
        </div>
      )}
      {showUi && (
        <div role="status" data-testid="stale-ui" className={`${BAR} flex items-center justify-center gap-2 flex-wrap`}>
          <UiBuildLine build={build} onRebuild={rebuild} />
        </div>
      )}
    </>
  )
}

function UiBuildLine({ build, onRebuild }: { build: UiBuild | null; onRebuild: () => unknown }) {
  const last = build?.tail.filter((l) => l.trim()).at(-1)
  if (build?.state === 'running') {
    return <span>Rebuilding the interface…{last && <code className="sys ml-2 opacity-70">{last}</code>}</span>
  }
  if (build?.state === 'done') {
    return (
      <>
        <span>The interface is rebuilt — reload to use it.</span>
        <Button variant="warn" onClick={() => window.location.reload()}>Reload</Button>
      </>
    )
  }
  if (build?.state === 'failed') {
    return (
      <>
        <span>The rebuild failed: {build.error}{last && <code className="sys ml-2">{last}</code>}</span>
        <Button variant="subtle" onClick={onRebuild}>Try again</Button>
      </>
    )
  }
  return (
    <>
      <span>⚠ The interface is older than the code — rebuild it to see what was added since.</span>
      <Button variant="warn" onClick={onRebuild}>Rebuild</Button>
    </>
  )
}
