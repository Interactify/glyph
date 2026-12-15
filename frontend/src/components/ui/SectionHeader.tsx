import type { ReactNode } from 'react'

type Tag = 'div' | 'h1' | 'h2' | 'h3' | 'span'

// THE section header: the `.eyebrow` recipe (index.css — 11px, uppercase, 2px tracking, --faint),
// as in the artboard's PROJECTS / PLAN · 3/8. `as` keeps a panel's title a real heading (its role
// and level) while it looks like every other header.
export function SectionHeader({ children, className = '', as: Tag = 'div' }: {
  children: ReactNode; className?: string; as?: Tag
}) {
  return <Tag className={`eyebrow ${className}`}>{children}</Tag>
}

/**
 * A panel's top line: its name as an eyebrow heading, ruled off from the body, with the panel's
 * own quiet controls (refresh, mark all read) at the right. One recipe where every panel wrote its
 * own `px-4 py-2 text-[10px] uppercase …` strip.
 */
export function PanelHeader({ title, children, className = '' }: {
  title: ReactNode; children?: ReactNode; className?: string
}) {
  return (
    <header className={`flex items-center justify-between gap-3 px-4 py-2 border-b border-[var(--border)] ${className}`}>
      <h1 className="eyebrow min-w-0 truncate">{title}</h1>
      {children && <div className="flex shrink-0 items-center gap-2">{children}</div>}
    </header>
  )
}

export type RowTone = 'default' | 'unread'

// A row's surface is chosen HERE, never by a caller appending a second `bg-…`: two arbitrary
// utilities for one property are emitted in Tailwind's own order (by name), not the class string's,
// so an appended `bg-[var(--accent-soft)]` lost to the row's `bg-[var(--panel)]` and every unread
// Inbox row looked read.
const ROW_TONES: Record<RowTone, string> = {
  default: 'bg-[var(--panel)]',
  unread: 'bg-[var(--accent-soft)]',
}

/**
 * A list row (Terminal Night): a 1px rule on a surface step. `nudge` is g-row's 2px hover shift, for
 * one-line rows only: a card that holds buttons must not move them under the pointer, nor become a
 * stacking context (a hover transform) that traps its open RowMenu under a later sibling.
 */
export function rowClass({ tone = 'default', nudge = true }: { tone?: RowTone; nudge?: boolean } = {}) {
  return `${nudge ? 'g-row ' : ''}border border-[var(--border)] ${ROW_TONES[tone]} hover:border-[var(--border-soft)]`
}

/** A one-line list row that nudges on hover (g-row). */
export const ROW = rowClass()
/** The same surface for a card-like row that holds controls: it does not move. */
export const CARD_ROW = rowClass({ nudge: false })
