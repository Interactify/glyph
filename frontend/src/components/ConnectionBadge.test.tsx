// @vitest-environment jsdom
import { describe, it, expect, afterEach } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ConnectionBadge } from './ConnectionBadge'

afterEach(() => { delete (window as unknown as { glyph?: unknown }).glyph })

describe('ConnectionBadge', () => {
  it('renders the server host when connected to a remote server', () => {
    ;(window as unknown as { glyph: unknown }).glyph = {
      connection: { mode: 'remote', serverUrl: 'http://192.168.1.50:8765' },
    }
    render(<ConnectionBadge />)
    expect(screen.getByText(/192\.168\.1\.50/)).toBeTruthy()
  })

  it('renders nothing in local mode', () => {
    ;(window as unknown as { glyph: unknown }).glyph = { connection: { mode: 'local', serverUrl: '' } }
    const { container } = render(<ConnectionBadge />)
    expect(container.textContent).toBe('')
  })

  it('renders nothing outside the desktop app (no window.glyph)', () => {
    const { container } = render(<ConnectionBadge />)
    expect(container.textContent).toBe('')
  })
})
