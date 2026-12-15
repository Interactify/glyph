// @vitest-environment jsdom
import { describe, it, expect, beforeEach, vi } from 'vitest'
import { render, screen } from '@testing-library/react'

vi.mock('../lib/api', () => ({ api: {} }))

import { ActionsSection } from './Actions'
import { useConflicts } from '../store/conflicts'
import { usePasswords } from '../store/passwords'
import { useApprovals } from '../store/approvals'
import { useVerify } from '../store/verify'
import { useSessions } from '../store/sessions'

// Session 6bacac55…: a verifier that outgrew its window ended with no text, and the card said
// "Verification rejected" over findings that did not exist. No verdict is not a rejection.
beforeEach(() => {
  usePasswords.setState({ pending: [] })
  useApprovals.setState({ pending: [] })
  useConflicts.setState({ pending: [], busy: {} } as any)
  useSessions.setState({ selectedId: 's1' } as any)
})

describe('the verification escalation card', () => {
  it('says verification could not complete when there was no verdict', () => {
    useVerify.setState({ escalations: [{ id: 'e1', incomplete: true, feedback:
      'Verification could not complete — the verifier outgrew its 32,768-token context window.' }] })
    render(<ActionsSection />)
    expect(screen.getByText(/verification could not complete/i, { selector: 'div' })).toBeTruthy()
    expect(screen.queryByText(/verification rejected/i)).toBeNull()
    expect(screen.getByRole('button', { name: /verify again/i })).toBeTruthy()
  })

  it('still says rejected for a real rejection', () => {
    useVerify.setState({ escalations: [{ id: 'e2', feedback: 'The plan names a missing file.' }] })
    render(<ActionsSection />)
    expect(screen.getByText(/verification rejected/i)).toBeTruthy()
    expect(screen.getByRole('button', { name: /retry/i })).toBeTruthy()
  })
})
