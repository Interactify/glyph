// @vitest-environment jsdom
import { describe, it, expect } from 'vitest'
import { render, fireEvent } from '@testing-library/react'
import { ToolActionRow, wasOpened } from './ToolAction'

const action = (at: number) => ({ id: 'k1', tool: 'shell', args: JSON.stringify({ command: 'ls -la' }),
                                  status: 'done' as const, summary: 'exit 0', at })

describe('an open step keeps being remembered when its start time is corrected', () => {
  it('the live stamp replaced by the recorded one, the step is still known as open', () => {
    const { container, rerender } = render(<ToolActionRow action={action(1000)} />)
    fireEvent.click(container.querySelector('button') as HTMLElement)
    rerender(<ToolActionRow action={action(1003)} />)   // the timeline arrived: the server's time
    expect(wasOpened('k1', 1003)).toBe(true)
  })
})
