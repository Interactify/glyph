// @vitest-environment jsdom
//
// Redesign A2 Task 5: a row's secondary actions that are not decisions moved off the row into its
// RowMenu (⋯). A control that leaves the screen must stay reachable — so each moved control has a
// test here that opens the row's menu, picks the item, and sees the same effect the old button had.
// The test names are `<panel> › <menu label> › <item key>`; lib/paletteRegistry.test.ts holds the
// written-out list of every control this plan moved and checks each one has its test here.
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, fireEvent, render, screen, within } from '@testing-library/react'
import { api } from '../lib/api'
import { useInbox } from '../store/inbox'
import { useProjects } from '../store/projects'
import { useKnowledge } from '../store/knowledge'
import { useVars } from '../store/vars'
import { useCrons } from '../store/crons'
import { useProcesses } from '../store/processes'
import { InboxPanel } from './InboxPanel'
import { KnowledgePanel } from './KnowledgePanel'
import { VariablesPanel } from './VariablesPanel'
import { CronPanel } from './CronPanel'
import { ProcessPanel } from './ProcessPanel'
vi.mock('../lib/api')

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)) })

/** Open the RowMenu named `label` inside `row` and pick the item named `item`. */
function pick(row: HTMLElement, label: string, item: string | RegExp) {
  fireEvent.click(within(row).getByRole('button', { name: label }))
  // The open panel floats on document.body, not inside the row.
  fireEvent.click(screen.getByRole('menuitem', { name: item }))
}

beforeEach(() => {
  vi.resetAllMocks()
  useProjects.setState({ projects: [{ id: 'p1', name: 'Proj', role: '' }] as never, selectedId: 'p1' })
})

describe('Inbox', () => {
  const note = { id: 'n1', kind: 'info', title: 'Build finished', body: '', read: 0, created_at: '',
                 session_id: 's1', project_id: 'p1', source: '' }
  beforeEach(() => {
    vi.mocked(api.getNotifications).mockResolvedValue({ items: [note], unread: 1 } as never)
  })
  const row = async () => {
    render(<InboxPanel onOpenSession={() => {}} />)
    await settle()
    return document.querySelector('[data-inbox-row="n1"]') as HTMLElement
  }

  it('Inbox › Notification actions › mark-read', async () => {
    const markRead = vi.fn(async () => {})
    const r = await row()
    act(() => useInbox.setState({ markRead }))
    pick(r, 'Notification actions', 'Mark read')
    expect(markRead).toHaveBeenCalledWith('n1')
  })

  it('Inbox › Notification actions › remove', async () => {
    const remove = vi.fn(async () => {})
    const r = await row()
    act(() => useInbox.setState({ remove }))
    pick(r, 'Notification actions', 'Remove')
    expect(remove).toHaveBeenCalledWith('n1')
  })

  it('keeps Open as the row’s own button', async () => {
    const onOpen = vi.fn()
    render(<InboxPanel onOpenSession={onOpen} />)
    await settle()
    fireEvent.click(screen.getByRole('button', { name: 'Open' }))
    expect(onOpen).toHaveBeenCalledWith('p1', 's1')
  })
})

