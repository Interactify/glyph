import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { WorkLine } from './WorkLine'
import { api } from '../lib/api'
vi.mock('../lib/api')

describe('WorkLine', () => {
  beforeEach(() => vi.resetAllMocks())

  it('says the default branch is the line when none is chosen', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({ ok: true, branch: '', parts: [] })
    render(<WorkLine projectId="p1" />)
    expect(await screen.findByText(/each repository's default branch/i)).toBeInTheDocument()
  })

  it('shows the line and how much is waiting to be tested', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta',
      parts: [{ part: 'api', root: '/a', exists: true, on_remote: true, ahead: 2, default_branch: 'main' },
              { part: 'web', root: '/w', exists: true, on_remote: true, ahead: 1, default_branch: 'main' }],
    })
    render(<WorkLine projectId="p1" />)
    expect(await screen.findByText('beta')).toBeInTheDocument()
    expect(await screen.findByText(/3 commits to test and merge/)).toBeInTheDocument()
  })

  it('sets the line the user types', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({ ok: true, branch: '', parts: [] })
    ;(api.setAutopilotWorkBranch as any).mockResolvedValue({ ok: true, branch: 'beta', created: [], parts: [] })
    render(<WorkLine projectId="p1" />)
    fireEvent.click(await screen.findByText('Choose branch'))
    fireEvent.change(screen.getByLabelText(/branch autopilot works on/i), { target: { value: 'beta' } })
    fireEvent.click(screen.getByText('Use'))
    await waitFor(() => expect(api.setAutopilotWorkBranch).toHaveBeenCalledWith('p1', 'beta', false))
  })

  // A missing branch is reported, never invented: creating it in a repository that has no such
  // concept is the user's decision, so it takes their click.
  it('names the repositories missing the branch and creates it only on request', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta',
      parts: [{ part: 'api', root: '/a', exists: true, on_remote: true, ahead: 0, default_branch: 'main' },
              { part: 'web', root: '/w', exists: false, on_remote: false, ahead: 0, default_branch: 'main' }],
    })
    ;(api.setAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta', created: ['web'],
      parts: [{ part: 'web', root: '/w', exists: true, on_remote: true, ahead: 0, default_branch: 'main' }],
    })
    render(<WorkLine projectId="p1" />)
    expect(await screen.findByText(/missing in web/)).toBeInTheDocument()
    expect(api.setAutopilotWorkBranch).not.toHaveBeenCalled()
    fireEvent.click(screen.getByText('Create it'))
    await waitFor(() => expect(api.setAutopilotWorkBranch).toHaveBeenCalledWith('p1', 'beta', true))
  })

  // The live failure this guards: four repositories had a local `beta`, origin had none, and the
  // first fix to reach delivery could not open its PR — GitHub answered "Base ref must be a branch"
  // after the fix branch had already been pushed.
  it('says when the line exists locally but never reached GitHub, and offers to push it', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta',
      parts: [{ part: 'api', root: '/a', exists: true, on_remote: false, ahead: 0, default_branch: 'main' }],
    })
    ;(api.setAutopilotWorkBranch as any).mockResolvedValue({ ok: true, branch: 'beta', created: [], problems: [], parts: [] })
    render(<WorkLine projectId="p1" />)
    expect(await screen.findByText(/not on GitHub in/)).toBeInTheDocument()
    fireEvent.click(screen.getByText('Push it'))
    await waitFor(() => expect(api.setAutopilotWorkBranch).toHaveBeenCalledWith('p1', 'beta', true))
  })

  it('says so when the branch was made but the push was refused', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta',
      parts: [{ part: 'api', root: '/a', exists: false, on_remote: false, ahead: 0, default_branch: 'main' }],
    })
    ;(api.setAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta', created: ['api'],
      problems: ['api: created locally but not pushed — no write access'], parts: [],
    })
    const { useToasts } = await import('../store/toasts')
    render(<WorkLine projectId="p1" />)
    fireEvent.click(await screen.findByText('Create it'))
    await waitFor(() => expect(useToasts.getState().toasts.some((t: any) => /not pushed/.test(t.text))).toBe(true))
  })

  // The step the line exists for. Without it the counter is a warning about a dead end.
  it('offers to release the line once it carries work, and says which repos got a PR', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta',
      parts: [{ part: 'api', root: '/a', exists: true, on_remote: true, ahead: 3, default_branch: 'main' }],
    })
    ;(api.releaseWorkBranch as any).mockResolvedValue({
      ok: true, opened: [{ part: 'api', url: 'https://gh/pr/9', ahead: 3 }], problems: [], skipped: [],
    })
    const { useToasts } = await import('../store/toasts')
    render(<WorkLine projectId="p1" />)
    fireEvent.click(await screen.findByText(/Release 3 commits/))
    await waitFor(() => expect(api.releaseWorkBranch).toHaveBeenCalledWith('p1', ['api']))
    await waitFor(() => expect(useToasts.getState().toasts.some((t: any) => /api/.test(t.text))).toBe(true))
  })

  // One repository without the line on GitHub used to hide Release for the whole project, including
  // the repositories that had it. Readiness is per repository, and the release names what it covers.
  it('releases the repositories that have the line while another one does not', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta',
      parts: [{ part: 'api', root: '/a', exists: true, on_remote: true, ahead: 3, default_branch: 'main' },
              { part: 'site', root: '/s', exists: true, on_remote: true, ahead: 1, default_branch: 'main' },
              { part: 'web', root: '/w', exists: true, on_remote: false, ahead: 2, default_branch: 'main' }],
    })
    ;(api.releaseWorkBranch as any).mockResolvedValue({ ok: true, opened: [], problems: [], skipped: [] })
    render(<WorkLine projectId="p1" />)
    expect(await screen.findByText(/not on GitHub in web/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Release 4 commits in api, site' }))
    await waitFor(() => expect(api.releaseWorkBranch).toHaveBeenCalledWith('p1', ['api', 'site']))
  })

  it('offers no release when no repository has work on the line on GitHub', async () => {
    ;(api.getAutopilotWorkBranch as any).mockResolvedValue({
      ok: true, branch: 'beta',
      parts: [{ part: 'api', root: '/a', exists: true, on_remote: false, ahead: 3, default_branch: 'main' },
              { part: 'web', root: '/w', exists: true, on_remote: true, ahead: 0, default_branch: 'main' }],
    })
    render(<WorkLine projectId="p1" />)
    expect(await screen.findByText(/not on GitHub in api/)).toBeInTheDocument()
    expect(screen.queryByText(/^Release /)).toBeNull()
  })

})
