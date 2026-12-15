import { useEffect, useRef, type CSSProperties } from 'react'
import { REDUCED_MOTION_QUERY } from './useMotion'

/* The pixel field (spec §2): the twinkling squares behind the shell, drawn so they cost almost nothing.
   - ONE <canvas>, ≤ MAX_SQUARES squares of 3 or 5 px on an 8 px grid (so no two overlap).
   - ≤ FIELD_FPS: requestAnimationFrame with a frame-skip. The twinkle is stepped (8 levels per cycle),
     so a frame redraws only the squares whose level changed — most frames touch a handful of rects.
   - Colours are the theme's tokens, read from the live custom properties once per mount and on every
     theme change (<html data-theme>) — never per frame.
   - Runs only while the tab is visible AND <html data-motion> is "full" (useMotion writes it; before it
     does, the OS's prefers-reduced-motion decides). Hidden pauses; reduced/off stops and clears. */

export const MAX_SQUARES = 200
export const FIELD_FPS = 30
/** One square per this many px² — the approved artboard's density (90 squares on 1440×900). */
const AREA_PER_SQUARE = 14_400
const GRID = 8
/** Fraction of squares kept inside the quiet band (behind the text column). */
const QUIET_KEEP = 0.35
/** The main column sits between the side panels: the field thins out there. Fractions of the width. */
const DEFAULT_QUIET: readonly [number, number] = [0.2, 0.8]

/** The artboard's four tones, as theme roles: accent, sub-agent purple, accent-2, the soft border. */
const COLOR_TOKENS = ['--accent', '--purple', '--accent-2', '--border-soft'] as const
const FALLBACK = ['#7aa2f7', '#bb9af7', '#7dcfff', '#3b4261']

const LO = 0.15
const HI = 0.9
const STEPS = 4
/** Level 0..7 → alpha: four steps up from LO, four down from HI (CSS `steps(4)` on a 0/50/100% twinkle). */
const ALPHAS = Array.from({ length: STEPS * 2 }, (_, i) =>
  i < STEPS ? LO + ((HI - LO) * i) / STEPS : HI - ((HI - LO) * (i - STEPS)) / STEPS)

export type Square = {
  /** CSS px, top-left. */
  x: number
  y: number
  size: 3 | 5
  /** Index into COLOR_TOKENS. */
  color: number
  /** Seconds per twinkle cycle, and its offset. */
  dur: number
  delay: number
}

export function fieldCount(w: number, h: number): number {
  if (w <= 0 || h <= 0) return 0
  return Math.min(MAX_SQUARES, Math.round((w * h) / AREA_PER_SQUARE))
}

/** A seeded layout: the same viewport always gets the same field, so resizing back does not reshuffle. */
export function layoutField(w: number, h: number, quiet: readonly [number, number] = DEFAULT_QUIET): Square[] {
  const n = fieldCount(w, h)
  const cols = Math.floor(w / GRID)
  const rows = Math.floor(h / GRID)
  if (!n || !cols || !rows) return []
  let seed = 7
  const rnd = () => { seed = (seed * 16807) % 2147483647; return seed / 2147483647 }
  const taken = new Set<number>()
  const out: Square[] = []
  for (let tries = 0; out.length < n && tries < n * 30; tries++) {
    const col = Math.floor(rnd() * cols)
    const row = Math.floor(rnd() * rows)
    const size: 3 | 5 = rnd() < 0.8 ? 3 : 5
    const color = Math.floor(rnd() * COLOR_TOKENS.length)
    const dur = 2 + rnd() * 4
    const delay = rnd() * 4
    const keep = rnd()
    const cell = row * cols + col
    if (taken.has(cell)) continue
    const x = col * GRID
    const fx = x / w
    if (fx > quiet[0] && fx < quiet[1] && keep > QUIET_KEEP) continue
    taken.add(cell)
    out.push({ x, y: row * GRID, size, color, dur, delay })
  }
  return out
}

/** The square's twinkle level (0..7) at time t seconds. */
function twinkleLevel(t: number, sq: Square): number {
  const phase = ((((t + sq.delay) % sq.dur) + sq.dur) % sq.dur) / sq.dur
  const up = phase < 0.5
  const seg = up ? phase * 2 : (phase - 0.5) * 2
  const k = Math.min(STEPS - 1, Math.floor(seg * STEPS))
  return up ? k : STEPS + k
}

export function twinkleAlpha(t: number, sq: Square): number {
  return ALPHAS[twinkleLevel(t, sq)]
}

/** A frame-skip for requestAnimationFrame: true at most `fps` times a second on any refresh rate.
 *  `last` advances on the ideal grid (so the average holds), with 1 ms of slack for timestamp jitter;
 *  after a long gap (a paused tab) it snaps to now instead of bursting to catch up. */
