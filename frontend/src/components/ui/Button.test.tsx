// @vitest-environment jsdom
import { describe, it, expect, vi } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { Button } from './Button'

// Scanning, filing an issue, dispatching a fix — these take seconds, and until the answer came back
// the button looked untouched. So people pressed it again, and Glyph filed the issue twice or
// dispatched the same fix twice. A button whose handler is still running disables itself: it stops
// the double-send, and the dimming is the "I heard you" that was missing.
describe('Button', () => {
  const deferred = () => {
    let resolve!: () => void
    const promise = new Promise<void>((r) => { resolve = r })
    return { promise, resolve }
  }

  it('disables itself while an async handler is still running', async () => {
    const { promise, resolve } = deferred()
    const onClick = vi.fn(() => promise)
    render(<Button onClick={onClick}>Fix</Button>)
    const btn = screen.getByRole('button') as HTMLButtonElement

    fireEvent.click(btn)
    await waitFor(() => expect(btn.disabled).toBe(true))

    fireEvent.click(btn)
    fireEvent.click(btn)
    expect(onClick).toHaveBeenCalledTimes(1)      // the extra presses go nowhere

    resolve()
    await waitFor(() => expect(btn.disabled).toBe(false))
  })

  it('becomes usable again when the handler fails', async () => {
    vi.spyOn(console, 'error').mockImplementation(() => {})
    // keep the test's own reference handled too — Button attaches to a derived chain, not this one
    const failing = () => { const p = Promise.reject(new Error('boom')); p.catch(() => {}); return p }
    const onClick = vi.fn(failing)
    render(<Button onClick={onClick}>Fix</Button>)
    const btn = screen.getByRole('button') as HTMLButtonElement
    fireEvent.click(btn)
    await waitFor(() => expect(btn.disabled).toBe(false))
    fireEvent.click(btn)
    expect(onClick).toHaveBeenCalledTimes(2)      // a failed action must not wedge the button
  })

  it('leaves a synchronous handler alone', () => {
    const onClick = vi.fn()
    render(<Button onClick={onClick}>Toggle</Button>)
    const btn = screen.getByRole('button') as HTMLButtonElement
    fireEvent.click(btn)
    fireEvent.click(btn)
    expect(btn.disabled).toBe(false)
    expect(onClick).toHaveBeenCalledTimes(2)      // toggles and tabs must stay instant
  })

  it('still honours an explicit disabled', () => {
    const onClick = vi.fn()
    render(<Button disabled onClick={onClick}>Scan</Button>)
    fireEvent.click(screen.getByRole('button'))
    expect(onClick).not.toHaveBeenCalled()
  })

  it('marks itself busy for assistive tech', async () => {
    const { promise, resolve } = deferred()
    render(<Button onClick={() => promise}>Fix</Button>)
    const btn = screen.getByRole('button')
    fireEvent.click(btn)
    await waitFor(() => expect(btn.getAttribute('aria-busy')).toBe('true'))
    resolve()
    await waitFor(() => expect(btn.getAttribute('aria-busy')).toBe(null))
  })
})

// The decision on a waiting card (a question, an approval, a password) is painted in the card's own
// warn, per the Terminal Night artboard. Its label is --bg: the themes hold --warn to 4.5:1 against
// --bg in every theme (themes.test.ts), dark or light, so the pair is readable wherever it lands.
describe('Button warn variant', () => {
  it('fills with --warn and labels with --bg', () => {
    render(<Button variant="warn">Yes</Button>)
    const b = screen.getByText('Yes')
    expect(b.className).toContain('bg-[var(--warn)]')
    expect(b.className).toContain('text-[var(--bg)]')
  })
})
