import { useState } from 'react'
import { useApprovals } from '../store/approvals'
import { usePasswords } from '../store/passwords'
import { useVerify } from '../store/verify'
import { useConflicts, type BranchConflict } from '../store/conflicts'
import { confirmAction } from '../store/confirm'
import { Icon } from './Icon'
import { CopyBtn } from './CopyBtn'
import { Card, Button } from './ui'

// The "Handlinger" section in the right rail: everything that is WAITING for the user's response
// (escalations, risky-command approvals, sudo passwords, branches that did not land). Moved out of the chat
// flow so the conversation stays readable; these stay until answered. Clarify questions are
// answered in the main window (ClarifyPrompt in ConversationPane), not here.
//
// An approval and a password card wait the way a question does (redesign A2): a blinking warn border
// (g-wait) until answered, the decision warn-filled, the refusal a ghost — both with g-press. So does
// a branch that did not land, and a landing that was interrupted part-way (feat/parallel).
export function ActionsSection() {
  const approvals = useApprovals((s) => s.pending)
  const resolveApproval = useApprovals((s) => s.resolve)
  const passwords = usePasswords((s) => s.pending)
  const escalations = useVerify((s) => s.escalations)
  const resolveEscalation = useVerify((s) => s.resolveEscalation)
  const conflicts = useConflicts((s) => s.pending)

  const count =
    approvals.length + passwords.length + escalations.length + conflicts.length
  if (count === 0) return null

  return (
    <div className="space-y-2">
      <div className="flex items-center gap-1.5 text-[10px] uppercase tracking-[0.08em] text-[var(--warn)] font-semibold">
        <span aria-hidden="true" className="g-pulse inline-block h-1.5 w-1.5 bg-[var(--warn)]" style={{ ['--g-pulse-color' as string]: 'var(--warn)' }} /> Actions ({count})
      </div>

      {escalations.map((esc) => (
        <Card key={esc.id} tone={esc.incomplete ? 'warn' : 'danger'} className="p-2 text-xs">
          <div className={`${esc.incomplete ? 'text-[var(--warn)]' : 'text-[var(--danger)]'} mb-1 font-medium flex items-center gap-1`}>
            <Icon name="alert" size={12} /> {esc.incomplete ? 'Verification could not complete' : 'Verification rejected'}
          </div>
          <pre className="whitespace-pre-wrap text-[11px] text-[var(--muted)] max-h-32 overflow-y-auto mb-1.5">{esc.feedback}</pre>
          <div className="flex flex-wrap gap-1.5">
            <Button variant="primary" onClick={() => resolveEscalation(esc.id, 'retry')}><Icon name="refresh" size={12} /> {esc.incomplete ? 'Verify again' : 'Retry'}</Button>
            <button className="inline-flex items-center gap-1 rounded-md bg-[var(--warn-bg)] text-[var(--warn)] px-2 py-1 text-xs hover:brightness-110" onClick={() => resolveEscalation(esc.id, 'override')}><Icon name="check" size={12} /> Approve</button>
            <Button variant="danger" onClick={() => resolveEscalation(esc.id, 'stop')}><Icon name="stop" size={12} /> Stop</Button>
          </div>
        </Card>
      ))}

      {approvals.map((a) => (
        a.app ? (
          // Computer use: the app card. The sentence is the server's, shown verbatim; the answer
          // goes through /api/approvals/{id} like every approval.
          <div key={a.id} className={WAIT_CARD} data-testid="app-access-card">
            <div className="text-[var(--warn)] mb-1.5 flex items-center gap-1.5"><span aria-hidden="true">?</span> <span>{a.question}</span></div>
            <div className="flex gap-1.5">
              <Button variant="warn" className="g-press" onClick={() => resolveApproval(a.id, true)}>Allow</Button>
              <Button variant="ghost" className={GHOST} onClick={() => resolveApproval(a.id, false)}>Don't allow</Button>
            </div>
          </div>
        ) : (
        <div key={a.id} className={WAIT_CARD}>
          <div className="text-[var(--warn)] mb-1 flex items-center gap-1.5"><span aria-hidden="true">?</span> Approve command?</div>
          <pre className="bg-[var(--rail)] rounded px-1.5 py-1 text-[11px] whitespace-pre-wrap break-all max-h-32 overflow-y-auto">{a.command}</pre>
          <div className="flex gap-1.5 mt-1.5">
            <Button variant="warn" className="g-press" onClick={() => resolveApproval(a.id, true)}>Approve</Button>
            <Button variant="ghost" className={GHOST} onClick={() => resolveApproval(a.id, false)}>Reject</Button>
          </div>
        </div>
        )
      ))}

      {passwords.map((p) => <PasswordCard key={p.id} id={p.id} prompt={p.prompt} />)}

      {conflicts.map((c) => <ConflictCard key={c.id} card={c} />)}
    </div>
  )
}

// A card that waits for your answer: its dim warn border is overdrawn by g-wait's blinking --warn one.
const WAIT_CARD = 'g-wait border border-[var(--warn-border)] bg-[var(--panel)] p-2 text-xs'
const GHOST = 'g-press border border-[var(--border-soft)]'

