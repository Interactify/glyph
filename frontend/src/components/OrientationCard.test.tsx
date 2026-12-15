import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { OrientationCard } from './OrientationCard'
import { api } from '../lib/api'
vi.mock('../lib/api')

// `opts` is declared so the confirmation-copy test can read what the dialog was actually asked to
// say — a zero-arg vi.fn types mock.calls[0][0] as an empty tuple and tsc rejects the read.
const confirmAction = vi.fn(async (_opts: Record<string, unknown>) => true)
vi.mock('../store/confirm', () => ({
  confirmAction: (o: unknown) => confirmAction(o as Record<string, unknown>),
}))

const orientation = (over = {}) => ({
  part: 'backend',
  path_prefixes: [{ files: 'routes/api*.php', prefix: '/api' }],
  build_dirs: ['out'], own_hosts: ['api.example.com'],
  evidence: [{ path: 'routes/api.php', sha: 'abc' }],
  note: 'RouteServiceProvider', source: 'declared', ...over,
})


// Redesign A2 Task 5: Edit and Forget moved off the card into its RowMenu.
async function fromMenu(item: RegExp) {
  fireEvent.click(await screen.findByRole('button', { name: 'Orientation actions' }))
  fireEvent.click(screen.getByRole('menuitem', { name: item }))
}

