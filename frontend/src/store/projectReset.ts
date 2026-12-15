import { api } from '../lib/api'
import { useComponents } from './components'
import { useCrons } from './crons'
import { useInbox } from './inbox'
import { useKnowledge } from './knowledge'
import { useParts } from './parts'
import { useProcesses } from './processes'
import { useQueue } from './queue'
import { useSessions } from './sessions'

// Stores holding SESSION-scoped data — blueprint, scope, verify, sessionState, delegations — are
// deliberately NOT invalidated here, even though every session in the project is deleted server-side
// by a reset. That is not an oversight: `App.tsx`'s `[sessionId]`-keyed effect (around
// `useBlueprint.getState().load(sessionId)` / `useScope.getState().load(sessionId)`) only fires when
// `sessionId` itself changes, and `sessionId` there is `useSessions((s) => s.selectedId)` — a direct
// selector off the sessions store, not local state. `invalidateProjectStores` already drives
// `selectedId` to `''` (or the first surviving session) once every session is gone, which changes
// `sessionId` and re-keys that effect on its own. The chat/plan panels that read
// blueprint/scope/verify/sessionState/delegations are themselves gated on `{sessionId && ...}` in
// `App.tsx`'s render, so with no session selected they stop rendering and the stale data underneath
// is never shown. This protection is real but incidental — it depends on `App.tsx` wiring that lives
// far from this file — which is why it is written down here instead of left for the next reader to
// re-derive by tracing `App.tsx`.
//
// Four more session-scoped stores — approvals, clarify, passwords, blocked — need no
// entry here either, and their protection is stronger, not merely incidental: the same `[sessionId]`
// effect in `App.tsx` calls `.clear()` on all four UNCONDITIONALLY, before the `if (sessionId)` check
// that gates the loads above, so they go empty the instant `selectedId` changes — even to `''` —
// rather than just stop being rendered.

/**
 * Re-load everything a reset just emptied on the server.
 *
 * Every project-scoped store blanks itself only when the project id CHANGES (the `loadedFor` guards
 * in components.ts:39), and App.tsx re-loads knowledge and sessions only on a
 * projectId change too. A reset keeps the id, so without this the
 * panels keep showing pre-reset data — including live Fix and Merge buttons pointing at proposals
 * that no longer exist, which is worse than having no reset button.
 *
 * `loadedFor` is cleared first so each store takes its own blank-then-fill branch, and the two
 * fields `useComponents.load` never writes — the audit `proposals` and the cached `contracts` — are
 * cleared here, because nothing else ever would.
 *
 * `useInbox` is included with the same reasoning as `useProcesses`/`useQueue`: a global list, loaded
 * once at app mount, backed by a table (`notification`) the reset deletes rows from. Left out, a
 * notification already on screen keeps its live "Open" (pointing at a deleted session), mark-read and
 * remove actions targeting a row gone server-side — the same class of bug as the component proposals
 * above, just fainter because `InboxPanel` also reloads on its own mount.
 *
 * `allSettled`, not `all`: one panel's endpoint failing must not leave the other twelve stale.
 */
export async function invalidateProjectStores(projectId: string): Promise<void> {
  useComponents.setState({ loadedFor: null, proposals: [], contracts: {} })
  await Promise.allSettled([
    useComponents.getState().load(projectId),
    useParts.getState().load(projectId),
    useKnowledge.getState().load(projectId),
    useCrons.getState().load(projectId),
    useSessions.getState().load(projectId),
    useProcesses.getState().load(),
    useQueue.getState().load(),
    useInbox.getState().load(),
  ])
  // Every session in the project was deleted, so whatever was selected no longer exists.
  useSessions.getState().select(useSessions.getState().sessions[0]?.id ?? '')
}

/**
 * Forget what Glyph learned about a project, then make the UI agree with the server.
 *
 * NOT `if (res.ok)`. The server clears every DB row before it touches the directory
 * (`persistence/reset.reset_project_state`), so an `ok: false` carrying a `failed` list is a
 * PARTIAL reset — the case where the most was destroyed, not the least: the sessions, proposals and
 * notifications are already gone and only part of the directory refused. Skipping the invalidation
 * there is what leaves the panels showing pre-reset data with live Fix and Merge buttons on
 * proposals whose rows no longer exist — the exact outcome this file's other comment calls "worse
 * than having no reset button", reached through the failure path instead of the success one.
 *
 * The two `ok: false` shapes are distinguishable by the presence of the key, not its contents: a
 * refusal returns before `reset_project_state` runs and so carries no `removed`/`failed` at all,
 * while a partial always carries both (`failed` is only non-empty when something refused). Hence
 * `!== undefined` rather than a truthiness check — `failed: []` would mean "the directory cleared
 * cleanly", which is a success, not a reason to skip the re-load.
 */
export async function resetProjectLearning(projectId: string) {
  const res = await api.resetProject(projectId)
  if (res.ok || res.failed !== undefined) await invalidateProjectStores(projectId)
  return res
}