// The exact commands that settle a landing cut short, by hand — Glyph never runs them. Shown whole,
// selectable, with a copy button. "#" lines say what the next ones do.
function Commands({ lines }: { lines: string[] }) {
  return (
    <div className="relative mt-1 mb-1.5">
      <div className="absolute right-1.5 top-1.5"><CopyBtn text={lines.join('\n')} title="Copy the commands" /></div>
      <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-[var(--rail)] border border-[var(--border-soft)] px-1.5 py-1 pr-6 font-mono text-[10px] text-[var(--text)] select-text" aria-label="Commands to run by hand">
        {lines.map((l, i) => <div key={i} className={l.startsWith('#') ? 'text-[var(--faint)]' : ''}>{l}</div>)}
      </pre>
    </div>
  )
}

// A writing sub-agent's branch that did not land — a conflict with earlier work, something else that
// stopped it, or a landing interrupted part-way. It waits like an approval (WAIT_CARD) until answered;
// while an answer is on its way the border stops blinking. Keep is the warn-filled decision and is
// marked: it is what Glyph would pick — nothing is lost and nothing changes, and the branch can be
// dealt with in git at any time. Retry is a ghost; Discard is the danger outline, and asks first.
function ConflictCard({ card }: { card: BranchConflict }) {
  const resolve = useConflicts((s) => s.resolve)
  const busy = useConflicts((s) => s.busy[card.id])
  const discard = async () => {
    const ok = await confirmAction({
      title: 'Discard this branch?',
      body: `The branch ${card.branch} and the sub-agent's work on it are deleted. This cannot be undone.`,
      confirmLabel: 'Discard it',
      danger: true,
    })
    if (ok) await resolve(card.id, 'discard')
  }
  const reason = card.reason || `it conflicts with earlier work in ${card.files.join(', ') || 'the same files'}`
  const title = card.kind === 'interrupted' ? 'Landing interrupted'
    : card.kind && card.kind !== 'conflict' ? 'Did not land' : 'Landing conflict'
  return (
    <div className={busy ? WAIT_CARD.replace('g-wait ', '') : WAIT_CARD} data-conflict={card.kind || 'conflict'}>
      <div className="text-[var(--warn)] mb-1 flex items-center gap-1.5">
        <Icon name="branch" size={12} /> {title}
      </div>
      {card.task && <div className="text-[11px] text-[var(--muted)] mb-1 truncate" title={card.task}>{card.task}</div>}
      <div className="text-[11px] text-[var(--muted)] mb-1.5">
        Sub-agent's work did not land — {reason}.
        {' '}It is on branch <span className="font-mono text-[var(--text)]">{card.branch}</span>.
        {card.onto && <>{' '}Trying again lands it on <span className="font-mono text-[var(--text)]">{card.onto}</span>.</>}
      </div>
      {(card.commands?.length ?? 0) > 0 && <Commands lines={card.commands ?? []} />}
      <div className="flex flex-wrap gap-1.5" aria-busy={busy ? true : undefined}>
        <Button variant="warn" className="g-press" disabled={!!busy} onClick={() => resolve(card.id, 'keep')}>
          <Icon name="check" size={12} /> Keep the branch <span className="ml-1 text-[10px] opacity-70">(recommended)</span>
        </Button>
        <Button variant="ghost" className={GHOST} disabled={!!busy} onClick={() => resolve(card.id, 'retry')}>
          <Icon name="refresh" size={12} /> {busy === 'retry' ? 'Landing\u2026' : 'Try landing it again'}
        </Button>
        <Button variant="danger" className="g-press" disabled={!!busy} onClick={discard}>
          <Icon name="delete" size={12} /> {busy === 'discard' ? 'Discarding\u2026' : 'Discard it'}
        </Button>
      </div>
    </div>
  )
}

function PasswordCard({ id, prompt }: { id: string; prompt: string }) {
  const [pw, setPw] = useState('')
  const submit = () => {
    if (!pw) return
    usePasswords.getState().submit(id, pw)  // goes straight to sudo; never stored
    setPw('')
  }
  return (
    <div className={WAIT_CARD}>
      <div className="text-[var(--warn)] mb-1 flex items-center gap-1"><Icon name="shield" size={12} /> {prompt}</div>
      <div className="text-[10px] text-[var(--faint)] mb-1.5">
        Passed only to sudo — never stored in logs or the model. Kept in memory for this session,
        so this machine won't ask again.
      </div>
      <input
        type="password"
        autoFocus
        autoComplete="off"
        className="w-full rounded-md bg-[var(--panel)] px-2 py-1 text-xs outline-none border border-[var(--border-soft)] focus:border-[var(--accent)] placeholder:text-[var(--faint)]"
        placeholder="sudo password…"
        value={pw}
        onChange={(e) => setPw(e.target.value)}
        onKeyDown={(e) => { if (e.key === 'Enter') { e.preventDefault(); submit() } }}
      />
      <Button variant="warn" className="g-press mt-1.5 w-full" onClick={submit}><Icon name="send" size={12} /> Send</Button>
    </div>
  )
}
