import { createContext, useContext, useMemo, useRef, useState, type CSSProperties, type ReactNode } from 'react'
import ReactMarkdown, { type Components } from 'react-markdown'
import remarkGfm from 'remark-gfm'
import { rehypeFileRefs } from '../lib/fileRefs'
import { highlightHtml, useGrammar } from '../lib/highlight'

// Renders the employee's markdown (code fences, lists, tables, bold). Direction B (16/10): prose in
// the reading face (`prose-face`, --font-prose), code in mono — inline code in accent-2, blocks on
// the rail. Headings carry a size hierarchy and no hash marks; tables are framed; file:line
// references are faint (lib/fileRefs). Colours are inline token styles, not prose-* utilities, so
// they win over the typography plugin's own heading/code colours in every theme.
//
// `reading`: an answer meant to be read through (the reply, a sub-agent's report) — 15px, lines kept
// near 70 characters, and paragraphs, list items and sections given room.
const TIGHT = 'prose-p:my-1.5 prose-headings:my-2 prose-ul:my-1.5 prose-ol:my-1.5'
const ROOMY = 'md-reading prose-p:my-3 prose-headings:mt-6 prose-headings:mb-2 prose-ul:my-3 '
  + 'prose-ol:my-3 prose-li:my-1.5 prose-table:my-4'
// The typography plugin paints body text, bullets and list numbers in its own greys, which follow no
// theme (a light theme got light-grey prose, and bold read darker than the text around it). They
// follow the theme's tokens instead; bold differs by weight alone.
const THEMED = {
  '--tw-prose-invert-body': 'var(--text)',
  '--tw-prose-invert-bullets': 'var(--faint)',
  '--tw-prose-invert-counters': 'var(--faint)',
} as CSSProperties
const READING_STYLE = { ...THEMED, maxWidth: '70ch', fontSize: '15px', lineHeight: 1.7 } as CSSProperties

export function Markdown({ children, reading = false }: { children: string; reading?: boolean }) {
  return (
    <div
      className={`prose-face prose prose-invert prose-sm max-w-none prose-pre:bg-transparent prose-pre:p-0 prose-code:text-[0.85em] prose-code:before:content-none prose-code:after:content-none ${reading ? ROOMY : TIGHT}`}
      style={reading ? READING_STYLE : THEMED}
    >
      <ReactMarkdown
        remarkPlugins={[remarkGfm]}
        rehypePlugins={REHYPE}
        components={COMPONENTS}
      >
        {children}
      </ReactMarkdown>
    </div>
  )
}

// Module-level so every render hands react-markdown the same arrays/objects. Highlighting is not a
// rehype step any more: a fenced block highlights itself (BlockCode) once its language has loaded.
const REHYPE = [rehypeFileRefs]

// A size per level, so structure is visible before a word is read: h1 1.43em and h2 1.14em in the
// text colour, h3 at body size in purple. Em-based: a heading in a smaller note scales with it.
const HEADING_STYLES = {
  1: { color: 'var(--text)', fontWeight: 600, fontSize: '1.43em', lineHeight: 1.35, textWrap: 'balance' },
  2: { color: 'var(--text)', fontWeight: 600, fontSize: '1.14em', lineHeight: 1.35, textWrap: 'balance' },
  3: { color: 'var(--purple)', fontWeight: 600, fontSize: '1em', lineHeight: 1.35, textWrap: 'balance' },
} as const
const STRONG_STYLE = { color: 'var(--text)', fontWeight: 600 } as const

function heading(level: 1 | 2 | 3) {
  const Tag = `h${level}` as const
  return function Heading({ children }: { children?: ReactNode }) {
    return <Tag style={HEADING_STYLES[level]}>{children}</Tag>
  }
}

// A table you can read across: the header row on the panel, a hairline under every cell. The
// plugin's own table rules are faint greys that follow no theme.
const CELL = { padding: '0.4em 0.9em', borderBottom: '1px solid var(--border)', textAlign: 'left' } as const
const TH_STYLE = { ...CELL, background: 'var(--panel)', color: 'var(--text)', fontWeight: 600 } as const
function Th({ children, style }: { children?: ReactNode; style?: CSSProperties }) {
  return <th style={{ ...TH_STYLE, ...(style?.textAlign ? { textAlign: style.textAlign } : {}) }}>{children}</th>
}
function Td({ children, style }: { children?: ReactNode; style?: CSSProperties }) {
  return <td style={{ ...CELL, ...(style?.textAlign ? { textAlign: style.textAlign } : {}) }}>{children}</td>
}

