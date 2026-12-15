import { useEffect, useState } from 'react'
import { useRepos } from '../store/repos'
import { useProjects } from '../store/projects'
import { Button, Card, Field, Input, PanelHeader, Pill, SectionHeader } from './ui'
import { RowMenu } from './RowMenu'
import { EmptyState } from './EmptyState'
import { Icon } from './Icon'
import { confirmChoice } from '../store/confirm'
import { useToasts } from '../store/toasts'
import type { GithubConnection, GithubRepo } from '../lib/api'

const LEVELS: GithubRepo['autonomy_level'][] = ['manual', 'propose', 'auto']
const LEVEL_LABEL: Record<GithubRepo['autonomy_level'], string> = {
  manual: 'Manual', propose: 'Propose', auto: 'Auto',
}

// What a connection's line says — only `ok` reads as connected (a dead token once showed as a
// connected pill for weeks).
export function connectionLine(c: GithubConnection): string {
  if (c.kind === 'token') {
    if (c.state === 'ok') return `Personal access token — @${c.bot_login ?? '?'}`
    if (c.state === 'rejected') return 'Personal access token — GitHub refused it (401). Paste a new one.'
    return 'Personal access token — GitHub could not be reached'
  }
  if (c.state === 'ok') return `${c.owner} — Connected as ${c.bot_login ?? '?'} · ${c.repos ?? 0} repositories`
  if (c.state === 'rejected') return `${c.owner} — GitHub refused the app's key. Reconnect.`
  if (c.state === 'not_installed') return `${c.owner} — Not installed.`
  return `${c.owner} — GitHub could not be reached`
}

// Hand the manifest to GitHub: a real form post in this tab, as GitHub's manifest flow requires.
function postToGithub(action: string, manifest: Record<string, unknown>) {
  const form = document.createElement('form')
  form.method = 'post'
  form.action = action
  const input = document.createElement('input')
  input.type = 'hidden'
  input.name = 'manifest'
  input.value = JSON.stringify(manifest)
  form.appendChild(input)
  document.body.appendChild(form)
  form.submit()
}

function ConnectionRow({ c }: { c: GithubConnection }) {
  const disconnectApp = useRepos((s) => s.disconnectApp)
  const push = useToasts((s) => s.push)
  const bad = c.state !== 'ok'
  const disconnect = async () => {
    const { ok } = await confirmChoice({
      title: `Disconnect ${c.owner}?`,
      body: 'Glyph forgets this app. It stays on GitHub — delete or uninstall it there.',
      confirmLabel: 'Disconnect', danger: true,
    })
    if (!ok) return
    const r = await disconnectApp(c.owner)
    push(r.ok ? `Disconnected ${c.owner}` : (r.error || 'Could not disconnect'), r.ok ? 'success' : 'error')
  }
  return (
    <div className="flex items-center gap-2 flex-wrap text-xs">
      <Icon name={bad ? 'alert' : 'check'} size={12} />
      <span className={bad ? 'text-[var(--warn)]' : 'text-[var(--text)]'}>{connectionLine(c)}</span>
      {c.kind === 'app' && c.state === 'not_installed' && c.install_url
        && <a className="underline" href={c.install_url} target="_blank" rel="noreferrer">Install</a>}
      {c.kind === 'app' && (
        <span className="ml-auto flex items-center gap-2">
          {c.manage_url && <a className="underline text-[var(--faint)]" href={c.manage_url} target="_blank" rel="noreferrer">Manage on GitHub</a>}
          <Button variant="subtle" onClick={disconnect}>Disconnect</Button>
        </span>
      )}
    </div>
  )
}

