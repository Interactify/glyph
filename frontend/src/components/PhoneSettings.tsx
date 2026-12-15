import { useCallback, useEffect, useState } from 'react'
import { api, type PhoneStatus, type PushDevice } from '../lib/api'
import { isIosNotStandalone, subscribeThisDevice } from '../lib/pwa'
import { confirmAction } from '../store/confirm'
import { useToasts } from '../store/toasts'
import { Button, INPUT } from './ui'

const PRIVACY =
  "Notifications reach your phone through Apple's or Google's push service, encrypted end to end. " +
  'They name the project and session, never their content.'
const TAILSCALE_ADMIN_DNS = 'https://login.tailscale.com/admin/dns'
const SERVE_OFF = 'tailscale serve --https=443 off'

const PREFS = [
  { key: 'needs_you', label: 'Needs you' },
  { key: 'finished', label: 'Done' },
  { key: 'failed', label: 'Failed' },
] as const
type PrefKey = (typeof PREFS)[number]['key']

// The enable/disable endpoints answer 403 through the phone listener, so only the machine Glyph runs on
// can change the door; a phone sees it read-only.
const isLocal = () => ['localhost', '127.0.0.1', '::1', '[::1]'].includes(window.location.hostname)

const toast = (text: string, type: 'success' | 'error' | 'info' = 'info') => useToasts.getState().push(text, type)
const msg = (e: unknown) => (e instanceof Error ? e.message : String(e))

function prefsOf(d: PushDevice): Record<PrefKey, boolean> {
  const p = (d.prefs ?? {}) as Partial<Record<PrefKey, boolean>>
  return { needs_you: p.needs_you ?? true, finished: p.finished ?? true, failed: p.failed ?? true }
}

/** Phone & notifications: open the phone door (Tailscale serve), subscribe this device to push,
 *  and manage the devices that already are. */
