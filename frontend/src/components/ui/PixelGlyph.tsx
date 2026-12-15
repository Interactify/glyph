// A small static pixel mark — the wordmark's five-square X, in quiet tokens. It stands where an
// empty panel used to put a round icon badge: the same "nothing here" signal in the same pixel
// language as the rest of the shell. Static on purpose: an idle screen is calm (spec §2, principle 3).
export function PixelGlyph({ size = 18, className = '' }: { size?: number; className?: string }) {
  return (
    <svg data-pixel-glyph="" aria-hidden="true" width={size} height={size} viewBox="0 0 6 6"
         shapeRendering="crispEdges" className={`shrink-0 ${className}`}>
      <rect x="0" y="0" width="2" height="2" fill="var(--border-soft)" />
      <rect x="4" y="0" width="2" height="2" fill="var(--faint)" />
      <rect x="2" y="2" width="2" height="2" fill="var(--accent)" />
      <rect x="0" y="4" width="2" height="2" fill="var(--faint)" />
      <rect x="4" y="4" width="2" height="2" fill="var(--border-soft)" />
    </svg>
  )
}