function GithubCard() {
  const { status, loadStatus, setToken, repos, connectApp } = useRepos()
  const push = useToasts((s) => s.push)
  const [token, setTokenVal] = useState('')
  const [connecting, setConnecting] = useState(false)
  // The owners of the repositories Glyph already knows — the likely one to connect.
  const owners = [...new Set(repos.map((r) => r.slug.split('__')[0]).filter(Boolean))]
  const [owner, setOwner] = useState('')
  useEffect(() => { loadStatus() }, [loadStatus])
  const connections = status?.connections ?? []
  const saveToken = async () => {
    if (!token.trim()) { push('Paste the token first', 'error'); return }
    const r = await setToken(token.trim())
    setTokenVal('')
    push(r.bot_login ? `✓ Token works as ${r.bot_login}` : 'Token saved — GitHub did not confirm it', r.bot_login ? 'success' : 'error')
  }
  const startConnect = () => { setOwner(owners[0] ?? ''); setConnecting(true) }
  const go = async () => {
    if (!owner.trim()) { push('Type the organisation or account', 'error'); return }
    const r = await connectApp(owner.trim(), window.location.origin)
    if (!r.ok || !r.action || !r.manifest) { push(r.error || 'Could not start connecting', 'error'); return }
    postToGithub(r.action, r.manifest)
  }
  return (
    <Card className="p-3 space-y-3">
      <SectionHeader>GitHub</SectionHeader>
      {connections.length === 0 && <p className="text-xs text-[var(--faint)]">Not connected. Connect GitHub to let Glyph read issues and open pull requests.</p>}
      {connections.map((c) => <ConnectionRow key={`${c.kind}:${c.owner}`} c={c} />)}
      {connecting ? (
        <div className="flex items-end gap-2 flex-wrap">
          <Field label="Organisation or account">
            <Input value={owner} placeholder="your-org" onChange={(e) => setOwner(e.target.value)} />
          </Field>
          <Button onClick={go}>Continue on GitHub</Button>
          <Button variant="subtle" onClick={() => setConnecting(false)}>Cancel</Button>
          <p className="w-full text-[11px] text-[var(--faint)]">
            GitHub opens with Glyph&apos;s app filled in: press Create, then Install and pick the repositories. You come back here.
          </p>
        </div>
      ) : (
        <Button onClick={startConnect}><Icon name="shield" size={13} /> Connect GitHub…</Button>
      )}
      {status && !status.gh_available && <span className="text-xs text-[var(--warn)]">gh CLI not found — PRs unavailable</span>}
      <details className="text-xs">
        <summary className="cursor-pointer text-[var(--faint)]">Use a personal access token instead</summary>
        <div className="mt-2 space-y-2">
          <Field label="Bot personal access token">
            <Input type="password" value={token} placeholder="ghp_…" onChange={(e) => setTokenVal(e.target.value)} />
          </Field>
          <Button variant="subtle" onClick={saveToken}>Save token</Button>
        </div>
      </details>
    </Card>
  )
}

type OpenSession = (projectId: string, sessionId: string) => void

// Open the dispatched session, first refreshing the project list — a github action may have just
// created a new per-repo project that isn't in the sidebar yet, so select it after it's loaded.
async function openDispatched(
  res: { session_id?: string; project_id?: string },
  onOpenSession: OpenSession | undefined,
  fallback: () => void,
) {
  if (onOpenSession && res?.session_id && res?.project_id) {
    await useProjects.getState().load()
    onOpenSession(res.project_id, res.session_id)
  } else {
    fallback()
  }
}

type IssueState = 'todo' | 'progress' | 'done' | 'done_nopr' | 'failed'

// Derive the board state of an issue from its latest Glyph run (issue.glyph).
export function issueState(g?: import('../lib/api').GithubRun | null): IssueState {
  if (!g) return 'todo'
  if (g.status === 'queued' || g.status === 'running') return 'progress'
  if (g.pr) return 'done'
  if (g.status === 'error') return 'failed'
  return 'done_nopr'  // the run finished but opened no PR (e.g. gated open_pr, or triage/comment)
}

// Coarse elapsed since a run was dispatched. created_at is UTC "YYYY-MM-DD HH:MM:SS".
function fmtElapsed(createdAt?: string): string {
  if (!createdAt) return ''
  const started = Date.parse(createdAt.replace(' ', 'T') + 'Z')
  if (Number.isNaN(started)) return ''
  const s = Math.max(0, Math.floor((Date.now() - started) / 1000))
  if (s < 60) return `${s}s`
  const m = Math.floor(s / 60)
  if (m < 60) return `${m}m`
  return `${Math.floor(m / 60)}h ${m % 60}m`
}

