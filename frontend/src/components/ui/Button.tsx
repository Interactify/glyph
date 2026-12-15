import { forwardRef, useEffect, useRef, useState } from 'react'
import type { ButtonHTMLAttributes, MouseEvent, ReactNode } from 'react'

type Variant = 'primary' | 'secondary' | 'danger' | 'ghost' | 'subtle' | 'warn'
type Size = 'sm' | 'md'

// Encapsulates the button class strings that were duplicated 5+ times per file. Variants map
// to the semantic tokens in index.css so there's one source of truth for accent/danger styling.
// Terminal Night (spec §1.3, A2 Task 5): the primary is an accent FILL, a secondary is a 1px border
// and no fill, a danger is the danger colour as border and text — never a filled red slab. Every
// variant carries its own border colour (ghost none), so a bordered and a filled button stand the
// same height side by side.
export const BUTTON_VARIANTS: Record<Variant, string> = {
  primary: 'border border-[var(--accent)] bg-[var(--accent)] text-[var(--on-accent)] font-medium hover:brightness-110',
  secondary: 'border border-[var(--border-soft)] bg-transparent text-[var(--text)] hover:border-[var(--accent)] hover:text-[var(--accent)]',
  danger: 'border border-[var(--danger)] bg-transparent text-[var(--danger)] hover:bg-[var(--danger-bg)]',
  ghost: 'bg-transparent text-[var(--muted)] hover:text-[var(--text)] hover:bg-[var(--accent-soft)]',
  // The quieter secondary: the same border, the label in --muted until hovered. Kept as its own
  // name because two dozen call sites mean exactly this.
  subtle: 'border border-[var(--border-soft)] bg-transparent text-[var(--muted)] hover:border-[var(--accent)] hover:text-[var(--text)]',
  // The decision on a card that waits for you (question / approval / password). --bg as the label:
  // themes.test.ts holds --warn to 4.5:1 on --bg in every theme, light ones included.
  warn: 'border border-[var(--warn)] bg-[var(--warn)] text-[var(--bg)] font-medium hover:brightness-110',
}
const SIZES: Record<Size, string> = {
  sm: 'px-2.5 py-1 text-xs gap-1',
  md: 'px-3 py-1.5 text-sm gap-1.5',
}

type Props = {
  variant?: Variant
  size?: Size
  children: ReactNode
  // `unknown`, not `void | Promise<...>`: React's own handler type accepts any return, and call
  // sites legitimately produce `cond && doThing()` which is `"" | null | Promise<…>`. The runtime
  // check below is what decides whether there is something to await.
  onClick?: (e: MouseEvent<HTMLButtonElement>) => unknown
} & Omit<ButtonHTMLAttributes<HTMLButtonElement>, 'onClick'>

// Forwards its ref: a menu has to be able to hand the keyboard back to the control that opened it
// when it closes (see `useMenu`), and a design-system button nobody can focus programmatically
// would push every such control into hand-rolling its own <button>.
export const Button = forwardRef<HTMLButtonElement, Props>(function Button({
  variant = 'primary',
  size = 'sm',
  className = '',
  children,
  onClick,
  disabled,
  ...rest
}: Props, ref) {
  // Scanning, filing an issue and dispatching a fix all take seconds, during which the button looked
  // untouched — so people pressed again and Glyph filed the issue twice or dispatched the same fix
  // twice. Rather than thread a pending flag through two dozen call sites, a button whose handler
  // returns a promise disables itself until it settles. That stops the double-send AND supplies the
  // "I heard you" that was missing, for every button in the app at once.
  const [busy, setBusy] = useState(false)
  const mounted = useRef(true)
  useEffect(() => () => { mounted.current = false }, [])

  const handleClick = onClick && ((e: MouseEvent<HTMLButtonElement>) => {
    const result = onClick(e)
    if (!result || typeof (result as Promise<unknown>).then !== 'function') return  // sync: unchanged
    setBusy(true)
    // `finally`, not `then`: a failed action must leave the button usable, or one network blip
    // wedges it until the panel remounts. The trailing catch keeps THIS chain from becoming an
    // unhandled rejection — it logs rather than swallows, because attaching a handler here makes the
    // button the only reporter left when the caller didn't handle its own failure.
    void Promise.resolve(result)
      .finally(() => { if (mounted.current) setBusy(false) })
      .catch((err) => console.error('Button action failed:', err))
  })

  return (
    <button
      ref={ref}
      className={`g-press inline-flex items-center justify-center rounded-md disabled:opacity-40 disabled:cursor-not-allowed ${BUTTON_VARIANTS[variant]} ${SIZES[size]} ${className}`}
      onClick={handleClick}
      disabled={disabled || busy}
      aria-busy={busy || undefined}
      {...rest}
    >
      {children}
    </button>
  )
})
