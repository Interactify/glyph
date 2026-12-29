import { useEffect } from 'react'
import { create } from 'zustand'
import { api } from '../lib/api'
import { useApprovals } from './approvals'
import { useSessions } from './sessions'
import { useToasts } from './toasts'
import { useSettings } from './settings'
import { effortLevelsFor } from '../lib/effort'
import { effortsForModel, useChatModels } from '../lib/sessionModel'
import type { PaletteAction } from '../lib/commands'

// What the composer sends WITH a message, and the two session switches beside it. These were chips
// in a row above the composer, held in the pane's own state; redesign A2 Task 2 took them off the
// row, and a control that leaves the screen must stay reachable — from a `/` command, from ⌘K, and
// as a status pill in the composer while it is on. Three ways in, so the state lives here, and each
// of the three calls the SAME function below: the one the chip called, unchanged.
//
// Approve all and plan mode are the SESSION's: saved through their endpoints and read from the
// session's record in store/sessions.ts (`useSessionFlags`) — never mirrored here, where a copy went
// stale whenever the composer was not mounted. The rest travels with the next message and is kept
// PER SESSION: a choice made in one session must never ride along from another.

/** What travels with the next message, for one session. */
export type Choices = {
  /** '' = inherit (task > project > role > global), else one of EFFORT_LEVELS. */
  effort: string
  /** One-shot: armed for the next message, turned off again once it is sent. */
  deepResearch: boolean
  depth: string
  verify: boolean
}

type ComposerState = {
  /** Keyed by session id: a choice made in one session never rides along from another, and going
   *  back to a session finds its choices where they were. `verify` is absent until overridden. */
  bySession: Record<string, Partial<Choices>>
  /** The Settings default for `verify`, last followed. */
  verifyDefault: boolean | null

  setEffort: (sessionId: string | null, v: string) => void
  setDeepResearch: (sessionId: string | null, on: boolean) => void
  setDepth: (sessionId: string | null, d: string) => void
  setVerify: (sessionId: string | null, on: boolean) => void
  followVerifyDefault: (d: boolean) => void
  setAutoApprove: (sessionId: string | null, on: boolean) => Promise<void>
  setPlanMode: (sessionId: string | null, on: boolean) => Promise<void>
}

export const COMPOSER_DEFAULTS = {
  bySession: {},
  verifyDefault: null,
} satisfies Partial<ComposerState>

/** One session's choices, with the defaults filled in. */
export function choicesOf(s: Pick<ComposerState, 'bySession' | 'verifyDefault'>, sessionId: string | null): Choices {
  const c = (sessionId && s.bySession[sessionId]) || {}
  return {
    effort: c.effort ?? '',
    deepResearch: c.deepResearch ?? false,
    depth: c.depth ?? 'grundig',
    verify: c.verify ?? s.verifyDefault ?? false,
  }
}

/** The session's choices as a component reads them — one primitive per selector, so a change in
 *  another session re-renders nothing here. */
export function useChoices(sessionId: string | null): Choices {
  const effort = useComposer((s) => choicesOf(s, sessionId).effort)
  const deepResearch = useComposer((s) => choicesOf(s, sessionId).deepResearch)
  const depth = useComposer((s) => choicesOf(s, sessionId).depth)
  const verify = useComposer((s) => choicesOf(s, sessionId).verify)
  return { effort, deepResearch, depth, verify }
}

