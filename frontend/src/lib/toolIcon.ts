import type { IconName } from '../components/Icon'

// Map a tool call (and, for the browser, its sub-action) to an in-style icon, so the activity
// log leads with WHAT kind of action ran — a globe for a web search, a terminal for a shell
// command, etc. — instead of a generic status glyph. Status is conveyed by color + a trailing affix.
const BROWSER_ACTION: Record<string, IconName> = {
  navigate: 'globe',
  read: 'file',
  screenshot: 'camera',
  scroll: 'window',
  click: 'window',
  type: 'window',
}

const TOOL: Record<string, IconName> = {
  search: 'globe',
  browser: 'window',
  shell: 'terminal',
  files: 'file',
  code_search: 'code',
  recall: 'history',
  skills: 'skills',
  checklist: 'list',
  plan: 'list',          // the checklist's name in older sessions
  clarify: 'question',
  escalate: 'alert',
  delegate: 'branch',
  image: 'camera',
}

export function toolIcon(tool?: string, action?: string): IconName {
  if (tool === 'browser' && action && BROWSER_ACTION[action]) return BROWSER_ACTION[action]
  return (tool && TOOL[tool]) || 'dot'
}
