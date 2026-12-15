// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react'

const m = vi.hoisted(() => ({
  phoneStatus: vi.fn(), phoneEnable: vi.fn(), phoneDisable: vi.fn(), pushPublicKey: vi.fn(),
  pushSubscribe: vi.fn(), pushList: vi.fn(), pushUpdate: vi.fn(), pushDelete: vi.fn(), pushTest: vi.fn(),
}))
const subscribeThisDevice = vi.fn()
const isIosNotStandalone = vi.fn()
const confirm = vi.fn()
const push = vi.fn()

vi.mock('../lib/api', () => ({ api: { ...Object.fromEntries(Object.entries(m).map(([k, f]) => [k, (...a: unknown[]) => f(...a)])), phoneQrUrl: () => '/api/phone/qr.svg' } }))
vi.mock('../lib/pwa', () => ({
  subscribeThisDevice: (...a: unknown[]) => subscribeThisDevice(...a),
  isIosNotStandalone: (...a: unknown[]) => isIosNotStandalone(...a),
}))
vi.mock('../store/confirm', () => ({ confirmAction: (...a: unknown[]) => confirm(...a) }))
vi.mock('../store/toasts', () => ({ useToasts: { getState: () => ({ push }) } }))

import { PhoneSettings } from './PhoneSettings'

const st = (o: object = {}) => ({ ok: false, url: null, ours: false, problem: null, detail: null, taken_by: null, ...o })
const OFF = { enabled: false, listener: false, has_credentials: true, state: st() }
const ON = { enabled: true, listener: true, has_credentials: true, state: st({ ok: true, ours: true, url: 'https://mac.tail.ts.net:8443' }) }
const DEV = { id: 'd1', device: 'iPhone', origin_url: 'x', prefs: { needs_you: true, finished: true, failed: false } }

function setHost(h: string, protocol = 'https:') {
  Object.defineProperty(window, 'location', { configurable: true, value: { hostname: h, protocol, origin: `${protocol}//${h}` } })
}

beforeEach(() => {
  vi.clearAllMocks()
  setHost('localhost')
  vi.stubGlobal('isSecureContext', true)
  isIosNotStandalone.mockReturnValue(false)
  m.phoneStatus.mockResolvedValue(OFF)
  m.pushList.mockResolvedValue([])
  m.pushPublicKey.mockResolvedValue({ key: 'KEY' })
})
afterEach(() => { cleanup(); vi.unstubAllGlobals() })