function IssueRow({ slug, issue, onOpenSession }: { slug: string; issue: import('../lib/api').GithubIssue; onOpenSession?: OpenSession }) {
  const { issueAction } = useRepos()
  const push = useToasts((s) => s.push)
  const g = issue.glyph
  const state = issueState(g)
  const act = async (action: string) => {
    const res = await issueAction(slug, issue.number, action)
    await openDispatched(res, onOpenSession, () => push(`Dispatched ${action} for #${issue.number}`, 'success'))
  }
  const open = () => { if (g && onOpenSession) { void useProjects.getState().load().then(() => onOpenSession(g.project_id, g.session_id)) } }
  return (
    <div className="g-row flex items-center gap-2 py-1 text-xs border-t border-[var(--border)]">
      <span className="sys text-[var(--faint)] shrink-0">#{issue.number}</span>
      <span className="truncate flex-1 text-[var(--muted)]">{issue.title}</span>
      <div className="flex items-center gap-1.5 shrink-0">
        {state === 'progress' && (
          <>
            <span className="flex items-center gap-1 text-[var(--accent-2)]" title={`${g!.action ?? 'run'} in progress`}>
              <Icon name="hourglass" size={12} /> {g!.status === 'queued' ? 'Queued' : 'Running'} · {fmtElapsed(g!.created_at)}
            </span>
            <Pill onClick={open} title="Open the session">Open</Pill>
          </>
        )}
        {state === 'done' && (
          <>
            <a href={g!.pr!.url} target="_blank" rel="noreferrer"
               className="flex items-center gap-1 text-[var(--success)] hover:underline"
               title="Open the pull request on GitHub">
              <Icon name="check" size={12} /> PR{g!.pr!.number != null ? ` #${g!.pr!.number}` : ''} ↗
            </a>
            <Pill onClick={open} title="Open the session">Open</Pill>
          </>
        )}
        {state === 'done_nopr' && (
          <>
            <span className="flex items-center gap-1 text-[var(--faint)]" title="The run finished without opening a PR">
              <Icon name="check" size={12} /> Done
            </span>
            <Pill onClick={open} title="Open the session">Open</Pill>
          </>
        )}
        {(state === 'todo' || state === 'failed') && (
          <>
            {state === 'failed' && (
              <button onClick={open} className="flex items-center gap-1 text-[var(--danger)] hover:underline" title="Last run failed — open the session">
                <Icon name="alert" size={12} /> Failed
              </button>
            )}
            <Pill onClick={() => act('triage')} title={`Triage #${issue.number}`}>Triage</Pill>
            <Pill onClick={() => act('comment')} title={`Comment #${issue.number}`}>Comment</Pill>
            <Pill onClick={() => act('fix')} title={state === 'failed' ? `Retry fix #${issue.number}` : `Fix #${issue.number}`}>{state === 'failed' ? 'Retry' : 'Fix'}</Pill>
          </>
        )}
      </div>
    </div>
  )
}

const ISSUE_SECTIONS: { key: 'progress' | 'todo' | 'done'; label: string; states: IssueState[] }[] = [
  { key: 'progress', label: 'In progress', states: ['progress'] },
  { key: 'todo', label: 'To do', states: ['todo', 'failed'] },
  { key: 'done', label: 'Done', states: ['done', 'done_nopr'] },
]

function PrRow({ slug, pull, onOpenSession }: { slug: string; pull: import('../lib/api').GithubPull; onOpenSession?: OpenSession }) {
  const { prAction } = useRepos()
  const push = useToasts((s) => s.push)
  const act = async (action: string) => {
    const res = await prAction(slug, pull.number, action)
    await openDispatched(res, onOpenSession, () => push(`Dispatched ${action} for PR #${pull.number}`, 'success'))
  }
  return (
    <div className="g-row flex items-center gap-2 py-1 text-xs border-t border-[var(--border)]">
      <span className="sys text-[var(--faint)] shrink-0">#{pull.number}</span>
      <span className="truncate flex-1 text-[var(--muted)]">{pull.title}</span>
      <div className="flex items-center gap-1 shrink-0">
        <Pill onClick={() => act('review')} title={`Review PR #${pull.number}`}>Review</Pill>
        <Pill onClick={() => act('comment')} title={`Comment PR #${pull.number}`}>Comment</Pill>
      </div>
    </div>
  )
}

// The issue desk's setting is changed on the project's Parts tab (one place); here it is shown, with
// the way there.
function DeskStatus({ r, onOpenProject }: { r: GithubRepo; onOpenProject?: (projectId: string) => void }) {
  if (r.desk_mode !== 'investigate' && r.desk_mode !== 'fix') {
    return <span className="text-[11px] text-[var(--faint)]">Issue desk: Off</span>
  }
  const pid = r.desk_project_id || ''
  const name = useProjects.getState().projects.find((p) => p.id === pid)?.name ?? pid
  const what = r.desk_mode === 'investigate' ? 'Investigate'
    : (r.desk_hunt ? 'Autopilot' : 'Fix issues') + (r.desk_branch === r.default_branch ? ' (PRs only)' : '')
  return (
    <span className="flex items-center gap-1.5 text-[11px] text-[var(--muted)]">
      Issue desk: {what} on {r.desk_branch || '?'} · {name}
      {pid && onOpenProject && (
        <Button variant="ghost" onClick={() => onOpenProject(pid)}>Open Parts</Button>
      )}
    </span>
  )
}

