import { useEffect, useState } from 'react'
import { Button, Input, Pill } from './ui'
import { api, type DeployCandidate, type DeskDeployRow } from '../lib/api'
import { useParts } from '../store/parts'
import { useToasts } from '../store/toasts'
import { confirmAction } from '../store/confirm'

// The project's beta deploy and Glyph's own beta accounts (docs/superpowers/specs/
// 2026-11-28-issue-desk-fix-deploy-hunt-design.md §5–6). Glyph lists the deploy scripts it can SEE —
// it never runs one to find out — and the person confirms one: a script made to run on the server says
// so. Accounts are shown by name and state only; their values never reach this screen.
export function DeskDeploy({ projectId, onOpenSession }: {
  projectId: string; onOpenSession?: (projectId: string, sessionId: string) => void
}) {
  const parts = useParts((s) => s.parts)
  const [deploys, setDeploys] = useState<DeskDeployRow[]>([])
  const [candidates, setCandidates] = useState<DeployCandidate[] | null>(null)
  const [chosen, setChosen] = useState<DeployCandidate | null>(null)
  const [url, setUrl] = useState('')
  const [covers, setCovers] = useState<string[]>([])
  const [accounts, setAccounts] = useState<{ user?: string; admin?: string }>({})

  async function load() {
    const [d, a] = await Promise.all([api.getDeploys(projectId), api.getBetaAccounts(projectId)])
    setDeploys(d?.deploys ?? [])
    setAccounts(a ?? {})
  }
  useEffect(() => { void load() }, [projectId]) // eslint-disable-line react-hooks/exhaustive-deps

  async function find() {
    const r = await api.getDeployCandidates(projectId)
    setCandidates(r?.candidates ?? [])
  }

  function choose(c: DeployCandidate) {
    setChosen(c); setUrl(c.suggested_url); setCovers(c.covers)
  }

  async function confirm(body: { folder: string; command: string; beta_url: string; parts: string[] }) {
    const res = await api.confirmDeploy(projectId, body)
    if (!res?.ok) { useToasts.getState().push(res?.error || 'Could not confirm the deploy', 'error'); return }
    setCandidates(null); setChosen(null)
    await load()
  }

  async function remove(d: DeskDeployRow) {
    const ok = await confirmAction({ title: 'Stop deploying beta?', confirmLabel: 'Remove', danger: true,
      body: 'Glyph keeps fixing and merging, but stops deploying beta and testing fixes there.' })
    if (!ok) return
    await api.removeDeploy(projectId, d.id)
    await load()
  }

  async function makeAccounts(d: DeskDeployRow) {
    const res = await api.makeBetaAccounts(projectId, d.id)
    if (!res?.ok || !res.session_id) { useToasts.getState().push(res?.error || 'Could not start', 'error'); return }
    onOpenSession?.(projectId, res.session_id)
  }

  const mark = (v?: string) => (v === 'ok' ? '✓' : '—')
  return (
    <div className="flex flex-col gap-1.5 px-4 py-2 text-[11px] text-[var(--muted)] border-b border-[var(--border)]">
      {deploys.length === 0 && !candidates && (
        <div className="flex items-center gap-2">
          <span>Beta deploy: not set</span>
          <Button variant="subtle" onClick={() => void find()}>Find deploy scripts</Button>
        </div>
      )}
      {deploys.map((d) => (
        <div key={d.id} className="flex flex-col gap-1">
          <div className="flex items-center gap-2 flex-wrap">
            <span>Beta deploy: {d.folder.split('/').pop()}/{d.command} → {d.beta_url} · covers {d.parts.join(', ') || '—'}</span>
            {(d.state === 'failed' || d.changed) && (
              <>
                <span className="text-[var(--warn)]">
                  {d.changed ? 'the script changed since you confirmed it — confirm again' : 'failed — confirm again'}
                </span>
                <Button variant="subtle" onClick={() => void confirm({ folder: d.folder, command: d.command,
                  beta_url: d.beta_url, parts: d.parts })}>Confirm again</Button>
              </>
            )}
            <Button variant="ghost" onClick={() => void remove(d)}>Remove</Button>
          </div>
          <div className="flex items-center gap-2">
            <span>Glyph's accounts on beta: user {mark(accounts.user)} admin {mark(accounts.admin)}</span>
            <Button variant="subtle" onClick={() => void makeAccounts(d)}>Make Glyph's beta accounts</Button>
          </div>
        </div>
      ))}
      {candidates && !chosen && (
        <div className="flex flex-col gap-1">
          {candidates.length === 0 && <span>No deploy script found in this project's folders.</span>}
          {candidates.map((c) => (
            <div key={c.folder + c.command} className="flex flex-col gap-0.5">
              <div className="flex items-center gap-2">
                <span className="text-[var(--text)]">{c.label}</span>
                <Button variant="subtle" onClick={() => choose(c)}>Choose</Button>
              </div>
              {c.about && <span className="text-[var(--faint)] whitespace-pre-line">{c.about}</span>}
              {c.warning && <span className="text-[var(--warn)]">{c.warning}</span>}
            </div>
          ))}
          <div><Button variant="ghost" onClick={() => setCandidates(null)}>Cancel</Button></div>
        </div>
      )}
      {chosen && (
        <div className="flex flex-col gap-1">
          <span className="text-[var(--text)]">{chosen.label}</span>
          <label className="flex items-center gap-1.5">
            <span>Beta address</span>
            <Input aria-label="Beta address" className="py-0.5 text-[11px]" value={url}
                   onChange={(e) => setUrl(e.target.value)} placeholder="https://beta.example.com" />
          </label>
          <div className="flex items-center gap-2 flex-wrap">
            <span>Covers</span>
            {parts.map((p) => (
              <label key={p.id} className="flex items-center gap-1">
                <input type="checkbox" aria-label={p.name} checked={covers.includes(p.name)}
                       onChange={() => setCovers((c) => (c.includes(p.name) ? c.filter((x) => x !== p.name) : [...c, p.name]))} />
                {p.name}
              </label>
            ))}
          </div>
          <div className="flex items-center gap-2">
            <Pill active onClick={() => void confirm({ folder: chosen.folder, command: chosen.command, beta_url: url,
              parts: covers })}>Use this</Pill>
            <Button variant="ghost" onClick={() => setChosen(null)}>Back</Button>
          </div>
        </div>
      )}
    </div>
  )
}
