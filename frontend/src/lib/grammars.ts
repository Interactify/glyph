import type { LanguageFn } from 'highlight.js'

// Which grammars Glyph can highlight, and which fence names load which (redesign A3). This module is a
// chunk of its own, fetched by lib/highlight the first time a code block appears: its 37 lines of
// import() and ~90 aliases would otherwise sit in the entry, and the first screen needs none of them.
//
// The map is static on purpose: Vite can only split what it can see, so every `import()` is spelled
// out. A language that is not in it (or whose chunk fails to load) stays plain monospaced text.
//
// It is lowlight's whole former "common" set (37 grammars) — what rehype-highlight highlighted before
// A3 — each its own chunk, so every language that was highlighted before stays highlighted.
export const LOADERS: Record<string, () => Promise<{ default: LanguageFn }>> = {
  arduino: () => import('highlight.js/lib/languages/arduino'),
  bash: () => import('highlight.js/lib/languages/bash'),
  c: () => import('highlight.js/lib/languages/c'),
  cpp: () => import('highlight.js/lib/languages/cpp'),
  csharp: () => import('highlight.js/lib/languages/csharp'),
  css: () => import('highlight.js/lib/languages/css'),
  diff: () => import('highlight.js/lib/languages/diff'),
  go: () => import('highlight.js/lib/languages/go'),
  graphql: () => import('highlight.js/lib/languages/graphql'),
  ini: () => import('highlight.js/lib/languages/ini'),
  java: () => import('highlight.js/lib/languages/java'),
  javascript: () => import('highlight.js/lib/languages/javascript'),
  json: () => import('highlight.js/lib/languages/json'),
  kotlin: () => import('highlight.js/lib/languages/kotlin'),
  less: () => import('highlight.js/lib/languages/less'),
  lua: () => import('highlight.js/lib/languages/lua'),
  makefile: () => import('highlight.js/lib/languages/makefile'),
  markdown: () => import('highlight.js/lib/languages/markdown'),
  objectivec: () => import('highlight.js/lib/languages/objectivec'),
  perl: () => import('highlight.js/lib/languages/perl'),
  php: () => import('highlight.js/lib/languages/php'),
  'php-template': () => import('highlight.js/lib/languages/php-template'),
  plaintext: () => import('highlight.js/lib/languages/plaintext'),
  python: () => import('highlight.js/lib/languages/python'),
  'python-repl': () => import('highlight.js/lib/languages/python-repl'),
  r: () => import('highlight.js/lib/languages/r'),
  ruby: () => import('highlight.js/lib/languages/ruby'),
  rust: () => import('highlight.js/lib/languages/rust'),
  scss: () => import('highlight.js/lib/languages/scss'),
  shell: () => import('highlight.js/lib/languages/shell'),
  sql: () => import('highlight.js/lib/languages/sql'),
  swift: () => import('highlight.js/lib/languages/swift'),
  typescript: () => import('highlight.js/lib/languages/typescript'),
  vbnet: () => import('highlight.js/lib/languages/vbnet'),
  wasm: () => import('highlight.js/lib/languages/wasm'),
  xml: () => import('highlight.js/lib/languages/xml'),
  yaml: () => import('highlight.js/lib/languages/yaml'),
}

/** The grammars Glyph can highlight, by highlight.js name. */
export const GRAMMARS: readonly string[] = Object.keys(LOADERS)

// The fence names people write, mapped to the grammar that owns them — highlight.js only learns a
// grammar's aliases once it is registered, which is too late to know which chunk to fetch. These are
// exactly the aliases each grammar declares (src/lib/highlight.test.ts holds them to it).
const ALIASES: Record<string, string> = {
  ino: 'arduino',
  sh: 'bash', zsh: 'bash',
  h: 'c',
  cc: 'cpp', 'c++': 'cpp', 'h++': 'cpp', hpp: 'cpp', hh: 'cpp', hxx: 'cpp', cxx: 'cpp',
  cs: 'csharp', 'c#': 'csharp',
  patch: 'diff',
  golang: 'go',
  gql: 'graphql',
  toml: 'ini',
  jsp: 'java',
  js: 'javascript', jsx: 'javascript', mjs: 'javascript', cjs: 'javascript',
  jsonc: 'json',
  kt: 'kotlin', kts: 'kotlin',
  pluto: 'lua',
  mk: 'makefile', mak: 'makefile', make: 'makefile',
  md: 'markdown', mkdown: 'markdown', mkd: 'markdown',
  mm: 'objectivec', objc: 'objectivec', 'obj-c': 'objectivec', 'obj-c++': 'objectivec', 'objective-c++': 'objectivec',
  pl: 'perl', pm: 'perl',
  text: 'plaintext', txt: 'plaintext',
  py: 'python', gyp: 'python', ipython: 'python',
  pycon: 'python-repl',
  rb: 'ruby', gemspec: 'ruby', podspec: 'ruby', thor: 'ruby', irb: 'ruby',
  rs: 'rust',
  console: 'shell', shellsession: 'shell',
  ts: 'typescript', tsx: 'typescript', mts: 'typescript', cts: 'typescript',
  vb: 'vbnet',
  html: 'xml', xhtml: 'xml', rss: 'xml', atom: 'xml', xjb: 'xml', xsd: 'xml', xsl: 'xml', plist: 'xml', wsf: 'xml', svg: 'xml',
  yml: 'yaml',
}

/** The grammar a fence's language name loads, or null when Glyph has none (it stays plain). */
export function grammarFor(lang: string | null | undefined): string | null {
  if (!lang) return null
  const key = lang.toLowerCase()
  if (key in LOADERS) return key
  return ALIASES[key] ?? null
}