// How Glyph reaches this repository — the app, the token, or not at all.
function RepoReach({ slug }: { slug: string }) {
  const via = useRepos((s) => s.status?.repos?.[slug])
  const connections = useRepos((s) => s.status?.connections)
  if (!via) return null
  const label = via === 'app' ? 'via app' : via === 'token' ? 'via token' : 'no access'
  // Outside an app its owner has: installing the app on this repository is the way in.
  const owner = slug.split('__')[0].toLowerCase()
  const app = via === 'none'
    ? (connections ?? []).find((c) => c.kind === 'app' && c.owner.toLowerCase() === owner && c.install_url) : undefined
  return (
    <span className={`text-[11px] ${via === 'none' ? 'text-[var(--warn)]' : 'text-[var(--faint)]'}`}>
      {label}
      {app && <> · <a className="underline" href={app.install_url} target="_blank" rel="noreferrer">Install the app on {app.owner}</a></>}
    </span>
  )
}

function RepoRow({ r, onOpenSession, onOpenProject }: { r: GithubRepo; onOpenSession?: OpenSession; onOpenProject?: (projectId: string) => void }) {
  const { remove, setAutonomy, sync, issues, loadIssues, pulls, loadPulls, review } = useRepos()
  const push = useToasts((s) => s.push)
  const [tab, setTab] = useState<'none' | 'issues' | 'pulls'>('none')
  const repoIssues = issues[r.slug]
  const repoPulls = pulls[r.slug]
  const onDelete = async () => {
    // Removing only UNLINKS by default — a repo's project id is derived from its slug, so re-adding it
    // otherwise brings the old board straight back. The checkbox is how you actually start over.
    const { ok, checked } = await confirmChoice({
      title: `Remove "${r.slug}"?`,
      body: 'Removes it from Glyph. The local clone stays on disk.',
      confirmLabel: 'Remove',
      danger: true,
      checkbox: { label: 'Also erase what Glyph learned about it — the proposal board, outcome memory, and this repo’s project and its sessions — so re-adding it starts from scratch.' },
    })
    if (ok) await remove(r.slug, checked)
  }
  const openIssues = async () => {
    if (repoIssues === undefined) await loadIssues(r.slug)
    setTab((t) => (t === 'issues' ? 'none' : 'issues'))
  }
  // While the issues tab is open and any issue has a run in progress, poll so the board reflects
  // running → done (PR appears) without a manual refresh. Stops when nothing is in progress.
  const anyInProgress = tab === 'issues' && (repoIssues ?? []).some((i) => issueState(i.glyph) === 'progress')
  useEffect(() => {
    if (!anyInProgress) return
    const id = setInterval(() => { void loadIssues(r.slug) }, 4000)
    return () => clearInterval(id)
  }, [anyInProgress, loadIssues, r.slug])
  const openPulls = async () => {
    if (repoPulls === undefined) await loadPulls(r.slug)
    setTab((t) => (t === 'pulls' ? 'none' : 'pulls'))
  }
  return (
    <Card className="p-3">
      <div className="flex items-center gap-3 flex-wrap">
        <Icon name="branch" size={14} />
        <span className="font-medium text-sm text-[var(--text)]">{r.slug}</span>
        <span className="text-xs text-[var(--faint)]">{r.default_branch}</span>
        <DeskStatus r={r} onOpenProject={onOpenProject} />
        <RepoReach slug={r.slug} />
        <div className="ml-auto flex items-center gap-1.5">
          {LEVELS.map((p) => (
            <Pill key={p} active={r.autonomy_level === p} onClick={() => setAutonomy(r.slug, p)} title={LEVEL_LABEL[p]}>
              {LEVEL_LABEL[p]}
            </Pill>
          ))}
          <Button variant="subtle" onClick={openIssues} title="Issues"><Icon name="session" size={13} /> Issues</Button>
          <Button variant="subtle" onClick={openPulls} title="Pull requests"><Icon name="branch" size={13} /> PRs</Button>
          {/* Issues and PRs open the row's own lists and stay; a review, a sync and removing the repo
              are actions on it, not views of it — the row's menu (redesign A2 Task 5). */}
          <RowMenu label="Repo actions" actions={[
            { key: 'review', label: 'Review the codebase', icon: 'search', title: 'Proactive codebase review',
              onSelect: () => { void (async () => {
                const res = await review(r.slug)
                await openDispatched(res, onOpenSession, () => push('Codebase review dispatched', 'success'))
              })() } },
            { key: 'sync', label: 'Sync', icon: 'refresh', title: 'Pull latest + push your commits',
              onSelect: () => { void (async () => {
                const res = await sync(r.slug)
                if (!res.ok) push(res.error || 'Sync failed', 'error')
                else if (res.pushed) push(`Synced ${res.branch} — pulled + pushed`, 'success')
                else push(`Pulled ${res.branch}, but push failed: ${res.push_error}`, 'error')
              })() } },
            { key: 'remove', label: 'Remove repo', icon: 'delete', danger: true, onSelect: () => { void onDelete() } },
          ]} />
        </div>
      </div>
      {tab !== 'pulls' && repoIssues !== undefined && (
        <div className="mt-2 space-y-2">
          {repoIssues.length === 0
            ? <span className="text-xs text-[var(--faint)]">No open issues.</span>
            : ISSUE_SECTIONS.map((sec) => {
                const rows = repoIssues.filter((i) => sec.states.includes(issueState(i.glyph)))
                if (rows.length === 0) return null
                return (
                  <div key={sec.key}>
                    <SectionHeader>{sec.label} · {rows.length}</SectionHeader>
                    {rows.map((i) => <IssueRow key={i.number} slug={r.slug} issue={i} onOpenSession={onOpenSession} />)}
                  </div>
                )
              })}
        </div>
      )}
      {tab === 'issues' && repoIssues === undefined && <span className="text-xs text-[var(--faint)]">Loading issues…</span>}
      {tab !== 'issues' && repoPulls !== undefined && (
        <div className="mt-2">
          {repoPulls.length === 0
            ? <span className="text-xs text-[var(--faint)]">No open pull requests.</span>
            : repoPulls.map((p) => <PrRow key={p.number} slug={r.slug} pull={p} onOpenSession={onOpenSession} />)}
        </div>
      )}
      {tab === 'pulls' && repoPulls === undefined && <span className="text-xs text-[var(--faint)]">Loading pull requests…</span>}
    </Card>
  )
}

