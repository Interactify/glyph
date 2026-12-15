import { render, screen, fireEvent, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { ConfirmDialog } from './ConfirmDialog'
import { confirmAction, useConfirm } from '../store/confirm'

// This dialog is the one thing on screen whose keyboard shortcut destroys something: while it is
// open it listens on `window`, and Enter there means "yes, discard it". A window listener hears
// every keystroke in the app, including keystrokes belonging to whatever is drawn ON TOP of it —
// which is how ⌘K then Enter, meant as navigation, confirmed a discard nobody could see.
describe('ConfirmDialog and the keyboard', () => {
  const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })

  beforeEach(() => {
    useConfirm.setState({ open: false, opts: null, resolve: null, checked: false })
  })

  function ask() {
    const answer = vi.fn()
    render(<ConfirmDialog />)
    act(() => { void confirmAction({ title: 'Discard these changes?', danger: true }).then(answer) })
    return answer
  }

  it('is answered yes by Enter and no by Escape, from anywhere', async () => {
    const yes = ask()
    fireEvent.keyDown(document.body, { key: 'Enter' })
    await settle()
    expect(yes).toHaveBeenCalledWith(true)

    const no = ask()
    fireEvent.keyDown(document.body, { key: 'Escape' })
    await settle()
    expect(no).toHaveBeenCalledWith(false)
  })

  // The second lock behind the command palette's own containment. Every overlay worth the name
  // calls `preventDefault` on the keys it acts on; not all of them will remember `stopPropagation`,
  // and the cost of forgetting here is a deletion confirmed on someone's behalf. A key that has
  // already been claimed is not an answer to this question.
  it('does not answer on a keystroke another handler has already acted on', async () => {
    const claimed = (e: KeyboardEvent) => e.preventDefault()
    // Before the dialog mounts, so it runs first — the order the overlay above it would have.
    window.addEventListener('keydown', claimed)
    try {
      const answer = ask()
      fireEvent.keyDown(document.body, { key: 'Enter' })
      fireEvent.keyDown(document.body, { key: 'Escape' })
      await settle()
      expect(answer).not.toHaveBeenCalled()
      expect(useConfirm.getState().open).toBe(true)
      expect(screen.getByText('Discard these changes?')).toBeInTheDocument()
    } finally {
      window.removeEventListener('keydown', claimed)
    }
  })

  it('stops listening once it is closed, so a later Enter answers nothing', async () => {
    const answer = ask()
    fireEvent.click(screen.getByRole('button', { name: /annullér/i }))
    await settle()
    expect(answer).toHaveBeenCalledWith(false)
    answer.mockClear()
    fireEvent.keyDown(document.body, { key: 'Enter' })
    await settle()
    expect(answer).not.toHaveBeenCalled()
  })
})
