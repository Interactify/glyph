import { useLayoutEffect, useState } from 'react'
import { useSettings } from '../store/settings'

/** How much Glyph moves (spec §2, principle 4). Written on <html data-motion>; motion.css and the
 *  PixelField read it from there, so there is ONE place the choice lives on the page. */
export type Motion = 'full' | 'reduced' | 'off'

export const REDUCED_MOTION_QUERY = '(prefers-reduced-motion: reduce)'

/** Where the last loaded choice is cached, so the next load can apply it before the first paint
 *  (index.html's head script and main.tsx read it synchronously). Settings is the one source of
 *  truth; this is only a same-device guess for the moment before Settings loads. The CHOICE is
 *  cached, not the OS-lowered level — the OS is asked again on every load. */
export const MOTION_CACHE_KEY = 'glyph-ui-motion'

const isMotion = (v: unknown): v is Motion => v === 'full' || v === 'reduced' || v === 'off'

export function cachedMotion(): Motion | null {
  try {
    const v = localStorage.getItem(MOTION_CACHE_KEY)
    return isMotion(v) ? v : null
  } catch {
    return null          // private mode / blocked storage — the OS preference decides
  }
}

function cacheMotion(choice: Motion): void {
  try {
    localStorage.setItem(MOTION_CACHE_KEY, choice)
  } catch {
    /* best-effort only */
  }
}

/** The person's Settings choice, lowered by the OS: a system asking for reduced motion turns "full"
 *  into "reduced" but never turns "off" back on. Anything unknown (not saved yet) is "full". */
export function resolveMotion(choice: unknown, osPrefersReduced: boolean): Motion {
  const c: Motion = isMotion(choice) ? choice : 'full'
  return c === 'full' && osPrefersReduced ? 'reduced' : c
}

function mediaQuery(): MediaQueryList | null {
  return typeof window !== 'undefined' && typeof window.matchMedia === 'function'
    ? window.matchMedia(REDUCED_MOTION_QUERY)
    : null
}

/** Before the tree renders (main.tsx): the cached choice — else nothing, i.e. the OS decides —
 *  resolved against the OS and written on <html>, so no entrance plays for someone who chose less. */
export function applyInitialMotion(): Motion {
  const motion = resolveMotion(cachedMotion() ?? undefined, mediaQuery()?.matches ?? false)
  document.documentElement.dataset.motion = motion
  return motion
}

/** Whether the OS asks for reduced motion right now, kept live. */
export function useOsReducedMotion(): boolean {
  const [osReduced, setOsReduced] = useState(() => mediaQuery()?.matches ?? false)
  useLayoutEffect(() => {
    const mq = mediaQuery()
    if (!mq) return
    const onChange = (e: { matches: boolean }) => setOsReduced(e.matches)
    setOsReduced(mq.matches)
    mq.addEventListener('change', onChange)
    return () => mq.removeEventListener('change', onChange)
  }, [])
  return osReduced
}

/** Resolve the motion level from Settings (`ui_motion`) + `prefers-reduced-motion`, keep it live, and
 *  write it on <html data-motion>. Mount once, high in the tree. A layout effect, so the attribute
 *  is on <html> before the first paint of whatever mounts with it (no boot frame played by mistake).
 *
 *  While Settings has not loaded (`ui_motion` undefined) it writes nothing: main.tsx already applied
 *  the cached (or the OS's) level, and writing "full" here would undo a reduced/off choice for the
 *  moment before the real value arrives. */
export function useMotion(): Motion {
  const choice = useSettings((s) => s.settings.ui_motion)
  const osReduced = useOsReducedMotion()
  const motion = resolveMotion(choice ?? cachedMotion() ?? undefined, osReduced)
  useLayoutEffect(() => {
    if (choice === undefined) return
    document.documentElement.dataset.motion = motion
    if (isMotion(choice)) cacheMotion(choice)
  }, [choice, motion])
  return motion
}
