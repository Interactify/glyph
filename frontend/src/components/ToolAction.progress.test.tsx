// @vitest-environment jsdom
import { describe, it, expect } from 'vitest'
import { render, screen } from '@testing-library/react'
import { ToolActionRow } from './ToolAction'

describe('ToolActionRow progress', () => {
  it('shows how far a running call has got', () => {
    render(<ToolActionRow action={{ tool: 'image', status: 'running', args: '{"path":"a.png"}', progress: 'step 12/40' }} />)
    expect(screen.getByText('step 12/40')).toBeTruthy()
  })

  it('drops it once the call has finished', () => {
    render(<ToolActionRow action={{ tool: 'image', status: 'done', args: '{"path":"a.png"}', progress: 'step 40/40' }} />)
    expect(screen.queryByText('step 40/40')).toBeNull()
  })

  it('a call that has not begun reads as waiting, not running', () => {
    const { container } = render(<ToolActionRow action={{ tool: 'delegate', status: 'running', args: '{"tasks":["Review it"]}',
                                       progress: 'waiting for: Fix the login', waiting: true }} />)
    expect(screen.getByText('waiting for: Fix the login')).toBeTruthy()
    expect(screen.getByRole('img', { name: 'waiting' })).toBeTruthy()
    expect(screen.queryByRole('img', { name: 'running' })).toBeNull()
    expect(container.querySelector('.g-scan')).toBeNull()
  })

  it('a finished call is never drawn waiting, whatever was said before', () => {
    render(<ToolActionRow action={{ tool: 'delegate', status: 'done', args: '{}', summary: 'started in the background',
                                    progress: 'waiting for: Fix the login', waiting: true }} />)
    expect(screen.queryByRole('img', { name: 'waiting' })).toBeNull()
    expect(screen.getByRole('img', { name: 'done' })).toBeTruthy()
  })
})
