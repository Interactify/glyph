import { useEffect, useState } from 'react'
import { useInbox } from '../store/inbox'
import { useApprovals } from '../store/approvals'
import { useClarify } from '../store/clarify'
import { useProjects } from '../store/projects'
import { EmptyState } from './EmptyState'
import { Icon } from './Icon'
import { RowMenu, type RowAction } from './RowMenu'
import { Button, INPUT, PanelHeader, rowClass } from './ui'
import { relTime } from '../lib/relTime'

export function InboxPanel({ onOpenSession }: { onOpenSession: (pid: string, sid: string) => void }) {
  const { items, markRead, markAllRead, remove } = useInbox()
  useEffect(() => { useInbox.getState().load() }, [])

  const projects = useProjects((s) => s.projects)
  useEffect(() => { if (useProjects.getState().projects.length === 0) useProjects.getState().load() }, [])

  // live interactive items (not persisted) — surfaced here so everything's in one place
  const approvals = useApprovals((s) => s.pending)
  const resolveApproval = useApprovals((s) => s.resolve)

  const clarifications = useClarify((s) => s.pending)
  const answerClarify = useClarify((s) => s.answer)

  // track answer text per clarify id
  const [clarifyAnswers, setClarifyAnswers] = useState<Record<string, string>>({})

  const sendClarify = (id: string) => {
    const text = (clarifyAnswers[id] ?? '').trim()
    if (!text) return
    answerClarify(id, text)
    setClarifyAnswers((prev) => { const next = { ...prev }; delete next[id]; return next })
  }

  return (
    <main className="flex-1 overflow-y-auto">
      <PanelHeader title="Inbox">
        <Button variant="ghost" onClick={() => markAllRead()}>Mark all as read</Button>
      </PanelHeader>
      <div className="p-4">

      {/* live approvals first (need an answer now) — a waiting card, as in the conversation */}
      {approvals.map((a) => (
        a.app ? (
          // Computer use: the app card, the server's sentence verbatim (Actions.tsx has the same).
          <div key={a.id} className="g-wait mb-2 border border-[var(--warn-border)] bg-[var(--panel)] p-2 text-[13px] max-w-2xl">
            <div className="text-[var(--warn)] text-xs mb-2"><span aria-hidden="true">? </span>{a.question}</div>
            <div className="flex gap-2">
              <Button variant="warn" onClick={() => resolveApproval(a.id, true)}>Allow</Button>
              <Button variant="secondary" onClick={() => resolveApproval(a.id, false)}>Don't allow</Button>
            </div>
          </div>
        ) : (
        <div key={a.id} className="g-wait mb-2 border border-[var(--warn-border)] bg-[var(--panel)] p-2 text-[13px] max-w-2xl">
          <div className="text-[var(--warn)] text-xs mb-1"><span aria-hidden="true">? </span>Approve risky command?</div>
          <pre className="bg-[var(--rail)] border border-[var(--border)] px-2 py-1 text-xs overflow-x-auto">{a.command}</pre>
          <div className="flex gap-2 mt-2">
            <Button variant="warn" onClick={() => resolveApproval(a.id, true)}>Approve</Button>
            <Button variant="secondary" onClick={() => resolveApproval(a.id, false)}>Reject</Button>
          </div>
        </div>
        )
      ))}

      {/* live clarifications */}
      {clarifications.map((c) => (
        <div key={c.id} className="g-wait mb-2 border border-[var(--warn-border)] bg-[var(--panel)] p-2 text-[13px] max-w-2xl">
          <div className="text-[var(--warn)] text-xs mb-1"><span aria-hidden="true">? </span>Awaiting your reply</div>
          <div className="mb-2">{c.question}</div>
          <div className="flex gap-2 items-center">
            <input
              className={`${INPUT} flex-1 px-2 py-1 text-xs`}
              placeholder="Your answer…"
              value={clarifyAnswers[c.id] ?? ''}
              onChange={(e) => setClarifyAnswers((prev) => ({ ...prev, [c.id]: e.target.value }))}
              onKeyDown={(e) => { if (e.key === 'Enter') sendClarify(c.id) }}
            />
            <Button variant="warn" onClick={() => sendClarify(c.id)}>Send</Button>
          </div>
        </div>
      ))}

      {items.length === 0 && approvals.length === 0 && clarifications.length === 0 && (
        <EmptyState title="Inbox is empty"
          hint="Approvals, questions, and notifications from your sessions appear here." />
      )}

      <div className="space-y-1.5 max-w-2xl">
        {items.map((n) => {
          const projName = projects.find((p) => p.id === n.project_id)?.name
          const parts: string[] = []
          if (n.source) parts.push(`from ${n.source}`)
          if (projName) parts.push(projName)
          const rt = relTime(n.created_at)
          if (rt) parts.push(rt)
          const subline = parts.join(' · ')
          // Open is the row's one action and keeps its button; marking it read and removing it
          // are housekeeping, so they sit in the row's menu (redesign A2 Task 5).
          const menu: RowAction[] = [
            ...(!n.read ? [{ key: 'mark-read', label: 'Mark read', icon: 'check' as const, onSelect: () => markRead(n.id) }] : []),
            { key: 'remove', label: 'Remove', icon: 'x', danger: true, onSelect: () => remove(n.id) },
          ]
          return (
            // Severity speaks through the icon + a left accent border, not emoji: errors and
            // escalations ("needs you") must be tellable apart from ambient notifications at a
            // glance in a stack of similar cards.
            <div
              key={n.id}
              data-inbox-row={n.id}
              className={`${rowClass({ tone: n.read ? 'default' : 'unread', nudge: false })} flex items-start gap-2.5 text-[13px] px-3 py-2 border-l-2`}
              style={{ borderLeftColor: n.kind === 'error' ? 'var(--danger)'
                       : n.kind === 'escalation' ? 'var(--warn)' : 'var(--border-soft)' }}
            >
              <span className="shrink-0 mt-0.5" style={{
                color: n.kind === 'error' ? 'var(--danger)'
                     : n.kind === 'escalation' ? 'var(--warn)' : 'var(--faint)' }}>
                <Icon name={n.kind === 'error' ? 'alert' : n.kind === 'escalation' ? 'question' : 'session'} size={14} />
              </span>
              <div className="flex-1 min-w-0">
                <div className="font-medium">{n.title}</div>
                {n.body && <div className="text-xs text-[var(--muted)] whitespace-pre-wrap mt-0.5">{n.body}</div>}
                {subline && (
                  <div className={`sys text-[10px] mt-1 ${n.read ? 'text-[var(--faint)]' : 'text-[var(--muted)]'}`} title={(n.created_at || '').replace('T', ' ').slice(0, 19)}>
                    {subline}
                  </div>
                )}
              </div>
              <div className="flex items-center gap-1 shrink-0">
                {n.session_id && (
                  <Button variant="secondary" onClick={() => onOpenSession(n.project_id ?? '', n.session_id!)}>
                    Open
                  </Button>
                )}
                <RowMenu label="Notification actions" actions={menu} />
              </div>
            </div>
          )
        })}
      </div>
      </div>
    </main>
  )
}