describe('OrientationCard', () => {
  beforeEach(() => vi.resetAllMocks())

  it('says what it knows about the repository', async () => {
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/routes\/api\*\.php/)).toBeInTheDocument()
    expect(screen.getByText('/api')).toBeInTheDocument()
    expect(screen.getByText('out')).toBeInTheDocument()
  })

  it('shows the evidence a claim rests on, not just the claim', async () => {
    // The card rendered path_prefixes, build_dirs and own_hosts and nothing else: `evidence`
    // appeared only inside the stale block, and `note` and `source` never appeared at all — so the
    // panel that exists to make an orientation legible showed assertions with nothing to check them
    // against.
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText('routes/api.php')).toBeInTheDocument()
    expect(screen.getByText('RouteServiceProvider')).toBeInTheDocument()
    expect(screen.getByText(/declared by hand/i)).toBeInTheDocument()
  })

  it('does not let a machine-written orientation look hand-written', async () => {
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: orientation({ source: 'derived' }), stale: [],
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/derived by glyph/i)).toBeInTheDocument()
    expect(screen.queryByText(/declared by hand/i)).not.toBeInTheDocument()
    // No claim about completeness was ever recorded — the card must not invent one.
    expect(screen.queryByText(/unfinished/i)).not.toBeInTheDocument()
  })

  it('says a derived orientation was not finished being checked', async () => {
    // A run that was stopped or died before finishing still writes what it verified so far — the
    // claims on this card are real, but a user has a right to know they were not finished being
    // checked before deciding whether to trust them.
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: orientation({ source: 'derived', complete: false }), stale: [],
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/derived by glyph — unfinished, from/i)).toBeInTheDocument()
  })

  it('does not mark a derived orientation that finished', async () => {
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: orientation({ source: 'derived', complete: true }), stale: [],
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/derived by glyph — from/i)).toBeInTheDocument()
    expect(screen.queryByText(/unfinished/i)).not.toBeInTheDocument()
  })

  it('marks the evidence entry that no longer holds where the claims are listed', async () => {
    // Both lists name the same file. Without the marker the evidence list silently vouches for a
    // file the warning block below is simultaneously disowning.
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: orientation(), stale: ['routes/api.php'],
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/routes\/api\.php — changed since it was read/)).toBeInTheDocument()
  })

  it('says so when the claims rest on nothing checkable', async () => {
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: orientation({ evidence: [], note: '' }), stale: [],
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/no file was recorded/i)).toBeInTheDocument()
  })

  it('invites you to describe the repository when nothing is known yet', async () => {
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: null, stale: [], deferred: false,
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/nothing recorded/i)).toBeInTheDocument()
    expect(screen.getByText(/describe how this repository resolves its paths/i)).toBeInTheDocument()
  })

  it('says a scan left this part for next time, not that nothing was ever recorded', async () => {
    // A scan only explains a couple of parts per press. A part beyond that budget renders the same
    // blank card as one that was never scanned at all — the two must not read the same way, and
    // this one must not be worded as a queue: nothing runs on its own, only the next Scan press
    // picks it up.
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: null, stale: [], deferred: true,
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/not part of the last scan/i)).toBeInTheDocument()
    expect(screen.queryByText(/nothing recorded/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/describe how this repository resolves its paths/i)).not.toBeInTheDocument()
    expect(screen.queryByText(/queue|queued|waiting to be processed|pending/i)).not.toBeInTheDocument()
  })

  it('names the assumption that may no longer hold when evidence changed', async () => {
    ;(api.getOrientation as any).mockResolvedValue({
      ok: true, orientation: orientation(), stale: ['routes/api.php'],
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText(/may no longer hold/i)).toBeInTheDocument()
    expect(screen.getByText('routes/api.php')).toBeInTheDocument()
  })

  it('Parts › Orientation actions › edit', async () => {
    // saves an edit
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    ;(api.putOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    render(<OrientationCard projectId="p1" partId="a" />)
    await fromMenu(/edit/i)
    fireEvent.change(screen.getByRole('textbox'), {
      target: { value: JSON.stringify({ ...orientation(), build_dirs: ['out', 'public/js'] }) },
    })
    fireEvent.click(screen.getByRole('button', { name: /^save$/i }))
    await waitFor(() => expect(api.putOrientation).toHaveBeenCalled())
    const body = (api.putOrientation as any).mock.calls[0][2]
    expect(body.build_dirs).toEqual(['out', 'public/js'])
  })

  it('surfaces a rejected edit instead of silently discarding it', async () => {
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    render(<OrientationCard projectId="p1" partId="a" />)
    await fromMenu(/edit/i)
    fireEvent.change(screen.getByRole('textbox'), { target: { value: '{ not json' } })
    fireEvent.click(screen.getByRole('button', { name: /^save$/i }))
    expect(await screen.findByText(/could not be read as json/i)).toBeInTheDocument()
    expect(api.putOrientation).not.toHaveBeenCalled()
  })

  it('Parts › Orientation actions › forget', async () => {
    // forgets an orientation and falls back to the empty state
    // The targeted undo for a claim that should not be there at all — editing cannot express that.
    confirmAction.mockResolvedValueOnce(true)
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    ;(api.deleteOrientation as any).mockResolvedValue({ ok: true, orientation: null, stale: [] })
    render(<OrientationCard projectId="p1" partId="a" />)
    await fromMenu(/forget/i)
    await waitFor(() => expect(api.deleteOrientation).toHaveBeenCalledWith('p1', 'a'))
    expect(await screen.findByText(/nothing recorded/i)).toBeInTheDocument()
  })

  it('names every field it destroys, the note included', async () => {
    // The confirmation enumerated path_prefixes, build_dirs, own_hosts and evidence — but
    // `OrientationStore.delete` removes the whole record, `note` with it, and the card renders that
    // note right above the button. A confirmation listing four of the five things it destroys is
    // the exact failure this branch spent two fix rounds avoiding.
    confirmAction.mockResolvedValueOnce(true)
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    ;(api.deleteOrientation as any).mockResolvedValue({ ok: true, orientation: null, stale: [] })
    render(<OrientationCard projectId="p1" partId="a" />)
    expect(await screen.findByText('RouteServiceProvider')).toBeInTheDocument()   // it IS on screen
    await fromMenu(/forget/i)
    await waitFor(() => expect(confirmAction).toHaveBeenCalled())
    const { body } = confirmAction.mock.calls[0][0] as { body: string }
    for (const field of [/path prefix/i, /build director/i, /host/i, /note/i, /evidence/i]) {
      expect(body).toMatch(field)
    }
  })

  it('keeps the orientation when the confirmation is cancelled', async () => {
    confirmAction.mockResolvedValueOnce(false)
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    render(<OrientationCard projectId="p1" partId="a" />)
    await fromMenu(/forget/i)
    await waitFor(() => expect(confirmAction).toHaveBeenCalled())
    await Promise.resolve()
    expect(api.deleteOrientation).not.toHaveBeenCalled()
    expect(screen.getByText('/api')).toBeInTheDocument()
  })

  it('surfaces a refused delete instead of pretending it worked', async () => {
    confirmAction.mockResolvedValueOnce(true)
    ;(api.getOrientation as any).mockResolvedValue({ ok: true, orientation: orientation(), stale: [] })
    ;(api.deleteOrientation as any).mockResolvedValue({
      ok: false, error: 'no such part in this project', orientation: null, stale: [],
    })
    render(<OrientationCard projectId="p1" partId="a" />)
    await fromMenu(/forget/i)
    await waitFor(() => expect(api.deleteOrientation).toHaveBeenCalled())
    expect(screen.getByText('/api')).toBeInTheDocument()   // still showing what is really stored
  })
})
