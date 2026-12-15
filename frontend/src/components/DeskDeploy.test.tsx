import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { DeskDeploy } from './DeskDeploy'
import { api } from '../lib/api'
import { useParts } from '../store/parts'
vi.mock('../lib/api')
vi.mock('../store/confirm', () => ({ confirmAction: vi.fn().mockResolvedValue(true) }))

const CAND = [
  { folder: '/v/deploy-beta', command: './deploy.sh', label: 'deploy-beta: ./deploy.sh', about: 'Deploy the api to beta.',
    warning: '', suggested_url: 'https://beta.example.com', covers: ['acme-api'] },
  { folder: '/v/site', command: 'npm run deploy', label: 'site: npm run deploy', about: '`deploy`: next build',
    warning: 'This looks like it runs ON the server (it restarts pm2).', suggested_url: '', covers: ['site'] },
]
const DEPLOY = { id: 'd1', project_id: 'p1', folder: '/v/deploy-beta', command: './deploy.sh',
  beta_url: 'https://beta.example.com', fingerprint: 'f', parts: ['acme-api'], state: 'ok', confirmed_at: 1 }

describe('DeskDeploy — the beta deploy in Parts', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    ;(api.getDeploys as any).mockResolvedValue({ ok: true, deploys: [] })
    ;(api.getDeployCandidates as any).mockResolvedValue({ ok: true, candidates: CAND })
    ;(api.confirmDeploy as any).mockResolvedValue({ ok: true, deploy: DEPLOY })
    ;(api.getBetaAccounts as any).mockResolvedValue({ ok: true, user: 'missing', admin: 'missing' })
    ;(api.makeBetaAccounts as any).mockResolvedValue({ ok: true, session_id: 's9' })
    useParts.setState({ parts: [{ id: 'a', name: 'acme-api' }, { id: 'b', name: 'site' }] } as never)
  })

  it('lists candidates with warning and prefilled url and parts', async () => {
    render(<DeskDeploy projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Find deploy scripts' }))
    expect(await screen.findByText('Deploy the api to beta.')).toBeInTheDocument()
    expect(screen.getByText(/runs ON the server/)).toBeInTheDocument()
    fireEvent.click(screen.getAllByRole('button', { name: 'Choose' })[0])
    expect((screen.getByLabelText('Beta address') as HTMLInputElement).value).toBe('https://beta.example.com')
    expect((screen.getByLabelText('acme-api') as HTMLInputElement).checked).toBe(true)
    expect((screen.getByLabelText('site') as HTMLInputElement).checked).toBe(false)
  })

  it('use this sends the chosen command, url and parts', async () => {
    render(<DeskDeploy projectId="p1" />)
    fireEvent.click(await screen.findByRole('button', { name: 'Find deploy scripts' }))
    fireEvent.click((await screen.findAllByRole('button', { name: 'Choose' }))[0])
    fireEvent.click(screen.getByLabelText('site'))
    fireEvent.click(screen.getByRole('button', { name: 'Use this' }))
    await waitFor(() => expect(api.confirmDeploy).toHaveBeenCalledWith('p1', {
      folder: '/v/deploy-beta', command: './deploy.sh', beta_url: 'https://beta.example.com',
      parts: ['acme-api', 'site'] }))
  })

  it('a script changed since it was confirmed offers confirm again before any deploy is due', async () => {
    ;(api.getDeploys as any).mockResolvedValue({ ok: true, deploys: [{ ...DEPLOY, state: 'ok', changed: true }] })
    render(<DeskDeploy projectId="p1" />)
    expect(await screen.findByText(/the script changed since you confirmed it/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Confirm again' })).toBeInTheDocument()
  })

  it('a failed deploy offers confirm again', async () => {
    ;(api.getDeploys as any).mockResolvedValue({ ok: true, deploys: [{ ...DEPLOY, state: 'failed' }] })
    render(<DeskDeploy projectId="p1" />)
    expect(await screen.findByText(/failed — confirm again/)).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'Confirm again' }))
    await waitFor(() => expect(api.confirmDeploy).toHaveBeenCalledWith('p1', {
      folder: '/v/deploy-beta', command: './deploy.sh', beta_url: 'https://beta.example.com',
      parts: ['acme-api'] }))
  })

  it('make accounts opens the session', async () => {
    ;(api.getDeploys as any).mockResolvedValue({ ok: true, deploys: [DEPLOY] })
    const open = vi.fn()
    render(<DeskDeploy projectId="p1" onOpenSession={open} />)
    fireEvent.click(await screen.findByRole('button', { name: "Make Glyph's beta accounts" }))
    await waitFor(() => expect(open).toHaveBeenCalledWith('p1', 's9'))
    expect(api.makeBetaAccounts).toHaveBeenCalledWith('p1', 'd1')
  })

  it('accounts never show values', async () => {
    ;(api.getDeploys as any).mockResolvedValue({ ok: true, deploys: [DEPLOY] })
    ;(api.getBetaAccounts as any).mockResolvedValue({ ok: true, user: 'ok', admin: 'missing' })
    const { container } = render(<DeskDeploy projectId="p1" />)
    expect(await screen.findByText(/user ✓/)).toBeInTheDocument()
    expect(screen.getByText(/admin —/)).toBeInTheDocument()
    expect(container.querySelector('input[type="password"]')).toBeNull()
  })
})
