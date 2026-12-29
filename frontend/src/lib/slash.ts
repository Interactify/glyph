import { EFFORT_COST, EFFORT_LEVELS, effortLevelsFor } from './effort'
import { skillSuggestions } from './skillAutocomplete'

// The composer's `/` commands: ONE list, read by the parser that runs a command (App's
// handleSlashCommand) and by the completion list under the composer. A command that is not in here
// is not a command — "/Users/alice/…" pasted into the box is a message.
//
// The four toggles and deep research used to be chips in a row above the composer (redesign A2
// Task 2 moved them here and into ⌘K). What each one DOES is not in this file: `/verify on` calls
// the same store function the chip did (store/composer.ts), so there is one behaviour, three ways in.

export type SlashCommand = {
  name: string
  /** What follows the name, as shown in the list — absent for a command that takes nothing. */
  args?: string
  description: string
}

export const SLASH_COMMANDS: SlashCommand[] = [
  { name: 'think', args: '<level>', description: 'how hard the model thinks on the next tasks' },
  { name: 'approve-all', args: 'on|off', description: 'python/shell run without asking in this session' },
  { name: 'plan-mode', args: 'on|off', description: 'write a task tree first and ask before starting' },
  { name: 'verify', args: 'on|off', description: 'an independent check before work is marked done' },
  { name: 'research', args: '<question>', description: 'deep research on a question' },
  { name: 'skill', args: '<slug> <task>', description: 'run a task with one skill' },
  { name: 'model', args: '<name>|default', description: "choose this conversation's model" },
  { name: 'category', args: '<name>', description: "set this session's model category" },
  { name: 'compress', description: "compress this session's context" },
  { name: 'help', description: 'list the commands' },
]

const NAMES = new Set(SLASH_COMMANDS.map((c) => c.name))

/** A known command and the rest of its line, or null for anything else. */
export function parseSlash(text: string): { name: string; rest: string } | null {
  const m = text.match(/^\/(\S+)\s*([\s\S]*)$/)
  if (!m || !NAMES.has(m[1])) return null
  return { name: m[1], rest: m[2].trim() }
}

/** `on` / `off` → true / false; anything else → null (the caller says how to use it). */
export function parseOnOff(arg: string): boolean | null {
  const a = arg.trim().toLowerCase()
  return a === 'on' ? true : a === 'off' ? false : null
}

/** A `/think` argument → the composer's effort value ('' = inherit), or null when it is not one. */
export function parseThink(arg: string, allowed?: readonly string[] | null): string | null {
  const a = arg.trim().toLowerCase()
  if (a === 'inherit') return ''
  const levels = allowed && allowed.length > 0 ? allowed : EFFORT_LEVELS
  return (levels as readonly string[]).includes(a) ? a : null
}

export type Completion = {
  /** What the composer holds once this is picked. */
  value: string
  /** The row's main text. */
  label: string
  /** The faint text beside it. */
  hint: string
}

export type CompletionContext = {
  skills: string[]
  /** The effort a task inherits when none is set here, and which layer it comes from. */
  inherited: string
  inheritedFrom: string
  /** What each level measured on the configured model (Settings' `effort_levels`); absent or
   *  empty until it is measured. */
  effortHints?: Record<string, string>
  /** Server-advertised `reasoning_efforts` for the active model, when reported on `/v1/models`. */
  effortOptions?: readonly string[]
}

const TOGGLES = new Set(['approve-all', 'plan-mode', 'verify'])

function thinkOptions(ctx: CompletionContext): { arg: string; hint: string }[] {
  const levels = effortLevelsFor(ctx.effortOptions)
  return [
    { arg: 'inherit', hint: ctx.inherited
      ? `inherits ${ctx.inherited} from the ${ctx.inheritedFrom}`
      : 'no level set anywhere' },
    ...levels.map((l) => ({ arg: l, hint: ctx.effortHints?.[l] || EFFORT_COST[l] || l })),
  ]
}

/**
 * The rows under the composer for what is typed, or null when no list belongs there at all.
 * Cheap on purpose: anything not starting with "/" returns at the first character, so ordinary
 * typing never builds a list. A row that is exactly what is already typed is left out, so Enter on
 * a finished command sends it instead of "completing" it to itself.
 */
export function slashCompletions(text: string, ctx: CompletionContext): Completion[] | null {
  if (!text.startsWith('/')) return null

  const skills = skillSuggestions(text, ctx.skills)
  if (skills) return skills.map((s) => ({ value: `/skill ${s} `, label: `/skill ${s}`, hint: 'skill' }))

  const name = text.match(/^\/(\S*)$/)
  if (name) {
    return SLASH_COMMANDS
      .filter((c) => c.name.startsWith(name[1]))
      .map((c) => ({
        value: c.args ? `/${c.name} ` : `/${c.name}`,
        label: `/${c.name}${c.args ? ` ${c.args}` : ''}`,
        hint: c.description,
      }))
      .filter((c) => c.value !== text)
  }

  const arg = text.match(/^\/(\S+) (\S*)$/)
  if (!arg) return null
  const [, cmd, partial] = arg
  const p = partial.toLowerCase()
  let opts: { arg: string; hint: string }[]
  if (TOGGLES.has(cmd)) opts = [{ arg: 'on', hint: 'turn on' }, { arg: 'off', hint: 'turn off' }]
  else if (cmd === 'think') opts = thinkOptions(ctx)
  else return null
  return opts
    .filter((o) => o.arg.startsWith(p))
    .map((o) => ({ value: `/${cmd} ${o.arg}`, label: `/${cmd} ${o.arg}`, hint: o.hint }))
    .filter((c) => c.value !== text)
}