export const useComposer = create<ComposerState>((set, get) => {
  const patch = (sessionId: string | null, p: Partial<Choices>) => {
    if (!sessionId) return
    set((s) => ({ bySession: { ...s.bySession, [sessionId]: { ...s.bySession[sessionId], ...p } } }))
  }
  return {
    ...COMPOSER_DEFAULTS,

    setEffort: (sid, effort) => patch(sid, { effort }),
    setDeepResearch: (sid, deepResearch) => patch(sid, { deepResearch }),
    setDepth: (sid, depth) => patch(sid, { depth }),
    setVerify: (sid, verify) => patch(sid, { verify }),
    // Verify is OPT-IN, following Settings until the person overrides it. When the default CHANGES
    // it wins everywhere again, as the chip's `useEffect([verifyDefault])` made it win.
    followVerifyDefault: (d) => {
      if (get().verifyDefault === d) return
      set((s) => ({
        verifyDefault: d,
        bySession: Object.fromEntries(Object.entries(s.bySession).map(([id, c]) => {
          const { verify: _dropped, ...rest } = c
          return [id, rest]
        })),
      }))
    },
    // The record is written only once the server has the switch: a refused save leaves it as it was
    // and says so, rather than a pill and a ⌘K label that claim a state the agent does not run under.
    setAutoApprove: async (sessionId, on) => {
      if (!sessionId) return
      try {
        await api.setAutoApprove(sessionId, on)
      } catch {
        useToasts.getState().push(`Approve all could not be turned ${on ? 'on' : 'off'}.`, 'error')
        return
      }
      useSessions.getState().setFlags(sessionId, { auto_approve: on ? 1 : 0 })
      if (on) {
        // clear any prompts already waiting in this conversation
        useApprovals.getState().pending.forEach((a) => useApprovals.getState().resolve(a.id, true))
      }
    },
    setPlanMode: async (sessionId, on) => {
      if (!sessionId) return
      try {
        await api.setPlanMode(sessionId, on)
      } catch {
        useToasts.getState().push(`Plan mode could not be turned ${on ? 'on' : 'off'}.`, 'error')
        return
      }
      useSessions.getState().setFlags(sessionId, { plan_mode: on ? 1 : 0 })
    },
  }
})

/**
 * Follow the Settings default for verify. Mounted in App, so ⌘K knows the default before the composer
 * was ever on screen (final review M14): it used to be followed only by the composer's own effect, so
 * ⌘K read "Verify: turn on" with the default on, and a ⌘K choice made then was wiped by the composer's
 * first mount (null → true read as a changed default). The composer mounts it too, for where it is
 * shown without App; following an unchanged default does nothing.
 */
export function useFollowVerifyDefault(): void {
  const d = useSettings((s) => s.settings.verify_before_done ?? false)
  useEffect(() => { useComposer.getState().followVerifyDefault(d) }, [d])
}

/** What the ⌘K toggle entries need to know. */
export type ToggleState = Choices & { autoApprove: boolean; planMode: boolean }

/**
 * The composer's switches as ⌘K entries, under "Toggles". Each runs the same store function as its
 * pill and its `/` command, and shows that command where a chord would go. Ids are stable — the
 * label says what choosing it will do, so it follows the state; the id never does.
 */
export function composerToggleActions(sessionId: string | null, s: ToggleState): PaletteAction[] {
  if (!sessionId) return []
  const c = useComposer.getState
  const onOff = (on: boolean) => (on ? 'turn off' : 'turn on')
  return [
    { id: 'toggle-approve-all', label: `Approve all: ${onOff(s.autoApprove)}`, group: 'Toggles', icon: 'check',
      keywords: ['auto approve', 'permissions', 'ask', 'shell', 'python', 'boss'],
      shortcut: '/approve-all', run: () => { void c().setAutoApprove(sessionId, !s.autoApprove) } },
    { id: 'toggle-plan-mode', label: `Plan mode: ${onOff(s.planMode)}`, group: 'Toggles', icon: 'list',
      keywords: ['plan first', 'task tree', 'propose'],
      shortcut: '/plan-mode', run: () => { void c().setPlanMode(sessionId, !s.planMode) } },
    { id: 'toggle-verify', label: `Verify: ${onOff(s.verify)}`, group: 'Toggles', icon: 'shield',
      keywords: ['verification', 'check', 'independent', 'done'],
      shortcut: '/verify', run: () => c().setVerify(sessionId, !s.verify) },
    { id: 'toggle-deep-research', label: s.deepResearch ? 'Deep research: turn off' : 'Deep research: arm for the next message',
      group: 'Toggles', icon: 'search', keywords: ['research', 'investigate', 'sources', 'web'],
      shortcut: '/research', run: () => c().setDeepResearch(sessionId, !s.deepResearch) },
    ...['inherit', ...effortLevelsFor(
      effortsForModel(
        useChatModels.getState().listing,
        useSessions.getState().sessions.find((x) => x.id === sessionId)?.model
          || useChatModels.getState().listing?.follow?.ref,
      ),
    )].map((level): PaletteAction => ({
      id: `toggle-think-${level}`, label: `Think: ${level}`, group: 'Toggles', icon: 'skills',
      keywords: ['effort', 'reasoning', 'thinking'],
      shortcut: `/think ${level}`, run: () => c().setEffort(sessionId, level === 'inherit' ? '' : level),
    })),
  ]
}