// Bold is emphasis, not a shout: the typography plugin paints it near-white, and a reply that bolds
// a phrase in every sentence then reads as all shouting.
function Strong({ children }: { children?: ReactNode }) {
  return <strong style={STRONG_STYLE}>{children}</strong>
}

// Whether a <code> sits in a fenced block: the block's <pre> (CodeBlock) says so. Inline code is
// painted accent-2; a block keeps its highlighter's colours.
const InBlock = createContext(false)

function Code({ className, children }: { className?: string; children?: ReactNode }) {
  const inBlock = useContext(InBlock)
  return inBlock
    ? <BlockCode className={className}>{children}</BlockCode>
    : <code className={className} style={{ color: 'var(--accent-2)' }}>{children}</code>
}

// A fenced block's code. Its language's grammar loads on demand (lib/highlight): until it has, the
// block is its plain monospaced text, at once; when it arrives, THIS element re-renders with the
// highlighted spans — same element, same text, same box, so nothing around it moves, and no other
// block or row re-renders. A language Glyph has no grammar for stays plain. `hljs` is on the element
// from the first paint (as rehype-highlight put it on every block with a language), so the theme's
// block padding does not jump in when the colours do.
function BlockCode({ className, children }: { className?: string; children?: ReactNode }) {
  const lang = /(?:^|\s)language-(\S+)/.exec(className ?? '')?.[1] ?? null
  const ready = useGrammar(lang)
  const html = useMemo(
    () => (ready && lang && typeof children === 'string' ? highlightHtml(lang, children) : null),
    [ready, lang, children],
  )
  const cls = lang ? `hljs ${className}` : className
  return html != null
    ? <code className={cls} dangerouslySetInnerHTML={{ __html: html }} />
    : <code className={cls}>{children}</code>
}

const COMPONENTS: Components = {
  pre: CodeBlock, a: Anchor, code: Code,
  h1: heading(1), h2: heading(2), h3: heading(3), strong: Strong,
  ol: OrderedList, th: Th, td: Td,
}

// The typography plugin's fixed 22px indent was narrower than "1. " in mono, so the reply's
// `overflow-hidden` cut a number's first stroke off. The indent is as wide as the widest number this
// list reaches, in the font's own characters ("12. " is 4ch) — right in the reading face too.
function OrderedList({ start, children, node }: {
  start?: number; children?: ReactNode
  node?: { children?: { type: string; tagName?: string }[] }
}) {
  const items = node?.children?.filter((c) => c.type === 'element' && c.tagName === 'li').length ?? 0
  const last = (start ?? 1) + Math.max(items, 1) - 1
  const marker = String(last).length + 2
  return <ol start={start} style={{ paddingInlineStart: `calc(${marker}ch + 2px)` }}>{children}</ol>
}

// Links open in the user's real browser (a new window/tab), never in-app. In Electron
// target="_blank" is routed to the OS browser by the main process; in a plain browser
// it opens a new tab. rel guards against the opened page accessing window.opener.
function Anchor({ href, children }: { href?: string; children?: ReactNode }) {
  return (
    <a href={href} target="_blank" rel="noreferrer noopener">
      {children}
    </a>
  )
}

// Code block with a hover "copy" button.
function CodeBlock({ children }: { children?: ReactNode }) {
  const ref = useRef<HTMLPreElement>(null)
  const [copied, setCopied] = useState(false)

  const copy = () => {
    const text = ref.current?.innerText ?? ''
    navigator.clipboard?.writeText(text)
    setCopied(true)
    setTimeout(() => setCopied(false), 1200)
  }

  return (
    <div className="relative group not-prose my-2">
      <button
        onClick={copy}
        className="absolute right-2 top-2 opacity-0 group-hover:opacity-100 text-[10px] bg-[var(--rail)] hover:bg-[var(--accent-soft)] rounded px-1.5 py-0.5 text-[var(--muted)]"
      >
        {copied ? 'kopieret' : 'kopiér'}
      </button>
      <pre ref={ref} className="bg-[var(--rail)] border border-[var(--border)] rounded p-3 overflow-x-auto text-[0.85em]">
        <InBlock.Provider value={true}>{children}</InBlock.Provider>
      </pre>
    </div>
  )
}
