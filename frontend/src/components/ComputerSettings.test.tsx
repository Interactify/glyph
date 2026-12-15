// @vitest-environment jsdom
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { cleanup, render, screen, fireEvent, waitFor } from '@testing-library/react'

const status = vi.fn()
const plan = vi.fn()
const install = vi.fn()
const askPerms = vi.fn()
const confirm = vi.fn()

vi.mock('../lib/api', () => ({
  api: {
    computerStatus: (...a: unknown[]) => status(...a),
    computerInstallPlan: (...a: unknown[]) => plan(...a),
    computerInstall: (...a: unknown[]) => install(...a),
    computerRequestPermissions: (...a: unknown[]) => askPerms(...a),
  },
}))
vi.mock('../store/confirm', () => ({ confirmAction: (...a: unknown[]) => confirm(...a) }))

import { ComputerSettings } from './ComputerSettings'

const SHA = 'ee376d59ef37afac29a10c60c71469ac85fdc8844d1884bd317edd8def29055a'
const URL = 'https://github.com/trycua/cua/releases/download/cua-driver-rs-v0.29.1/cua-driver-rs-0.29.1-darwin-universal.tar.gz'
const PLAN = { ok: true, version: '0.29.1', asset: 'cua-driver-rs-0.29.1-darwin-universal.tar.gz', url: URL,
  size: 73_719_539, sha256: SHA, checksums_url: null, install_to: '/Applications/CuaDriver.app' }
const base = { phase: 'idle', bytes_done: 0, bytes_total: 0, error: null, installed: null, permissions: null, operating: [] }
const NOT_INSTALLED = { ...base, state: 'not_installed' }
const INSTALLED = (perms: any, by_glyph = true) => ({ ...base, state: 'installed',
  installed: { path: '/Applications/CuaDriver.app', version: '0.29.1', by_glyph }, permissions: perms })

beforeEach(() => vi.clearAllMocks())
afterEach(() => cleanup())

describe('ComputerSettings', () => {
  it('says what the state is', async () => {
    status.mockResolvedValue({ ...base, state: 'unsupported' })
    render(<ComputerSettings />)
    expect(await screen.findByText('Computer use needs macOS 14 or later.')).toBeTruthy()
    expect(screen.queryByRole('button', { name: /install cua driver/i })).toBeNull()
  })

  it('shows the source, size and checksum before anything is installed, and installs nothing on cancel', async () => {
    status.mockResolvedValue(NOT_INSTALLED)
    plan.mockResolvedValue(PLAN)
    confirm.mockResolvedValue(false)
    render(<ComputerSettings />)
    expect(await screen.findByText('Cua Driver is not installed.')).toBeTruthy()
    fireEvent.click(screen.getByRole('button', { name: /install cua driver/i }))
    await waitFor(() => expect(confirm).toHaveBeenCalled())
    const opts = confirm.mock.calls[0][0]
    expect(opts.title).toBe('Install Cua Driver?')
    expect(opts.confirmLabel).toBe('Install')
    expect(opts.body).toContain(URL)
    expect(opts.body).toContain('73.7 MB')
    expect(opts.body).toContain(`${SHA.slice(0, 12)}…`)
    expect(opts.body).toContain('no telemetry')
    expect(opts.body).toContain('The AGPL perception extension is never installed.')
    expect(install).not.toHaveBeenCalled()
  })

  it('installs with the checksum the person saw', async () => {
    status.mockResolvedValue(NOT_INSTALLED)
    plan.mockResolvedValue(PLAN)
    confirm.mockResolvedValue(true)
    install.mockResolvedValue({ ...base, state: 'installing', phase: 'downloading' })
    render(<ComputerSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /install cua driver/i }))
    await waitFor(() => expect(install).toHaveBeenCalledWith(SHA))
  })

  it('says why a plan cannot be installed', async () => {
    status.mockResolvedValue(NOT_INSTALLED)
    plan.mockResolvedValue({ ok: false, error: 'Cua publishes no checksum for this file — Glyph will not install it' })
    render(<ComputerSettings />)
    fireEvent.click(await screen.findByRole('button', { name: /install cua driver/i }))
    expect(await screen.findByText(/publishes no checksum/)).toBeTruthy()
    expect(confirm).not.toHaveBeenCalled()
  })

  it('shows progress while installing', async () => {
    status.mockResolvedValue({ ...base, state: 'installing', phase: 'downloading', bytes_done: 36_000_000, bytes_total: 73_719_539 })
    render(<ComputerSettings />)
    expect(await screen.findByText('Installing (downloading) — 36.0 of 73.7 MB.')).toBeTruthy()
  })

  it('says who installed it', async () => {
    status.mockResolvedValue(INSTALLED({ accessibility: true, screen_recording: true }))
    render(<ComputerSettings />)
    expect(await screen.findByText('Installed — CuaDriver.app 0.29.1 (by Glyph).')).toBeTruthy()
    cleanup()
    status.mockResolvedValue(INSTALLED({ accessibility: true, screen_recording: true }, false))
    render(<ComputerSettings />)
    expect(await screen.findByText('Installed — CuaDriver.app 0.29.1 (found on this Mac).')).toBeTruthy()
  })

  it('names the exact System Settings paths, and unknown is not granted', async () => {
    status.mockResolvedValue(INSTALLED({ accessibility: true, screen_recording: null }))
    render(<ComputerSettings />)
    expect(await screen.findByText('System Settings → Privacy & Security → Accessibility → turn on CuaDriver')).toBeTruthy()
    expect(screen.getByText('System Settings → Privacy & Security → Screen & System Audio Recording → turn on CuaDriver. Not listed? Click + and add /Applications/CuaDriver.app')).toBeTruthy()
    expect(screen.getByTestId('perm-accessibility').textContent).toContain('✓ granted')
    const sr = screen.getByTestId('perm-screen_recording').textContent || ''
    expect(sr).toContain('unknown')
    expect(sr).not.toContain('granted')
    expect(screen.getByText(/quit CuaDriver \(its menu-bar item\) and press Check again/)).toBeTruthy()
    expect(screen.getByText(/never operates apps in autopilot, scheduled or other unattended runs/)).toBeTruthy()
    expect(screen.getByText(/Screenshots of the approved app are kept with the session/)).toBeTruthy()
  })

  it('shows not granted, and the two buttons work', async () => {
    status.mockResolvedValue(INSTALLED({ accessibility: false, screen_recording: false }))
    askPerms.mockResolvedValue({ ok: true })
    render(<ComputerSettings />)
    expect((await screen.findByTestId('perm-accessibility')).textContent).toContain('✗ not granted')
    fireEvent.click(screen.getByRole('button', { name: 'Show the macOS prompts' }))
    await waitFor(() => expect(askPerms).toHaveBeenCalledTimes(1))
    const before = status.mock.calls.length
    fireEvent.click(screen.getByRole('button', { name: 'Check again' }))
    await waitFor(() => expect(status.mock.calls.length).toBeGreaterThan(before))
  })
})

describe('what Glyph keeps', () => {
  it('says screenshots of the approved app are kept with the session, before anything is installed', async () => {
    status.mockResolvedValue(NOT_INSTALLED)
    render(<ComputerSettings />)
    expect(await screen.findByText(/Screenshots of the approved app are kept with the session/)).toBeTruthy()
  })
})
