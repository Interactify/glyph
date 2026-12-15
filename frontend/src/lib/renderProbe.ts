/**
 * A no-op that the render-count harness (src/perf/renderCounts.test.tsx) replaces to count renders it
 * cannot count from outside: a conversation row (`Bubble`) is rendered by ConversationPane's own
 * module, and a test can only intercept what crosses a module boundary. Called once per render of
 * what it names; costs one empty call.
 */
export function renderProbe(what: string, id: string): void {
  void what
  void id
}
