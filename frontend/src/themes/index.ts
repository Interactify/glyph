// Themes are ONE source (spec §1.2): a JSON file per theme holds its name, every colour token the
// components read, and the 16 ANSI roles the CLI renders with. The web writes the tokens onto
// <html>; the CLI reads the same files. index.css's :root carries Tokyo Night as the defaults so
// the first paint — before any JS — is already the default theme (a test keeps the two equal).
import tokyoNight from './tokyo-night.json'
import catppuccinLatte from './catppuccin-latte.json'
import catppuccinMocha from './catppuccin-mocha.json'
import gruvboxDark from './gruvbox-dark.json'
import nord from './nord.json'
import rosePine from './rose-pine.json'
import calmDark from './calm-dark.json'
import calmLight from './calm-light.json'

export const ANSI_ROLES = [
  'black', 'red', 'green', 'yellow', 'blue', 'magenta', 'cyan', 'white',
  'brightBlack', 'brightRed', 'brightGreen', 'brightYellow', 'brightBlue', 'brightMagenta', 'brightCyan', 'brightWhite',
] as const
export type AnsiRole = (typeof ANSI_ROLES)[number]

export type ThemeStyle = 'sharp' | 'soft'

export interface Theme {
  id: string
  name: string
  dark: boolean
  /** The shape-and-type layer: `sharp` (the default — square corners, JetBrains Mono everywhere,
   *  uppercase eyebrows, the pixel field) or `soft` (rounded corners, the system sans-serif for the
   *  interface, sentence-case headers, no pixel field). index.css keys off <html data-style>. */
  style?: ThemeStyle
  /** Where the values come from and every place a published value was changed (and why). */
  notes?: string[]
  /** Custom property name (`--bg`) → `#rrggbb`. */
  tokens: Record<string, string>
  ansi: Record<AnsiRole, string>
}

export const THEMES: readonly Theme[] = [
  tokyoNight, catppuccinLatte, catppuccinMocha, gruvboxDark, nord, rosePine, calmDark, calmLight,
] as Theme[]
export const DEFAULT_THEME_ID = 'tokyo-night'
const DEFAULT_THEME = THEMES[0]

/** Every token a theme must define (Tokyo Night's set is the reference; a test holds all themes to it). */
export const TOKEN_NAMES: readonly string[] = Object.keys(DEFAULT_THEME.tokens)

/** Tokens declared once in index.css that follow the theme without a per-theme value: aliases of
 *  themed tokens (`--warning: var(--warn)`), a shadow drawn in `var(--border)`, and the font stacks. */
export const THEME_INVARIANT: readonly string[] = ['--warning', '--warning-bg', '--font-mono', '--font-prose', '--font-ui', '--shadow-card']

export function getTheme(id: string | null | undefined): Theme {
  return THEMES.find((t) => t.id === id) ?? DEFAULT_THEME
}

export function themeStyle(theme: Theme): ThemeStyle {
  return theme.style === 'soft' ? 'soft' : 'sharp'
}

/** Apply a theme to <html>: `data-theme`, `data-style`, `color-scheme`, and every token as an inline custom
 *  property. Synchronous and cheap (~30 setProperty calls) — it runs on load and on every change.
 *  An unknown id (a stale setting) falls back to the default rather than leaving a half-theme. */
export function applyTheme(id: string | null | undefined): Theme {
  const theme = getTheme(id)
  const root = document.documentElement
  root.dataset.theme = theme.id
  root.dataset.style = themeStyle(theme)
  root.style.colorScheme = theme.dark ? 'dark' : 'light'
  for (const [name, value] of Object.entries(theme.tokens)) root.style.setProperty(name, value)
  return theme
}
