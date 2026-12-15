import { Button, Card } from './ui'
import { confirmAction } from '../store/confirm'
import { resetProjectLearning } from '../store/projectReset'
import { useToasts } from '../store/toasts'

// This paragraph has been wrong four times, each version more precisely wrong than the last,
// because each stated the RULE for where a task tree lives and `resolve_blueprint_base`
// (`blueprint.py`) keeps growing a new wrinkle: when a slug is given (every call site passes the
// session id), it does not decide by "does this session have a working dir now" — it prefers
// whichever base ALREADY holds `blueprints/<slug>/`. A session that started with no working
// directory, wrote its tree into Glyph's own project folder, and only later had a working
// directory set keeps reading and writing that tree from Glyph's own folder — the very thing this
// reset empties — even though the session now has a working directory. So the copy below asserts
// no mechanism, only the outcomes that are actually certain: repos are never touched; a task tree
// living in Glyph's own project folder goes, and whether a given session's tree is there depends
// on where it was first written, not on where the session points now; and scope answers always
// go, for every session, independent of the task tree.
const GOES =
  'Deletes what Glyph learned about this project: its memory and skills, the orientation, every ' +
  'session and its history, the queue, the notifications and the schedules, and what earlier ' +
  'scans and the old autopilot recorded. Your journey FILES are not touched — they live in the ' +
  'repo, under .glyph/journeys/.'
// The closing sentence is not a detail: the three GitHub watermarks are keyed by repo slug and are
// deliberately NOT cleared (`Database.clear_project_learning`'s docstring carries the reasoning).
// Since the reset also deletes every session and notification that could explain why Glyph is
// ignoring an issue, the dialog is the only place the user can learn it.
const STAYS =
  'Kept: the project itself, its GitHub repo link, its variables, and its parts — the checkout ' +
  'paths you typed. Your own repositories are not touched at all: ' +
  'docs/components/manifest.json, anything under <repo>/.glyph/, and every branch Glyph made are ' +
  'left exactly as they are. A task tree stored in Glyph\'s own project folder goes with the rest ' +
  '— whether a given session\'s tree is there depends on where it was first written, not on where ' +
  'the session points now — and every session\'s scope answers go regardless. One more thing is ' +
  'kept on purpose: GitHub issues and pull requests Glyph has already handled stay marked as ' +
  'handled, so the watcher will not go back over them a second time.'

export function ResetProjectCard({ projectId }: { projectId: string | null }) {
  const push = useToasts((s) => s.push)

  const onReset = async () => {
    if (!projectId) return
    const ok = await confirmAction({
      title: 'Forget everything Glyph learned about this project?',
      body: `${GOES} ${STAYS}`,
      confirmLabel: 'Forget it',
      danger: true,
    })
    if (!ok) return
    const res = await resetProjectLearning(projectId)
    if (!res.ok) {
      // A `failed` list means the reset ran and got part-way: the rows are gone, some files are
      // not. "Reset failed" would tell the user nothing happened, which is the opposite of the
      // truth — so name what is still on disk and say what has already gone. Without a `failed`
      // key the server refused before changing anything, and its own message is the whole story.
      push(res.failed?.length
        ? `Partly reset — Glyph's learning was deleted, but these would not go from disk: ` +
          `${res.failed.join(', ')}. Remove them yourself, or try again.`
        : res.error || 'Reset failed', 'error')
      return
    }
    push('Reset — what Glyph learned about this project is gone', 'success')
  }

  return (
    <Card tone="danger" className="p-3">
      <p className="text-[11px] text-[var(--muted)]">{GOES}</p>
      <p className="mt-2 text-[11px] text-[var(--muted)]">{STAYS}</p>
      <div className="mt-3">
        <Button variant="danger" disabled={!projectId} onClick={onReset}>
          Forget what Glyph learned
        </Button>
      </div>
    </Card>
  )
}
