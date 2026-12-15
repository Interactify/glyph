// @vitest-environment jsdom
import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { ToolActionRow } from './ToolAction'
import { toolActionFromThread } from '../lib/threadRows'
import { useSessionState } from '../store/sessionState'

const open = () => fireEvent.click(screen.getByRole('button', { expanded: false }))

describe('the video in the conversation', () => {
  it('is visible without opening the row, and only once when the row is opened', () => {
    // 2026-10-09: the person made two videos and saw no player — it lived only inside the
    // collapsed row's details, and every test here opened the row before looking.
    const { container } = render(
      <ToolActionRow sessionId="s1" action={{
        id: 'call_9', tool: 'video', status: 'done', args: '{"prompt":"a fox"}', hasVideo: true,
        result: { ok: true, path: 'v.mp4', seconds: 5, size: 100, seed: 1, render_s: 60 } }} />)
    expect(container.querySelectorAll('video')).toHaveLength(1)
    open()
    expect(container.querySelectorAll('video')).toHaveLength(1)
  })

  it('plays an ok result inline, seekable, never on its own', () => {
    const { container } = render(
      <ToolActionRow sessionId="s1" action={{
        id: 'call_9', tool: 'video', status: 'done', args: '{"prompt":"a fox"}', hasVideo: true,
        result: { ok: true, path: 'v.mp4', seconds: 5, size: 100, seed: 1, render_s: 60 } }} />)
    open()
    const v = container.querySelector('video')!
    expect(v.getAttribute('src')).toMatch(/\/api\/sessions\/s1\/videos\/call_9\.mp4$/)
    expect(v.hasAttribute('controls')).toBe(true)
    expect(v.hasAttribute('playsinline')).toBe(true)
    expect(v.getAttribute('preload')).toBe('metadata')
    expect(v.hasAttribute('autoplay')).toBe(false)
    expect(v.parentElement!.className).toContain('max-w-full')
  })

  it('an ok render with no session copy shows no player (outside a run, or the copy failed)', () => {
    // Every surface carries hasVideo (live event, timeline, threads, activity); a player built
    // from ok alone pointed at a file that does not exist and showed a broken video.
    const { container } = render(
      <ToolActionRow sessionId="s1" action={{
        id: 'call_9', tool: 'video', status: 'done', args: '{"prompt":"a fox"}',
        result: { ok: true, path: 'v.mp4', seconds: 5, size: 100, seed: 1, render_s: 60 } }} />)
    open()
    expect(container.querySelector('video')).toBeNull()
  })

  it('shows the error and no player when the render failed', () => {
    const { container } = render(
      <ToolActionRow sessionId="s1" action={{
        id: 'call_9', tool: 'video', status: 'error', args: '{"prompt":"a fox"}',
        result: { ok: false, error: 'the router said no' } }} />)
    open()
    expect(container.querySelector('video')).toBeNull()
    expect(screen.getAllByText(/the router said no/).length).toBeGreaterThan(0)
  })

  it('comes back after a reload: a timeline row with has_video carries the player', () => {
    useSessionState.getState().rehydrate('sv', [
      { kind: 'tool', id: 'call_9', tool: 'video', args_json: '{"prompt":"x"}', ok: 1, summary: 'video', ms: 5,
        has_video: 1, result_json: '{"ok":true}' } as any,
    ])
    const m = useSessionState.getState().get('sv').messages.find((x) => x.role === 'tool')!
    expect(m.hasVideo).toBe(true)
    const { container } = render(
      <ToolActionRow sessionId="sv" action={{ id: m.refId, tool: 'video', status: 'done', args: m.args, result: m.result, hasVideo: m.hasVideo }} />)
    open()
    expect(container.querySelector('video')).not.toBeNull()
  })

  it('a sub-agent thread row with has_video plays that row\'s own clip', () => {
    const action = toolActionFromThread({ kind: 'tool', id: 'sub_7', tool: 'video', args_json: '{}', ok: 1,
      has_video: 1, result_json: '{"ok":true}' } as any)
    expect(action.hasVideo).toBe(true)
    const { container } = render(<ToolActionRow sessionId="s1" action={action} />)
    open()
    expect(container.querySelector('video')!.getAttribute('src')).toMatch(/\/videos\/sub_7\.mp4$/)
  })

  it('the activity rail row keeps hasVideo after a reload', () => {
    useSessionState.getState().rehydrate('sa', [
      { kind: 'tool', id: 'c1', tool: 'video', args_json: '{}', ok: 1, has_video: 1, result_json: '{"ok":true}' } as any,
    ])
    expect(useSessionState.getState().get('sa').activity[0].hasVideo).toBe(true)
  })
})
