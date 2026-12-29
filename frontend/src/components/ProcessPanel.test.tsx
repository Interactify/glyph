import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { ProcessPanel, formatMem } from './ProcessPanel'
import { useProcesses } from '../store/processes'
import { api } from '../lib/api'

describe('ProcessPanel RAM, CPU and browser containers', () => {
  beforeEach(() => {
    vi.restoreAllMocks()
    useProcesses.setState({ running: [], history: [] })
  })

  it('formats memory sizes cleanly', () => {
    expect(formatMem(null)).toBe('')
    expect(formatMem(0)).toBe('')
    expect(formatMem(200 * 1024)).toBe('<1 MB')
    expect(formatMem(420 * 1024 * 1024)).toBe('420 MB')
    expect(formatMem(1.5 * 1024 * 1024 * 1024)).toBe('1.5 GB')
  })

  it('renders RAM/CPU totals and lets the user stop a Glyph browser container', async () => {
    const running = [
      {
        id: 'p1', project_id: 'proj', session_id: 's1', command: 'npm run dev',
        cwd: '/tmp/app', pid: 1234, status: 'running', exit_code: null,
        log_path: '/tmp/p1.log', started_at: '2026-12-25 12:00:00', ended_at: null,
        kind: 'local', rss_bytes: 256 * 1024 * 1024, cpu_percent: 4.2,
      },
      {
        id: 'container:glyph-search-browser', project_id: null, session_id: null,
        command: 'glyph-search-browser (glyph-search-browser:latest)',
        cwd: 'Up 2 hours', pid: null, status: 'running', exit_code: null,
        log_path: null, started_at: '2026-12-25 10:00:00', ended_at: null,
        kind: 'container', rss_bytes: 512 * 1024 * 1024, cpu_percent: 0.5,
      },
    ]
    vi.spyOn(api, 'getProcesses').mockResolvedValue({ running, history: [] })
    const stopSpy = vi.spyOn(api, 'stopProcess').mockResolvedValue({ ok: true })

    render(<ProcessPanel />)

    await waitFor(() => expect(screen.getByText('768 MB total')).toBeTruthy())
    expect(screen.getByText('256 MB')).toBeTruthy()
    expect(screen.getByText('4.2% CPU')).toBeTruthy()
    expect(screen.getByText('512 MB')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Stop container' })).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Stop all (2)' })).toBeTruthy()

    fireEvent.click(screen.getByRole('button', { name: 'Stop container' }))
    await waitFor(() => expect(stopSpy).toHaveBeenCalledWith('container:glyph-search-browser'))
  })
})