describe('Skills & memory', () => {
  const skill = { name: 'deploy', description: 'ships it', body: 'steps', tier: 'project', source: 'learned', enabled: true }
  const removeMemory = vi.fn(async () => {})
  const editMemory = vi.fn(async () => {})
  const removeSkill = vi.fn(async () => {})
  beforeEach(() => {
    useKnowledge.setState({
      skills: [skill] as never, archived: [], tools: [], memory: { global: [], project: ['uses pnpm'] },
      load: vi.fn(async () => {}), removeMemory, editMemory, removeSkill,
    })
  })

  it('Skills & memory › Fact actions › edit', () => {
    render(<KnowledgePanel projectId="p1" embedded tiers={['project']} />)
    const r = document.querySelector('[data-fact-row]') as HTMLElement
    pick(r, 'Fact actions', 'Edit')
    const box = screen.getByRole('textbox', { name: 'Edit fact' })
    fireEvent.change(box, { target: { value: 'uses npm' } })
    fireEvent.keyDown(box, { key: 'Enter' })
    expect(editMemory).toHaveBeenCalledWith('uses pnpm', 'uses npm', 'project')
  })

  it('Skills & memory › Fact actions › delete', () => {
    render(<KnowledgePanel projectId="p1" embedded tiers={['project']} />)
    pick(document.querySelector('[data-fact-row]') as HTMLElement, 'Fact actions', 'Delete')
    expect(removeMemory).toHaveBeenCalledWith('uses pnpm', 'project')
  })

  it('Skills & memory › Skill actions › edit', () => {
    render(<KnowledgePanel projectId="p1" embedded tiers={['project']} />)
    const r = document.querySelector('[data-skill-row="deploy"]') as HTMLElement
    pick(r, 'Skill actions', 'Edit')
    expect(within(r).getByRole('button', { name: 'Save' })).toBeTruthy()
    expect(within(r).getByDisplayValue('ships it')).toBeTruthy()
  })

  it('Skills & memory › Skill actions › delete', () => {
    render(<KnowledgePanel projectId="p1" embedded tiers={['project']} />)
    pick(document.querySelector('[data-skill-row="deploy"]') as HTMLElement, 'Skill actions', 'Delete')
    expect(removeSkill).toHaveBeenCalledWith('deploy', 'project')
  })
})

describe('Variables', () => {
  it('Variables › Variable actions › delete', () => {
    const remove = vi.fn(async () => {})
    useVars.setState({ vars: [{ key: 'TOKEN', value: '', secret: true }] as never, load: vi.fn(async () => {}), remove })
    render(<VariablesPanel projectId="p1" embedded />)
    pick(document.querySelector('[data-var-row="TOKEN"]') as HTMLElement, 'Variable actions', 'Delete')
    expect(remove).toHaveBeenCalledWith('TOKEN')
  })
})

describe('Cron', () => {
  it('Cron › Schedule actions › delete', () => {
    const remove = vi.fn(async () => {})
    useCrons.setState({ crons: [{ id: 'c1', task_text: 'nightly', interval_seconds: 3600, enabled: 1 }] as never,
                        load: vi.fn(async () => {}), remove })
    render(<CronPanel projectId="p1" />)
    pick(document.querySelector('[data-cron-row="c1"]') as HTMLElement, 'Schedule actions', 'Delete')
    expect(remove).toHaveBeenCalledWith('c1')
  })
})

describe('Processes', () => {
  it('Processes › Process actions › remove', async () => {
    const done = { id: 'h1', project_id: 'p1', session_id: null, command: 'npm test', cwd: '/r', pid: 1,
                   status: 'exited', exit_code: 0, log_path: null, started_at: '', ended_at: '', kind: 'local' }
    vi.mocked(api.getProcesses).mockResolvedValue({ running: [], history: [done] } as never)
    vi.mocked(api.deleteProcess).mockResolvedValue({ ok: true } as never)
    render(<ProcessPanel />)
    await settle()
    pick(document.querySelector('[data-proc-row="h1"]') as HTMLElement, 'Process actions', 'Remove from history')
    await settle()
    expect(api.deleteProcess).toHaveBeenCalledWith('h1')
  })

  it('keeps Stop — a decision — as a button on a running row', async () => {
    const live = { id: 'r1', project_id: 'p1', session_id: null, command: 'vite', cwd: '/r', pid: 2,
                   status: 'running', exit_code: null, log_path: null, started_at: '', ended_at: null, kind: 'local' }
    vi.mocked(api.getProcesses).mockResolvedValue({ running: [live], history: [] } as never)
    render(<ProcessPanel />)
    await settle()
    expect(within(document.querySelector('[data-proc-row="r1"]') as HTMLElement).getByRole('button', { name: 'Stop' })).toBeTruthy()
  })
})
