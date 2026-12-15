import { useEffect, useState } from 'react'
import { api } from '../lib/api'
import type { Orientation, OrientationResponse } from '../lib/api'
import { Button, Card, INPUT, SectionHeader } from './ui'
import { RowMenu } from './RowMenu'
import { EmptyState } from './EmptyState'
import { useToasts } from '../store/toasts'
import { confirmAction } from '../store/confirm'

export function OrientationCard({ projectId, partId }: { projectId: string; partId: string }) {
  const [data, setData] = useState<OrientationResponse | null>(null)
  const [loading, setLoading] = useState(true)
  const [editing, setEditing] = useState(false)
  const [editText, setEditText] = useState('')
  const [parseError, setParseError] = useState('')
  const { push: showToast } = useToasts()

  useEffect(() => {
    async function load() {
      try {
        const res = await api.getOrientation(projectId, partId)
        setData(res)
        if (res.orientation) {
          setEditText(JSON.stringify(res.orientation, null, 2))
        }
      } catch (err) {
        console.error('Failed to load orientation:', err)
        showToast('Failed to load orientation', 'error')
      } finally {
        setLoading(false)
      }
    }
    load()
  }, [projectId, partId, showToast])

  async function handleSave() {
    setParseError('')
    let parsed: Orientation
    try {
      parsed = JSON.parse(editText)
    } catch {
      setParseError('That could not be read as JSON')
      return
    }

    try {
      const res = await api.putOrientation(projectId, partId, parsed)
      if (!res.ok) {
        showToast(res.error || 'Failed to save orientation', 'error')
        return
      }
      setData(res)
      setEditing(false)
      showToast('Orientation saved', 'success')
    } catch (err) {
      console.error('Failed to save orientation:', err)
      showToast('Failed to save orientation', 'error')
    }
  }

  async function handleForget() {
    const ok = await confirmAction({
      title: 'Forget this orientation?',
      // Every field `OrientationStore.delete` takes, including the note rendered just above this
      // button — the endpoint removes the whole record, so a list of four out of five would be a
      // confirmation that under-states what it destroys.
      body: 'Removes what Glyph recorded about this repository — the path prefixes, the build directories, the own hosts, the note, and the evidence they rest on. The part and its folder are untouched; the next scan simply runs without these claims.',
      confirmLabel: 'Forget',
      danger: true,
    })
    if (!ok) return
    try {
      const res = await api.deleteOrientation(projectId, partId)
      if (!res.ok) {
        showToast(res.error || 'Failed to forget orientation', 'error')
        return
      }
      setData(res)
      setEditText('')
      setEditing(false)
      showToast('Orientation forgotten', 'success')
    } catch (err) {
      console.error('Failed to forget orientation:', err)
      showToast('Failed to forget orientation', 'error')
    }
  }

  if (loading) {
    return <div className="text-xs text-[var(--faint)]">Loading…</div>
  }

  if (data?.orientation === null) {
    // Never scanned and left-over-from-the-last-scan used to render as the identical blank card.
    // A scan only explains a couple of parts per press, so a part beyond that budget is not a
    // problem with the repository — it just wasn't reached yet, and the next Scan press picks it
    // up. That is not a queue: nothing runs on its own, so the copy must not say "queued" or
    // "waiting to be processed".
    return (
      <Card className="p-4">
        {data.deferred ? (
          <EmptyState
            title="Not part of the last scan"
            hint="A scan only explains a couple of parts at a time, and this one wasn't reached — nothing is wrong with the repository. Press Scan again to pick it up."
          />
        ) : (
          <EmptyState
            title="Nothing recorded yet"
            hint="Describe how this repository resolves its paths, and the scan will use it."
          />
        )}
      </Card>
    )
  }

  const orientation = data?.orientation
  if (!orientation) {
    return null
  }
  // The same file appears in both lists below. Marking it where the claims are listed is what makes
  // the pair readable: otherwise the evidence list silently vouches for a file the warning block is
  // simultaneously disowning.
  const staleEvidence = new Set(data?.stale ?? [])

  if (editing) {
    return (
      <Card className="p-3">
        <textarea
          value={editText}
          onChange={(e) => setEditText(e.target.value)}
          className={`${INPUT} w-full h-48 p-2 text-xs`}
        />
        {parseError && (
          <div className="mt-2 text-xs text-[var(--danger)]">{parseError}</div>
        )}
        <div className="mt-3 flex gap-2">
          <Button onClick={handleSave}>Save</Button>
          <Button variant="subtle" onClick={() => setEditing(false)}>Cancel</Button>
        </div>
      </Card>
    )
  }

  return (
    <Card className="p-3">
      <div className="flex items-center justify-between mb-2">
        <SectionHeader as="span">Orientation</SectionHeader>
        {/* Editing corrects a claim; Forget is for one that should never have been recorded —
            a derived orientation that read the repository wrong, or a hand-declared one that no
            longer applies. The project-wide reset already removes orientations regardless of who
            wrote them, so this targeted undo is deliberately not stricter than that. Both are the
            card's housekeeping, so they sit in its menu (redesign A2 Task 5). */}
        <RowMenu label="Orientation actions" actions={[
          { key: 'edit', label: 'Edit', icon: 'edit', onSelect: () => setEditing(true) },
          { key: 'forget', label: 'Forget', icon: 'delete', danger: true, onSelect: () => { void handleForget() } },
        ]} />
      </div>

      <div className="space-y-3 text-xs">
        {/* Path Prefixes */}
        {orientation.path_prefixes.length > 0 && (
          <div>
            <div className="eyebrow mb-2">Path Prefixes</div>
            <div className="space-y-2">
              {orientation.path_prefixes.map((pp, i) => (
                <div key={`pp-${i}`}>
                  <div className="text-xs font-mono" style={{ color: 'var(--muted)' }}>
                    {pp.files}
                  </div>
                  <div className="text-xs font-mono">
                    {pp.prefix}
                  </div>
                </div>
              ))}
            </div>
          </div>
        )}

        {/* Build Directories */}
        {orientation.build_dirs.length > 0 && (
          <div>
            <div className="eyebrow mb-1">Build Directories</div>
            <div className="flex flex-wrap gap-1">
              {orientation.build_dirs.map((dir, i) => (
                <code key={i} className="px-1.5 py-0.5 border border-[var(--border)] bg-[var(--bg)] text-[var(--muted)]">
                  {dir}
                </code>
              ))}
            </div>
          </div>
        )}

        {/* Own Hosts */}
        {orientation.own_hosts.length > 0 && (
          <div>
            <div className="eyebrow mb-1">Own Hosts</div>
            <div className="flex flex-wrap gap-1">
              {orientation.own_hosts.map((host, i) => (
                <code key={i} className="px-1.5 py-0.5 border border-[var(--border)] bg-[var(--bg)] text-[var(--muted)]">
                  {host}
                </code>
              ))}
            </div>
          </div>
        )}

        {/* Who wrote this, and what the claims above rest on. The first named property of an
            orientation is that it is evidence-linked — a claim you cannot check is the thing this
            design exists to avoid — and this is the panel that exists to make one legible. `source`
            matters most: "declared" is a human's reading of the repository, "derived" is an agent's,
            and a machine-written orientation must not look identical to a hand-written one. */}
        <div className="pt-2 border-t border-[var(--border-soft)]">
          <div className="eyebrow mb-1">
            {orientation.source === 'derived'
              ? (orientation.complete === false
                  ? 'Derived by Glyph — unfinished, from'
                  : 'Derived by Glyph — from')
              : 'Declared by hand — from'}
          </div>
          {orientation.evidence.length > 0 ? (
            <div className="space-y-0.5">
              {orientation.evidence.map((e, i) => (
                <div key={`ev-${i}`} className="text-xs font-mono"
                     style={{ color: staleEvidence.has(e.path) ? 'var(--warn)' : 'var(--muted)' }}>
                  {staleEvidence.has(e.path) ? `${e.path} — changed since it was read` : e.path}
                </div>
              ))}
            </div>
          ) : (
            <div className="text-xs" style={{ color: 'var(--muted)' }}>
              No file was recorded for these claims, so none of them can be checked.
            </div>
          )}
          {orientation.note && (
            <div className="text-xs mt-1" style={{ color: 'var(--muted)' }}>{orientation.note}</div>
          )}
        </div>

        {/* Stale Warning */}
        {data?.stale && data.stale.length > 0 && (
          <div style={{ color: 'var(--warn)' }} className="mt-2 pt-2 border-t border-[var(--warn-border)]">
            <div className="text-[10px] font-medium mb-1">These may no longer hold — the files they were derived from have changed:</div>
            <div className="space-y-1">
              {data.stale.map((path, i) => (
                <div key={i} className="text-[10px]">{path}</div>
              ))}
            </div>
          </div>
        )}
      </div>
    </Card>
  )
}
