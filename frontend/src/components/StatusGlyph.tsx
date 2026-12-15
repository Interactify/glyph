/**
 * A row's leading status character (lib/status STATUS_GLYPH / QUEUED_GLYPH): an image with its word,
 * so a screen reader hears "failed" and a button that holds it is named by it.
 */
export function StatusGlyph({ mark, title, className = '' }: {
  mark: { glyph: string; label: string; cls: string }; title?: string; className?: string
}) {
  return (
    <span data-status-glyph="" role="img" aria-label={mark.label} title={title}
          className={`shrink-0 ${mark.cls} ${className}`}>
      {mark.glyph}
    </span>
  )
}