describe('PhoneSettings door', () => {
  it('without credentials says so and disables Enable', async () => {
    m.phoneStatus.mockResolvedValue({ ...OFF, has_credentials: false })
    render(<PhoneSettings />)
    expect(await screen.findByText(/Set a username and password first/)).toBeTruthy()
    expect((screen.getByRole('button', { name: /enable phone/i }) as HTMLButtonElement).disabled).toBe(true)
  })

  it('shows the URL and QR once enabled', async () => {
    m.phoneEnable.mockResolvedValue(ON)
    render(<PhoneSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /enable phone/i }))
    expect(await screen.findByText('https://mac.tail.ts.net:8443')).toBeTruthy()
    expect(screen.getByAltText(/QR code/).getAttribute('src')).toBe('/api/phone/qr.svg')
  })

  it('https_disabled shows the detail and the admin link, nothing as enabled', async () => {
    m.phoneEnable.mockResolvedValue({ ...OFF, state: st({ problem: 'https_disabled', detail: 'HTTPS is off for your tailnet.' }) })
    render(<PhoneSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /enable phone/i }))
    expect(await screen.findByText('HTTPS is off for your tailnet.')).toBeTruthy()
    expect(screen.getByRole('link', { name: /tailscale admin/i })).toBeTruthy()
    expect(screen.queryByAltText(/QR code/)).toBeNull()
    expect(screen.getByRole('button', { name: /enable phone/i })).toBeTruthy()
  })

  it('port_taken names who holds the port', async () => {
    m.phoneEnable.mockResolvedValue({ ...OFF, state: st({ problem: 'port_taken', detail: 'Port 8443 is in use.', taken_by: 'node (pid 42)' }) })
    render(<PhoneSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /enable phone/i }))
    expect(await screen.findByText(/node \(pid 42\)/)).toBeTruthy()
  })

  it('ours but no listener running: says so and offers Enable, no QR', async () => {
    m.phoneStatus.mockResolvedValue({ ...ON, listener: false })
    render(<PhoneSettings />)
    expect(await screen.findByText(/The phone listener isn't running/)).toBeTruthy()
    expect(screen.getByRole('button', { name: /enable phone/i })).toBeTruthy()
    expect(screen.queryByAltText(/QR code/)).toBeNull()
  })

  it('warns what the phone address gives access to', async () => {
    render(<PhoneSettings />)
    expect(await screen.findByText(/same full control as on this computer — including the agent's shell/)).toBeTruthy()
  })

  it('renders from state.ours, not enabled', async () => {
    m.phoneStatus.mockResolvedValue({ ...ON, enabled: true, state: st({ ok: true, ours: false }) })
    render(<PhoneSettings />)
    await screen.findByRole('button', { name: /enable phone/i })
    expect(screen.queryByAltText(/QR code/)).toBeNull()
  })

  it('a disable that leaves Tailscale serving says how to remove it', async () => {
    m.phoneStatus.mockResolvedValue(ON)
    m.phoneDisable.mockResolvedValue({ ...ON, enabled: false, state: { ...ON.state, detail: 'serve off failed' } })
    render(<PhoneSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /disable phone/i }))
    expect(await screen.findByText(/Tailscale still serves this address/)).toBeTruthy()
    expect(screen.getByText('tailscale serve --https=443 off')).toBeTruthy()
    expect(screen.getByText('serve off failed')).toBeTruthy()
  })

  it('is read-only away from the computer', async () => {
    setHost('mac.tail.ts.net')
    m.phoneStatus.mockResolvedValue(ON)
    render(<PhoneSettings />)
    expect(await screen.findByText('Open Glyph on the computer to change this.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /disable phone|enable phone/i })).toBeNull()
    expect(screen.getByText('https://mac.tail.ts.net:8443')).toBeTruthy()
  })
})

describe('Notify this device', () => {
  it('on a plain http origin (the desktop) offers no button, only where to go', async () => {
    setHost('localhost', 'http:')
    render(<PhoneSettings />)
    expect(await screen.findByText(/Open Glyph on your phone \(the https address above\) to get notifications there\./)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /notify this device/i })).toBeNull()
  })

  it('is hidden outside a secure context', async () => {
    vi.stubGlobal('isSecureContext', false)
    render(<PhoneSettings />)
    await screen.findByText(/phone address is off/)
    expect(screen.queryByRole('button', { name: /notify this device/i })).toBeNull()
  })

  it('shows Add to Home Screen steps on iOS outside standalone', async () => {
    isIosNotStandalone.mockReturnValue(true)
    render(<PhoneSettings />)
    expect(await screen.findByText(/Add to Home Screen/)).toBeTruthy()
    expect(screen.queryByRole('button', { name: /notify this device/i })).toBeNull()
  })

  it('subscribes, posts without a device name, and reloads the list', async () => {
    subscribeThisDevice.mockResolvedValue({ endpoint: 'https://push/e', keys: { p256dh: 'p', auth: 'a' } })
    m.pushSubscribe.mockResolvedValue({ id: 'd1' })
    render(<PhoneSettings />)
    await waitFor(() => expect(m.pushPublicKey).toHaveBeenCalled())
    const btn = await screen.findByRole('button', { name: /notify this device/i })
    await waitFor(() => expect((btn as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(btn)
    await waitFor(() => expect(m.pushSubscribe).toHaveBeenCalled())
    expect(subscribeThisDevice).toHaveBeenCalledWith('KEY')
    const body = m.pushSubscribe.mock.calls[0][0]
    expect(body).toEqual({ endpoint: 'https://push/e', keys: { p256dh: 'p', auth: 'a' }, origin_url: 'https://localhost' })
    await waitFor(() => expect(m.pushList.mock.calls.length).toBe(2))
  })

  it('says so when the browser blocks notifications', async () => {
    const e = new Error('Notifications are blocked for this site in the browser settings'); e.name = 'PushBlockedError'
    subscribeThisDevice.mockRejectedValue(e)
    render(<PhoneSettings />)
    const btn = await screen.findByRole('button', { name: /notify this device/i })
    await waitFor(() => expect((btn as HTMLButtonElement).disabled).toBe(false))
    fireEvent.click(btn)
    expect(await screen.findByText('Notifications are blocked for this site in the browser settings')).toBeTruthy()
    expect(m.pushSubscribe).not.toHaveBeenCalled()
  })
})

describe('device list', () => {
  beforeEach(() => m.pushList.mockResolvedValue([DEV]))

  it('switches update the prefs', async () => {
    render(<PhoneSettings />)
    fireEvent.click(await screen.findByLabelText('Failed'))
    await waitFor(() => expect(m.pushUpdate).toHaveBeenCalledWith('d1', { prefs: { needs_you: true, finished: true, failed: true } }))
  })

  it('renames on blur', async () => {
    render(<PhoneSettings />)
    const input = await screen.findByLabelText('Device name')
    fireEvent.change(input, { target: { value: 'My phone' } })
    fireEvent.blur(input)
    await waitFor(() => expect(m.pushUpdate).toHaveBeenCalledWith('d1', { device: 'My phone' }))
  })

  it('sends a test', async () => {
    m.pushTest.mockResolvedValue({ ok: true })
    render(<PhoneSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /send test/i }))
    await waitFor(() => expect(m.pushTest).toHaveBeenCalledWith('d1'))
  })

  it('removes only after confirmAction says yes', async () => {
    confirm.mockResolvedValueOnce(false).mockResolvedValueOnce(true)
    render(<PhoneSettings />)
    const rm = await screen.findByRole('button', { name: /remove/i })
    fireEvent.click(rm)
    await waitFor(() => expect(confirm).toHaveBeenCalledTimes(1))
    expect(m.pushDelete).not.toHaveBeenCalled()
    fireEvent.click(rm)
    await waitFor(() => expect(m.pushDelete).toHaveBeenCalledWith('d1'))
  })
})

it('always shows the privacy line', async () => {
  render(<PhoneSettings />)
  expect(await screen.findByText(/never their content\./)).toBeTruthy()
})
