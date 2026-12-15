import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'

// `opts` is declared so the last test can read what the dialog was actually asked to say — a
// zero-arg vi.fn types mock.calls[0][0] as an empty tuple and tsc rejects the read.
const confirmAction = vi.fn(async (opts: Record<string, unknown>) => true)
vi.mock('../store/confirm', () => ({
  confirmAction: (o: unknown) => confirmAction(o as Record<string, unknown>),
}))
const resetProjectLearning = vi.fn(async () => ({ ok: true }))
vi.mock('../store/projectReset', () => ({
  resetProjectLearning: (...a: unknown[]) => resetProjectLearning(...(a as [])),
}))

import { ResetProjectCard } from './ResetProjectCard'
import { useToasts } from '../store/toasts'

const press = () => fireEvent.click(screen.getByRole('button', { name: /forget/i }))
const toastText = () => useToasts.getState().toasts.map((t) => t.text).join(' | ')

describe('ResetProjectCard', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    confirmAction.mockResolvedValue(true)
    useToasts.setState({ toasts: [] })
  })

  it('confirms first, then resets', async () => {
    render(<ResetProjectCard projectId="p1" />)
    press()
    await waitFor(() => expect(resetProjectLearning).toHaveBeenCalledWith('p1'))
  })

  it('does nothing when cancelled', async () => {
    confirmAction.mockResolvedValueOnce(false)
    render(<ResetProjectCard projectId="p1" />)
    press()
    // wait for the dialog promise to settle first — asserting "not called" immediately would pass
    // even if cancelling DID reset, since the reset is only reached after the await.
    await waitFor(() => expect(confirmAction).toHaveBeenCalled())
    await Promise.resolve()
    expect(resetProjectLearning).not.toHaveBeenCalled()
  })

  it('names what is kept and what is left alone, and asks nothing else', async () => {
    render(<ResetProjectCard projectId="p1" />)
    press()
    await waitFor(() => expect(confirmAction).toHaveBeenCalled())
    const opts = confirmAction.mock.calls[0][0] as { body: string; danger: boolean; checkbox?: unknown }
    expect(opts.danger).toBe(true)
    expect(opts.body).toMatch(/parts/i)
    expect(opts.body).toMatch(/docs\/components/)
    expect(opts.body).toMatch(/\.glyph/)
    expect(opts.checkbox).toBeUndefined()
  })

  // The three GitHub watermarks (`github_processed`/`github_watched`/`github_reviewed`) are keyed by
  // repo slug, so a reset does not clear them — see `Database.clear_project_learning`'s docstring for
  // why that is the decision. A dialog that says "forget everything Glyph learned" while Glyph keeps
  // refusing to look at every issue it already handled owes the user that sentence, especially now
  // that every session and notification which could explain the refusal is being deleted.
  it('says the GitHub issues Glyph already handled stay handled', async () => {
    render(<ResetProjectCard projectId="p1" />)
    press()
    await waitFor(() => expect(confirmAction).toHaveBeenCalled())
    const opts = confirmAction.mock.calls[0][0] as { body: string }
    expect(opts.body).toMatch(/already handled/i)
    expect(opts.body).toMatch(/issue/i)
  })

  // Fix round 1 caught the copy asserting a MECHANISM ("a session with a working directory keeps
  // its tree there") that `resolve_blueprint_base` does not actually guarantee — it prefers
  // whichever base already holds the tree, so a tree first written before a working dir was set
  // stays in Glyph's own folder even after one is set. The fix replaced the mechanism claim with
  // an outcome claim tied to WHERE the tree was first written. These two assertions exist so that
  // if the copy drifts back to promising survival by "has a working directory" instead of "was
  // first written there", or drops the always-goes claim for scope answers, this test fails —
  // they do not and cannot verify the claim is TRUE against blueprint.py, only that the specific
  // wording survives; see the report for why that is the honest limit of a substring match here.
  it('ties the task tree\'s fate to where it was first written, not to the session\'s current state', async () => {
    render(<ResetProjectCard projectId="p1" />)
    press()
    await waitFor(() => expect(confirmAction).toHaveBeenCalled())
    const opts = confirmAction.mock.calls[0][0] as { body: string }
    expect(opts.body).toMatch(/first written/i)
    expect(opts.body).not.toMatch(/session with a working directory keeps/i)
    expect(opts.body).toMatch(/every session's scope answers go/i)
  })

  // A partial failure is the case where the server destroyed the MOST: every DB row is already gone
  // (`reset_project_state` clears them before it touches the directory) and only part of the
  // directory refused. Reporting that as a plain failure tells the user nothing happened, which is
  // the opposite of the truth — so the toast has to say the learning IS gone AND name the entries
  // still on disk. `lib/api.ts` states the same rule for `devenvStop`.
  it('says the learning is gone and names the entries that would not, on a partial failure', async () => {
    resetProjectLearning.mockResolvedValueOnce(
      { ok: false, error: 'could not remove: improve', failed: ['improve', 'skills'] } as never)
    render(<ResetProjectCard projectId="p1" />)
    press()
    await waitFor(() => expect(useToasts.getState().toasts).toHaveLength(1))
    expect(toastText()).toMatch(/improve/)
    expect(toastText()).toMatch(/skills/)
    expect(toastText()).toMatch(/gone|deleted|removed/i)   // not "Reset failed", which would be a lie
    expect(useToasts.getState().toasts[0].type).toBe('error')
  })

  it('still reports a refusal that changed nothing as a plain failure', async () => {
    // No `failed` key at all — the endpoint returned before `reset_project_state` ran, so nothing
    // was deleted and there is nothing to name.
    resetProjectLearning.mockResolvedValueOnce({ ok: false, error: 'still running: s0' } as never)
    render(<ResetProjectCard projectId="p1" />)
    press()
    await waitFor(() => expect(useToasts.getState().toasts).toHaveLength(1))
    expect(toastText()).toBe('still running: s0')
  })

  it('is inert without a project', () => {
    render(<ResetProjectCard projectId={null} />)
    expect(screen.getByRole('button', { name: /forget/i })).toBeDisabled()
  })
})
