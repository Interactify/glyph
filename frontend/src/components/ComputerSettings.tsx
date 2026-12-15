import { useCallback, useEffect, useState } from 'react'
import { api, type ComputerStatus } from '../lib/api'
import { confirmAction } from '../store/confirm'
import { Button } from './ui'

const mb = (n: number) => `${(n / 1e6).toFixed(1)} MB`

const PERMISSIONS = [
  {
    key: 'accessibility' as const,
    name: 'Accessibility',
    where: 'System Settings → Privacy & Security → Accessibility → turn on CuaDriver',
  },
  {
    key: 'screen_recording' as const,
    name: 'Screen Recording',
    where:
      'System Settings → Privacy & Security → Screen & System Audio Recording → turn on CuaDriver. ' +
      'Not listed? Click + and add /Applications/CuaDriver.app',
  },
]

/** One permission as the driver reports it: granted, not granted, or unknown — never guessed. */
function granted(v: boolean | null | undefined): string {
  if (v === true) return '✓ granted'
  if (v === false) return '✗ not granted'
  return 'unknown'
}

/** Computer use: install Cua Driver (only after the person sees what is downloaded), and which
 *  macOS permissions it has. Glyph cannot grant them; this says where the person does. */
export function ComputerSettings() {
  const [status, setStatus] = useState<ComputerStatus | null>(null)
  const [checkFailed, setCheckFailed] = useState(false)
  const [actionError, setActionError] = useState<string | null>(null)
  const refresh = useCallback(async () => {
    try {
      setStatus(await api.computerStatus())
      setCheckFailed(false)
    } catch {
      setCheckFailed(true)          // keep the last known status: a failed poll must not erase it
    }
  }, [])
  useEffect(() => { void refresh() }, [refresh])
  const installing = status?.state === 'installing'
  useEffect(() => {
    if (!installing) return
    const t = setInterval(() => { void refresh() }, 2000)
    return () => clearInterval(t)
  }, [installing, refresh])

  const install = async () => {
    setActionError(null)
    let plan
    try {
      plan = await api.computerInstallPlan()
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e))
      return
    }
    if (!plan.ok) {
      setActionError(plan.error)
      return
    }
    const ok = await confirmAction({
      title: 'Install Cua Driver?',
      body:
        `Downloads ${plan.asset} (${mb(plan.size)}) from ${plan.url}. Checks its SHA-256 ` +
        `(${plan.sha256.slice(0, 12)}…) against the checksum Cua publishes, verifies the app's code ` +
        'signature, and installs CuaDriver.app into /Applications. Nothing else: no PATH change, no ' +
        'background service, no telemetry. The AGPL perception extension is never installed.',
      confirmLabel: 'Install',
    })
    if (!ok) return
    try {
      setStatus(await api.computerInstall(plan.sha256))
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e))
    }
    await refresh()
  }

  const showPrompts = async () => {
    try {
      const res = await api.computerRequestPermissions()
      setActionError(res.ok ? null : (res.error ?? 'Could not show the prompts'))
    } catch (e) {
      setActionError(e instanceof Error ? e.message : String(e))
    }
  }

  const s = status
  let line = 'Checking Cua Driver…'
  if (s?.state === 'unsupported') line = 'Computer use needs macOS 14 or later.'
  if (s?.state === 'not_installed') line = 'Cua Driver is not installed.'
  if (s?.state === 'installing')
    line = `Installing (${s.phase}) — ${(s.bytes_done / 1e6).toFixed(1)} of ${mb(s.bytes_total)}.`
  if (s?.state === 'installed' && s.installed)
    line = `Installed — CuaDriver.app ${s.installed.version ?? ''} (${s.installed.by_glyph ? 'by Glyph' : 'found on this Mac'}).`
  if (s?.state === 'failed') line = s.error ?? 'The install failed.'

  return (
    <div className="space-y-2">
      <div className="text-sm" role="status">{line}</div>
      {checkFailed && <div className="text-xs text-[var(--danger)]">Could not reach Glyph — retrying</div>}
      {actionError && <div className="text-xs text-[var(--danger)]">{actionError}</div>}
      {(s?.state === 'not_installed' || s?.state === 'failed') && (
        <div className="flex gap-2">
          <Button variant="subtle" onClick={install}>Install Cua Driver</Button>
        </div>
      )}
      {s?.state === 'installed' && (
        <div className="space-y-1.5">
          {PERMISSIONS.map((p) => {
            const v = s.permissions?.[p.key]
            return (
              <div key={p.key} className="text-xs" data-testid={`perm-${p.key}`}>
                <span className="font-medium">{p.name}</span>{' '}
                <span className={v === true ? 'text-[var(--accent)]' : v === false ? 'text-[var(--danger)]' : 'text-[var(--faint)]'}>
                  {granted(v)}
                </span>
                <div className="text-[var(--faint)]">{p.where}</div>
              </div>
            )
          })}
          <p className="text-[10px] text-[var(--faint)]">
            After changing either, quit CuaDriver (its menu-bar item) and press Check again.
          </p>
          <div className="flex gap-2">
            <Button variant="subtle" onClick={() => void refresh()}>Check again</Button>
            <Button variant="ghost" onClick={showPrompts}>Show the macOS prompts</Button>
          </div>
        </div>
      )}
      <p className="text-[10px] text-[var(--faint)]">
        Glyph asks you before it operates each app, once per conversation. It never operates apps in
        autopilot, scheduled or other unattended runs.
      </p>
      <p className="text-[10px] text-[var(--faint)]">
        Screenshots of the approved app are kept with the session, on this Mac, like the browser's — and
        deleted with it. Only the approved app's window is ever pictured, never the whole screen.
      </p>
    </div>
  )
}
