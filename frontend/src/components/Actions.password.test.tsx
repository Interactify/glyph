// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ActionsSection } from './Actions'
import { usePasswords } from '../store/passwords'
import { useApprovals } from '../store/approvals'
import { useVerify } from '../store/verify'

beforeEach(() => {
  vi.stubGlobal('fetch', vi.fn(async () => ({ json: async () => ({}) })) as any)
  usePasswords.setState({ pending: [] })
  useApprovals.setState({ pending: [] })
  useVerify.setState({ escalations: [] })
})

describe('the sudo password card', () => {
  it('shows which machine is asking, so two servers are not one identical prompt', () => {
    usePasswords.setState({ pending: [{ id: 'p1', prompt: 'sudo password for prod' }] })
    render(<ActionsSection />)
    expect(screen.getByText('sudo password for prod')).toBeTruthy()
  })

  it('says the password is kept for the session', () => {
    // The card used to read "Passed only to sudo", which invites the reading that nothing is
    // kept. It IS held in backend memory until the session ends — say so, or the reassurance
    // is a small lie and the user cannot tell why they stopped being asked.
    usePasswords.setState({ pending: [{ id: 'p1', prompt: 'sudo password required' }] })
    render(<ActionsSection />)
    expect(screen.getByText(/kept in memory for this session/i)).toBeTruthy()
  })
})
