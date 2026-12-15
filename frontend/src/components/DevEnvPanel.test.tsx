import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { DevEnvPanel } from './DevEnvPanel'
import { api } from '../lib/api'
import { useDevEnv } from '../store/devenv'
import { useToasts } from '../store/toasts'
vi.mock('../lib/api')

const started = [{ name: 'dev', where: 'host', start: 'npm run dev', source: 'detected',
                   state: 'ready', reason: "saw 'ready in'" }]

describe('DevEnvPanel', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    useDevEnv.setState({ services: [], running: false, error: null, busy: false, preview: null, previewProjectId: null })
    ;(api.devenvStatus as any).mockResolvedValue({ ok: true, running: false, services: [] })
  })

  it('says so when a stop worked but left the port spoken for', async () => {
    // A successful stop that still has something to say. Reported as an error toast on purpose:
    // those stay until dismissed, and this is the one warning the person gets before the next
    // Start refuses that service for the same reason.
    ;(api.devenvStop as any).mockResolvedValue({
      ok: true, stopped: ['dev'],
      warnings: [{ name: 'dev', port: 5173, pid: 4321,
                   warning: "'dev' stopped, but port 5173 is still held by PID 4321." }],
    })
    ;(api.devenvStatus as any).mockResolvedValue({ ok: true, running: true, services: started })
    render(<DevEnvPanel projectId="p1" />)
    await screen.findByRole('button', { name: /stop/i })
    fireEvent.click(screen.getByRole('button', { name: /stop/i }))
    await waitFor(() => {
      const texts = useToasts.getState().toasts.map((t) => t.text)
      expect(texts).toContain("'dev' stopped, but port 5173 is still held by PID 4321.")
    })
  })

  it('checks the README against the start that actually ran, not a hand-written claim', async () => {
    // The route's whole premise is "only document what actually ran". Handing it the start's own
    // result is what gives that premise server-side backing — and without a caller, the route was
    // unreachable dead code.
    ;(api.devenvStart as any).mockResolvedValue({ ok: true, services: started })
    ;(api.devenvReadme as any).mockResolvedValue({ ok: true, action: 'write', why: 'nothing in the README explains how to run this' })
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    await waitFor(() => expect(api.devenvReadme).toHaveBeenCalledWith('p1', started))
  })

  it('shows what the README check decided, and why', async () => {
    ;(api.devenvStart as any).mockResolvedValue({ ok: true, services: started })
    ;(api.devenvReadme as any).mockResolvedValue({
      ok: true, action: 'propose', why: 'the README says:\n\n## Setup\n\nbut these did not appear in it: `npm run dev`' })
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    expect(await screen.findByText(/proposed a correction/i)).toBeInTheDocument()
    expect(screen.getByText(/did not appear in it/i)).toBeInTheDocument()
  })

  it('does not document a start that was refused because it was already running', async () => {
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, already_running: true, message: 'already running — attach with `tmux attach -t glyph-p1`',
      services: [{ name: 'dev', where: 'host', start: 'npm run dev', state: 'running' }] })
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    await waitFor(() => expect(api.devenvStart).toHaveBeenCalled())
    expect(api.devenvReadme).not.toHaveBeenCalled()
  })

  it('reports a README it could not read instead of claiming a section was written', async () => {
    ;(api.devenvStart as any).mockResolvedValue({ ok: true, services: started })
    ;(api.devenvReadme as any).mockResolvedValue({ ok: false, error: 'README.md is not valid UTF-8 — Glyph will not rewrite a file it cannot read exactly' })
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    expect(await screen.findByText(/not valid UTF-8/i)).toBeInTheDocument()
  })

  it('says which URL was observed, and refreshes the project so the field stops being blank', async () => {
    // A silent database write the user never sees is not the feature — the Overview field is on a
    // different tab, so the panel that caused the write is where it has to be said.
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, services: started,
      preview: { written: true, url: 'http://localhost:5273/', reason: 'observed at http://localhost:5273/' } })
    ;(api.devenvReadme as any).mockResolvedValue({ ok: true, action: 'none', why: '' })
    ;(api.getProjects as any).mockResolvedValue([{ id: 'p1', name: 'P', role: '', preview_url: 'http://localhost:5273/' }])
    const pushSpy = vi.spyOn(useToasts.getState(), 'push')
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    await waitFor(() => expect(pushSpy).toHaveBeenCalledWith(
      'Preview URL set from the dev server: http://localhost:5273/', 'success'))
    await waitFor(() => expect(api.getProjects).toHaveBeenCalled())
  })

  it('says nothing about a preview URL when none was observed', async () => {
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, services: started,
      preview: { written: false, url: '', reason: 'no URL appeared in the output' } })
    ;(api.devenvReadme as any).mockResolvedValue({ ok: true, action: 'none', why: '' })
    const pushSpy = vi.spyOn(useToasts.getState(), 'push')
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    await waitFor(() => expect(api.devenvStart).toHaveBeenCalled())
    expect(pushSpy).not.toHaveBeenCalledWith(expect.stringContaining('Preview URL'), 'success')
    expect(api.getProjects).not.toHaveBeenCalled()
  })

  it('offers the LAN address the server printed, so the app opens from another machine', async () => {
    // Glyph is meant to run on a different computer from the person using it. `preview.url` is
    // loopback and serves Glyph's own smoke and screenshots, which run on the Glyph host — it is
    // useless to a browser elsewhere. The address the server printed on its Network line is not.
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, services: started,
      preview: { written: true, url: 'http://localhost:5273/', reason: 'observed at http://localhost:5273/',
                 lan_url: 'http://192.168.1.5:5273/' } })
    ;(api.devenvReadme as any).mockResolvedValue({ ok: true, action: 'none', why: '' })
    ;(api.getProjects as any).mockResolvedValue([{ id: 'p1', name: 'P', role: '', preview_url: 'http://localhost:5273/' }])
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    const link = await screen.findByRole('link', { name: 'http://192.168.1.5:5273/' })
    expect(link).toHaveAttribute('href', 'http://192.168.1.5:5273/')
  })

  it('says the server is listening on the Glyph machine only when it printed no LAN address', async () => {
    // Vite binds loopback-only unless `--host` is passed, and then prints no Network line. Saying
    // so — with the flag that changes it — beats offering a link that cannot resolve from here.
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, services: started,
      preview: { written: true, url: 'http://localhost:5273/', reason: 'observed at http://localhost:5273/',
                 lan_url: '' } })
    ;(api.devenvReadme as any).mockResolvedValue({ ok: true, action: 'none', why: '' })
    ;(api.getProjects as any).mockResolvedValue([{ id: 'p1', name: 'P', role: '', preview_url: 'http://localhost:5273/' }])
    render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    expect(await screen.findByText(/machine running Glyph/i)).toBeInTheDocument()
    expect(screen.queryByRole('link', { name: /192\.168/ })).toBeNull()
  })

  it('survives a tab switch — the LAN link is still there after the panel unmounts and remounts', async () => {
    // ProjectPanel renders DevEnvPanel only behind `tab === 'devenv'`, so switching tabs unmounts
    // this component. If the URL only lives in local useState, it evaporates on remount and the
    // user's only way back to it is Stop + Start. It has to survive in the store instead.
    ;(api.devenvStart as any).mockResolvedValue({
      ok: true, services: started,
      preview: { written: true, url: 'http://localhost:5273/', reason: 'observed at http://localhost:5273/',
                 lan_url: 'http://192.168.1.5:5273/' } })
    ;(api.devenvReadme as any).mockResolvedValue({ ok: true, action: 'none', why: '' })
    ;(api.getProjects as any).mockResolvedValue([{ id: 'p1', name: 'P', role: '', preview_url: 'http://localhost:5273/' }])
    const { unmount } = render(<DevEnvPanel projectId="p1" />)
    fireEvent.click(screen.getByRole('button', { name: /start/i }))
    await screen.findByRole('link', { name: 'http://192.168.1.5:5273/' })

    unmount() // simulates switching away from the devenv tab
    render(<DevEnvPanel projectId="p1" />) // simulates switching back

    const link = await screen.findByRole('link', { name: 'http://192.168.1.5:5273/' })
    expect(link).toHaveAttribute('href', 'http://192.168.1.5:5273/')
  })
})