function AddRepoForm() {
  const add = useRepos((s) => s.add)
  const push = useToasts((s) => s.push)
  const [url, setUrl] = useState('')
  const [level, setLevel] = useState<GithubRepo['autonomy_level']>('propose')
  const submit = async () => {
    if (!/^https:\/\/github\.com\/[^/]+\/[^/]+/.test(url.trim())) { push('Enter a GitHub HTTPS URL', 'error'); return }
    try { await add(url.trim(), null, level); push('Repo cloned', 'success'); setUrl('') }
    catch { push('Could not clone — is the bot a collaborator?', 'error') }
  }
  return (
    <Card className="p-3 space-y-3">
      <SectionHeader>Add repo</SectionHeader>
      <Field label="GitHub URL"><Input value={url} placeholder="https://github.com/owner/name" onChange={(e) => setUrl(e.target.value)} /></Field>
      <div className="flex items-center justify-between">
        <div className="flex gap-1.5">
          {LEVELS.map((p) => <Pill key={p} active={level === p} onClick={() => setLevel(p)}>{LEVEL_LABEL[p]}</Pill>)}
        </div>
        <Button onClick={submit}><Icon name="plus" size={13} /> Clone</Button>
      </div>
    </Card>
  )
}

export function ReposPanel({ onOpenSession, onOpenProject }: { onOpenSession?: OpenSession; onOpenProject?: (projectId: string) => void }) {
  const { repos, load } = useRepos()
  useEffect(() => { load() }, [load])
  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Repos — GitHub repositories Glyph can work in" />
      <p className="px-4 pt-3 text-[11px] text-[var(--faint)]">
        Autonomy: Manual (you drive), Propose (asks before posting), Auto (acts on its own).
      </p>
      <div className="p-4 space-y-4 max-w-3xl w-full">
        <GithubCard />
        <AddRepoForm />
        <div className="space-y-2">
          <SectionHeader>Repositories</SectionHeader>
          {repos.length === 0
            ? <EmptyState title="No repos" hint="Add a GitHub URL above. Glyph clones it and works on a branch; outward actions follow the per-repo autonomy level." />
            : repos.map((r) => <RepoRow key={r.slug} r={r} onOpenSession={onOpenSession} onOpenProject={onOpenProject} />)}
        </div>
      </div>
    </main>
  )
}
