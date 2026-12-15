import { Component, lazy, Suspense, type ComponentProps, type ComponentType, type ReactNode } from 'react'
import { Button } from './ui'

// Code-splitting for the panels that are never the first screen (redesign A3, Task 2): each one is
// its own chunk, fetched the first time it is opened — from the sidebar, ⌘K or a tab — instead of
// being parsed before the conversation can paint.
//
// While a panel's chunk is on its way, its place holds a small bordered skeleton. The skeleton takes
// the SAME slot the panel will (`fill`: the page's flex-1 column; otherwise an in-flow block), is not
// focusable and moves no focus, so the panel resolving into it neither shifts the layout around it
// nor takes the keyboard away from wherever it was.

export function PanelSkeleton({ fill = true }: { fill?: boolean }) {
  return (
    <div
      data-panel-skeleton=""
      aria-busy="true"
      className={fill ? 'flex-1 min-w-0 min-h-0 p-4' : 'min-w-0 p-4'}
    >
      <div className="g-boot h-16 rounded border border-[var(--border)] bg-[var(--rail)]" />
    </div>
  )
}

/**
 * What a panel shows when its chunk could not be fetched — in the panel's own slot, never the whole app.
 *
 * Before the split every panel was in the entry and could not fail to load. A chunk can: the frontend
 * is rebuilt while a window stays open (the old hashed file names are gone and the server answers
 * 404), or the line to a remote Glyph drops. React.lazy rethrows that at render, and with nothing to
 * catch it React unmounts the whole root — the conversation, the sidebar, a prompt waiting for an
 * answer (A3 final review I3). A rejected lazy() stays rejected, so the way back is a reload, which
 * fetches the new index and its new chunk names.
 */
export function PanelFailed({ fill = true }: { fill?: boolean }) {
  return (
    <div data-panel-failed="" role="alert" className={fill ? 'flex-1 min-w-0 min-h-0 p-4' : 'min-w-0 p-4'}>
      <div className="rounded border border-[var(--border)] bg-[var(--rail)] p-3 flex items-center gap-3 text-sm">
        <span className="text-[var(--muted)] flex-1 min-w-0">This panel failed to load — Glyph may have been updated while it was open.</span>
        <Button variant="subtle" onClick={() => window.location.reload()}>Reload</Button>
      </div>
    </div>
  )
}

class ChunkBoundary extends Component<{ fill: boolean; children: ReactNode }, { failed: boolean }> {
  state = { failed: false }
  static getDerivedStateFromError() {
    return { failed: true }
  }
  render() {
    return this.state.failed ? <PanelFailed fill={this.props.fill} /> : this.props.children
  }
}

/**
 * A component that renders `load`'s component behind its own Suspense boundary, with the skeleton as
 * the fallback, and behind an error boundary that turns a chunk that failed to load into PanelFailed. The props are the loaded component's own, so a call site reads exactly as before.
 * `fill` says which slot the panel fills: a page column (default) or a block inside another panel.
 */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- any component; its props flow through
export function lazyPanel<C extends ComponentType<any>>(
  load: () => Promise<C>,
  { fill = true }: { fill?: boolean } = {},
): ComponentType<ComponentProps<C>> {
  const Lazy = lazy(async () => ({ default: await load() }))
  const Inner = Lazy as unknown as ComponentType<ComponentProps<C>>
  function LazyPanel(props: ComponentProps<C>) {
    return (
      <ChunkBoundary fill={fill}>
        <Suspense fallback={<PanelSkeleton fill={fill} />}>
          <Inner {...props} />
        </Suspense>
      </ChunkBoundary>
    )
  }
  return LazyPanel
}