export function makeThrottle(fps: number): (now: number) => boolean {
  const interval = 1000 / fps
  let last = Number.NEGATIVE_INFINITY
  return (now) => {
    if (now - last < interval - 1) return false
    last = now - last > interval * 2 ? now : last + interval
    return true
  }
}

function motionAllowsField(): boolean {
  // A soft-style theme (Calm) is a plain everyday tool: no decorative field, whatever the motion level.
  if (document.documentElement.dataset.style === 'soft') return false
  const m = document.documentElement.dataset.motion
  if (m) return m === 'full'
  return !(typeof window.matchMedia === 'function' && window.matchMedia(REDUCED_MOTION_QUERY).matches)
}

type Props = {
  className?: string
  style?: CSSProperties
  /** The x-range (fractions of the width) behind the text column, where the field is thinner. */
  quiet?: readonly [number, number]
}

const BASE_STYLE: CSSProperties = {
  position: 'fixed', inset: 0, width: '100%', height: '100%', display: 'block', pointerEvents: 'none',
}

export function PixelField({ className, style, quiet = DEFAULT_QUIET }: Props) {
  const ref = useRef<HTMLCanvasElement>(null)
  const [q0, q1] = quiet

  useEffect(() => {
    const canvas = ref.current
    const ctx = canvas?.getContext('2d')
    if (!canvas || !ctx) return
    const root = document.documentElement

    let squares: Square[] = []
    /** Device-pixel rects, parallel to `squares` (drawn unscaled, so squares stay crisp at any DPR). */
    let rects: Array<[number, number, number]> = []
    /** The level each square is drawn at; -1 = not drawn yet. */
    let levels = new Int8Array(0)
    let colors: string[] = [...FALLBACK]
    let frame = 0
    let due = makeThrottle(FIELD_FPS)

    const readColors = () => {
      const cs = window.getComputedStyle(root)
      colors = COLOR_TOKENS.map((t, i) => cs.getPropertyValue(t).trim() || FALLBACK[i])
      levels.fill(-1)
    }

    const resize = () => {
      const w = window.innerWidth
      const h = window.innerHeight
      const dpr = Math.min(2, window.devicePixelRatio || 1)
      canvas.width = Math.round(w * dpr)       // resizing the bitmap also clears it
      canvas.height = Math.round(h * dpr)
      ctx.setTransform(1, 0, 0, 1, 0, 0)
      squares = layoutField(w, h, [q0, q1])
      rects = squares.map((s) => [Math.round(s.x * dpr), Math.round(s.y * dpr), Math.max(1, Math.round(s.size * dpr))])
      levels = new Int8Array(squares.length).fill(-1)
    }

    const draw = (now: number) => {
      const t = now / 1000
      for (let i = 0; i < squares.length; i++) {
        const lvl = twinkleLevel(t, squares[i])
        if (lvl === levels[i]) continue
        levels[i] = lvl
        const [x, y, s] = rects[i]
        ctx.clearRect(x, y, s, s)
        ctx.globalAlpha = ALPHAS[lvl]
        ctx.fillStyle = colors[squares[i].color]
        ctx.fillRect(x, y, s, s)
      }
      ctx.globalAlpha = 1
    }

    const tick = (now: number) => {
      frame = requestAnimationFrame(tick)
      if (due(now)) draw(now)
    }

    const stop = () => {
      if (frame) cancelAnimationFrame(frame)
      frame = 0
    }

    /** Start or stop to match the tab and the motion choice. */
    const sync = () => {
      const motionOk = motionAllowsField()
      if (motionOk && document.visibilityState !== 'hidden') {
        if (!frame) { due = makeThrottle(FIELD_FPS); frame = requestAnimationFrame(tick) }
        return
      }
      stop()
      if (!motionOk) {                        // reduced/off: no field at all, not a frozen one
        ctx.clearRect(0, 0, canvas.width, canvas.height)
        levels.fill(-1)
      }
    }

    resize()
    readColors()
    sync()

    const observer = new MutationObserver((records) => {
      if (records.some((r) => r.attributeName === 'data-theme')) readColors()
      sync()
    })
    observer.observe(root, { attributes: true, attributeFilter: ['data-motion', 'data-theme', 'data-style'] })
    document.addEventListener('visibilitychange', sync)
    window.addEventListener('resize', resize)
    return () => {
      stop()
      observer.disconnect()
      document.removeEventListener('visibilitychange', sync)
      window.removeEventListener('resize', resize)
    }
  }, [q0, q1])

  return <canvas ref={ref} aria-hidden="true" className={className} style={{ ...BASE_STYLE, ...style }} />
}
