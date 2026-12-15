import { useLayoutEffect } from 'react'
import { useSettings } from '../store/settings'
import { applyTheme, getTheme, themeStyle, type Theme } from './index'

/** Where the last applied theme id is cached, so a reload can apply it before the first paint
 *  (main.tsx reads this synchronously, before React mounts). Settings is the one source of truth;
 *  this is only a same-device guess that avoids a Tokyo Night flash while Settings loads. */
export const THEME_CACHE_KEY = 'glyph-ui-theme'

export function cachedThemeId(): string | null {
  try {
    return localStorage.getItem(THEME_CACHE_KEY)
  } catch {
    return null          // private mode / blocked storage — main.tsx falls back to the default
  }
}

/** The resolved theme — id, light/dark and every token — for index.html's <head> script, which
 *  writes it onto <html> before the first paint. The id alone needs the theme registry, which only
 *  exists once the bundle has loaded; by then a light theme has already flashed Tokyo Night. */
export const THEME_TOKENS_CACHE_KEY = 'glyph-ui-theme-tokens'

function cacheTheme(theme: Theme): void {
  try {
    localStorage.setItem(THEME_CACHE_KEY, theme.id)
    localStorage.setItem(THEME_TOKENS_CACHE_KEY, JSON.stringify({ id: theme.id, dark: theme.dark, style: themeStyle(theme), tokens: theme.tokens }))
  } catch {
    /* best-effort only */
  }
}

/** Applies Settings' theme choice (`ui_theme`) to <html> on load and on every change — the live
 *  preview a swatch click gets for free because this is mounted once, high in the tree, and reads
 *  the same store `setField('ui_theme', …)` writes to. Mount beside `useMotion()`.
 *
 *  While Settings has not loaded yet, `choice` is `undefined` (the store's initial state names no
 *  fields it does not need a placeholder for — see `useSettings`'s default `settings`). Doing
 *  nothing in that window is deliberate: main.tsx already applied the cached (or default) theme
 *  synchronously before this ever mounts, and re-applying the default here would flash the screen
 *  back to Tokyo Night for the moment before the real settings arrive. */
export function useAppliedTheme(): Theme {
  const choice = useSettings((s) => s.settings.ui_theme)
  useLayoutEffect(() => {
    if (choice === undefined) return
    cacheTheme(applyTheme(choice))
  }, [choice])
  return getTheme(choice)
}
