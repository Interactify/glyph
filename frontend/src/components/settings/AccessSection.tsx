import { useEffect, useState } from 'react'
import { api } from '../../lib/api'
import { useToasts } from '../../store/toasts'
import { useAuth } from '../../store/auth'
import { confirmAction } from '../../store/confirm'
import { INPUT } from '../ui'
import { PhoneSettings } from '../PhoneSettings'
import { Field } from './parts'

type AuthStatus = { network_access: boolean; has_credentials: boolean; authed: boolean }

/** Reaching Glyph from another machine, and your phone. Each control acts on its own — there is
 *  no section Save. */
export function AccessSection() {
  const [authStatus, setAuthStatus] = useState<AuthStatus | null>(null)
  const [netUsername, setNetUsername] = useState('')
  const [netPassword, setNetPassword] = useState('')
  const [credSaving, setCredSaving] = useState(false)
  const [netToggling, setNetToggling] = useState(false)

  useEffect(() => {
    api.authStatus().then(setAuthStatus).catch(() => useToasts.getState().push('Could not fetch network status', 'error'))
  }, [])

  const saveCredentials = async () => {
    if (!netUsername.trim() || !netPassword.trim()) {
      useToasts.getState().push('Please enter both a username and a password', 'error')
      return
    }
    setCredSaving(true)
    try {
      const result = await api.setCredentials(netUsername, netPassword)
      if (result.ok) {
        useToasts.getState().push('✓ Login saved', 'success')
        setNetUsername('')
        setNetPassword('')
        const status = await api.authStatus()
        setAuthStatus(status)
      } else {
        useToasts.getState().push(result.error ?? 'Could not save login', 'error')
      }
    } catch {
      useToasts.getState().push('Network error — please try again', 'error')
    } finally {
      setCredSaving(false)
    }
  }

  const toggleNetwork = async (enable: boolean) => {
    if (enable) {
      const confirmed = await confirmAction({
        title: 'Allow access from the network?',
        body: 'The backend will have full access to this machine — only use on a trusted network. Takes effect after a restart.',
        confirmLabel: 'Enable',
        danger: true,
      })
      if (!confirmed) return
    }
    setNetToggling(true)
    try {
      const result = await api.setNetwork(enable)
      if (result.ok) {
        useToasts.getState().push(enable ? 'Network access enabled — restart to apply' : 'Network access disabled', 'success')
        const status = await api.authStatus()
        setAuthStatus(status)
      } else {
        useToasts.getState().push(result.error ?? 'Could not change network access', 'error')
      }
    } catch {
      useToasts.getState().push('Network error — please try again', 'error')
    } finally {
      setNetToggling(false)
    }
  }

  const handleLogout = async () => {
    await useAuth.getState().logout()
  }

  return (
    <>
      <section className="space-y-4" aria-labelledby="settings-network">
        <h3 id="settings-network" className="eyebrow">Network access</h3>
        <p className="text-xs text-[var(--faint)]">
          Set a username and password, then enable network access — only on a trusted network.
        </p>
        <div className="space-y-2">
          <Field label="Username">
            <input
              className={`${INPUT} w-full px-2 py-1.5`}
              value={netUsername}
              autoComplete="username"
              placeholder={authStatus?.has_credentials ? '(set new username)' : 'username'}
              onChange={(e) => setNetUsername(e.target.value)}
            />
          </Field>
          <Field label="Password">
            <input
              type="password"
              className={`${INPUT} w-full px-2 py-1.5`}
              value={netPassword}
              autoComplete="new-password"
              placeholder={authStatus?.has_credentials ? '(set new password)' : 'password'}
              onChange={(e) => setNetPassword(e.target.value)}
            />
          </Field>
          <div className="flex flex-wrap items-center gap-3">
            <button
              className="g-press border border-[var(--accent)] bg-[var(--accent)] text-[var(--on-accent)] hover:brightness-110 px-3 py-2 text-sm font-medium disabled:opacity-50 min-h-[44px] md:min-h-0 md:py-1.5"
              onClick={saveCredentials}
              disabled={credSaving}
            >
              Save login
            </button>
            {authStatus?.has_credentials && (
              <span className="text-xs text-[var(--accent)]">✓ login set</span>
            )}
          </div>
        </div>

        <div className="space-y-2">
          <label className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
            <input
              type="checkbox"
              className="w-5 h-5 md:w-4 md:h-4"
              checked={authStatus?.network_access ?? false}
              disabled={!authStatus?.has_credentials || netToggling}
              onChange={(e) => toggleNetwork(e.target.checked)}
            />
            <span className={!authStatus?.has_credentials ? 'text-[var(--faint)]' : undefined}>
              Allow access from the network
            </span>
          </label>
          {!authStatus?.has_credentials && (
            <p className="text-xs text-[var(--faint)]">Set login credentials first to enable network access.</p>
          )}
          {authStatus?.network_access && (
            <div className="border border-[var(--border)] bg-[var(--panel)] px-3 py-2 space-y-1">
              <p className="text-xs font-medium text-[var(--text)]">
                Warning: The backend has full access to this machine — only use on a trusted network.
              </p>
              <p className="text-xs text-[var(--faint)]">Takes effect after a restart.</p>
              <p className="text-xs text-[var(--muted)]">
                LAN address: <code className="font-mono">http://&lt;your-ip&gt;:8765</code>
              </p>
            </div>
          )}
        </div>

        {authStatus?.has_credentials && (
          <div>
            <button
              className="g-press bg-transparent border border-[var(--border-soft)] text-[var(--text)] hover:border-[var(--accent)] hover:text-[var(--accent)] px-3 py-2 text-sm min-h-[44px] md:min-h-0 md:py-1.5"
              onClick={handleLogout}
            >
              Sign out
            </button>
          </div>
        )}
      </section>

      {/* Phone: the Tailscale address, and push notifications to this and other devices */}
      <section className="space-y-3 pt-6" aria-labelledby="settings-phone">
        <h3 id="settings-phone" className="eyebrow">Phone &amp; notifications</h3>
        <PhoneSettings />
      </section>
    </>
  )
}