export function PhoneSettings() {
  const [status, setStatus] = useState<PhoneStatus | null>(null)
  const [problem, setProblem] = useState<(PhoneStatus & { problem?: string }) | null>(null)   // the last refused enable, shown instead of "enabled"
  const [stillServed, setStillServed] = useState<PhoneStatus | null>(null)
  const [busy, setBusy] = useState(false)
  const [devices, setDevices] = useState<PushDevice[]>([])
  const [pushKey, setPushKey] = useState<string | null>(null)
  const [notifyError, setNotifyError] = useState<string | null>(null)
  const [subscribing, setSubscribing] = useState(false)
  const local = isLocal()

  const loadDevices = useCallback(async () => {
    try { setDevices(await api.pushList()) } catch { /* the list stays as it was */ }
  }, [])
  useEffect(() => {
    api.phoneStatus().then(setStatus).catch(() => toast('Could not read the phone status', 'error'))
    void loadDevices()
    // Fetched up front: the permission prompt must be the first await after the tap (iOS drops the
    // user activation across a network round trip).
    api.pushPublicKey().then((r) => setPushKey(r.key)).catch(() => { /* push stays off */ })
  }, [loadDevices])

  const enable = async () => {
    setBusy(true); setProblem(null); setStillServed(null)
    try {
      const r = await api.phoneEnable()
      if (r.state) setStatus(r)
      if (!(r.state?.ok && r.state.ours)) setProblem(r)
    } catch (e) {
      toast(msg(e), 'error')
    } finally { setBusy(false) }
  }
  const disable = async () => {
    setBusy(true); setProblem(null); setStillServed(null)
    try {
      const r = await api.phoneDisable()
      setStatus(r)
      if (r.state?.ours) setStillServed(r)
    } catch (e) {
      toast(msg(e), 'error')
    } finally { setBusy(false) }
  }

  const notify = async () => {
    if (!pushKey) return
    setSubscribing(true); setNotifyError(null)
    try {
      const sub = await subscribeThisDevice(pushKey)
      // No device name: the server derives it from the user agent.
      await api.pushSubscribe({
        endpoint: sub.endpoint ?? '',
        keys: { p256dh: sub.keys?.p256dh ?? '', auth: sub.keys?.auth ?? '' },
        origin_url: window.location.origin,
      })
      await loadDevices()
      toast('This device will now get notifications', 'success')
    } catch (e) {
      const name = e instanceof Error ? e.name : ''
      setNotifyError(
        name === 'PushUnavailableError' || name === 'PushBlockedError' ? msg(e) : `Could not turn on notifications: ${msg(e)}`,
      )
    } finally { setSubscribing(false) }
  }

  const setPref = async (d: PushDevice, key: PrefKey, on: boolean) => {
    const prefs = { ...prefsOf(d), [key]: on }
    setDevices((ds) => ds.map((x) => (x.id === d.id ? { ...x, prefs } : x)))
    try { await api.pushUpdate(d.id, { prefs }) } catch (e) { toast(msg(e), 'error'); void loadDevices() }
  }
  const rename = async (d: PushDevice, device: string) => {
    const name = device.trim()
    if (!name || name === d.device) return
    try { await api.pushUpdate(d.id, { device: name }); await loadDevices() } catch (e) { toast(msg(e), 'error') }
  }
  const sendTest = async (d: PushDevice) => {
    try {
      const r = await api.pushTest(d.id)
      toast(r.ok ? `Test sent to ${d.device}` : `Test failed${r.result ? `: ${r.result}` : ''}`, r.ok ? 'success' : 'error')
    } catch (e) { toast(msg(e), 'error') }
  }
  const remove = async (d: PushDevice) => {
    const ok = await confirmAction({
      title: `Remove ${d.device}?`,
      body: 'It stops getting notifications until you turn them on there again.',
      confirmLabel: 'Remove',
    })
    if (!ok) return
    try { await api.pushDelete(d.id); await loadDevices() } catch (e) { toast(msg(e), 'error') }
  }

  const st = status?.state
  const served = !!(st?.ok && st.ours)          // what Tailscale actually serves, not what the switch says
  const down = served && status ? !status.listener : false   // Tailscale points at a port nothing answers on
  const open = served && !down
  const shown = problem?.state ?? (open ? null : st)
  const noCreds = status ? !status.has_credentials : false
  const iosTab = isIosNotStandalone(navigator, window)

  return (
    <div className="space-y-3">
      <p className="text-xs text-[var(--faint)]">
        Open Glyph on your phone over Tailscale, and get a notification when a session needs you.
      </p>

      {open && st?.url && (
        <div className="border border-[var(--border)] bg-[var(--panel)] px-3 py-2 space-y-2">
          <p className="text-xs text-[var(--muted)]">Your phone opens Glyph at</p>
          <a href={st.url} className="block text-sm font-mono break-all text-[var(--accent)]">{st.url}</a>
          <img src={api.phoneQrUrl()} alt="QR code for the phone address" className="w-40 h-40 max-w-full bg-white p-1" />
        </div>
      )}

      {!open && (
        <p className="text-xs text-[var(--muted)]">
          {noCreds
            ? 'Set a username and password first (under Network access below).'
            : down ? "The phone listener isn't running. Enable the phone address to start it." : 'The phone address is off.'}
        </p>
      )}

      {shown?.problem && !open && (
        <div role="alert" className="border border-[var(--danger)] px-3 py-2 space-y-1 text-xs">
          {shown.detail && <p className="text-[var(--text)]">{shown.detail}</p>}
          {shown.problem === 'port_taken' && shown.taken_by && (
            <p className="text-[var(--muted)]">Taken by: <code className="font-mono">{shown.taken_by}</code></p>
          )}
          {shown.problem === 'https_disabled' && (
            <a className="text-[var(--accent)] underline" href={TAILSCALE_ADMIN_DNS} target="_blank" rel="noreferrer">
              Open the Tailscale admin page to turn on HTTPS
            </a>
          )}
        </div>
      )}
      {problem && !problem.state?.problem && (
        <p role="alert" className="text-xs text-[var(--danger)]">
          {problem.problem === 'no_credentials' ? 'Set a username and password first.' : 'Port 8767 is busy.'}
        </p>
      )}

      {stillServed && (
        <div role="alert" className="border border-[var(--danger)] px-3 py-2 space-y-1 text-xs">
          <p className="text-[var(--text)]">
            Tailscale still serves this address — remove it with: <code className="font-mono break-all">{SERVE_OFF}</code>
          </p>
          {stillServed.state.detail && <p className="text-[var(--muted)]">{stillServed.state.detail}</p>}
        </div>
      )}

      {local ? (
        <div className="flex flex-wrap items-center gap-3">
          {!open && !stillServed && (
            <p className="text-xs text-[var(--muted)] basis-full">
              Anyone on your tailnet with the Glyph password gets the same full control as on this computer — including the agent's shell.
            </p>
          )}
          {open || stillServed ? (
            <Button variant="secondary" onClick={disable} disabled={busy} className="min-h-[44px] md:min-h-0">Disable phone address</Button>
          ) : (
            <Button variant="primary" onClick={enable} disabled={busy || noCreds || !status} className="min-h-[44px] md:min-h-0">Enable phone address</Button>
          )}
        </div>
      ) : (
        <p className="text-xs text-[var(--muted)]">Open Glyph on the computer to change this.</p>
      )}

      <div className="space-y-2 pt-2">
        <div className="text-sm font-medium">Notifications</div>
        {!(window.isSecureContext && window.location.protocol === 'https:') ? (
          // The server refuses a non-https origin, so offering the button here could only fail (and leave a stray subscription).
          <p className="text-xs text-[var(--muted)]">Open Glyph on your phone (the https address above) to get notifications there.</p>
        ) : (iosTab ? (
          <div className="text-xs text-[var(--muted)] space-y-1">
            <p>iPhone only delivers notifications to an app on the home screen. To add Glyph:</p>
            <ol className="list-decimal pl-5 space-y-0.5">
              <li>Tap the Share button in Safari.</li>
              <li>Choose Add to Home Screen.</li>
              <li>Open Glyph from the home screen and come back here.</li>
            </ol>
          </div>
        ) : (
          <Button variant="primary" onClick={notify} disabled={subscribing || !pushKey} className="min-h-[44px] md:min-h-0">
            Notify this device
          </Button>
        ))}
        {notifyError && <p role="alert" className="text-xs text-[var(--danger)]">{notifyError}</p>}

        {devices.length > 0 && (
          <ul className="space-y-2">
            {devices.map((d) => {
              const prefs = prefsOf(d)
              return (
                <li key={d.id} className="border border-[var(--border-soft)] px-3 py-2 space-y-2">
                  <input
                    className={`${INPUT} w-full px-2 py-1.5`}
                    aria-label="Device name"
                    defaultValue={d.device}
                    onBlur={(e) => void rename(d, e.target.value)}
                  />
                  <div className="flex flex-wrap gap-x-4 gap-y-1">
                    {PREFS.map((p) => (
                      <label key={p.key} className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
                        <input
                          type="checkbox"
                          className="w-5 h-5 md:w-4 md:h-4"
                          checked={prefs[p.key]}
                          onChange={(e) => void setPref(d, p.key, e.target.checked)}
                        />
                        {p.label}
                      </label>
                    ))}
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button variant="secondary" onClick={() => sendTest(d)} className="min-h-[44px] md:min-h-0">Send test</Button>
                    <Button variant="danger" onClick={() => remove(d)} className="min-h-[44px] md:min-h-0">Remove</Button>
                  </div>
                </li>
              )
            })}
          </ul>
        )}
      </div>

      <p className="text-xs text-[var(--faint)]">{PRIVACY}</p>
    </div>
  )
}
