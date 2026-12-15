import { useSearch } from '../store/search'
import { EmptyState } from './EmptyState'
import { Button, INPUT, PanelHeader, ROW } from './ui'

export function SearchPanel({ onOpen }: { onOpen: (projectId: string, sessionId: string) => void }) {
  const { query, results, setQuery, run } = useSearch()

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Search across sessions" />
      <div className="p-4 space-y-3">
        <div className="flex gap-2">
          <label className={`${INPUT} flex-1 flex items-center gap-2 px-3 focus-within:border-[var(--accent)]`}>
            <span aria-hidden="true" className="text-[var(--accent)]">›</span>
            <input
              autoFocus
              className="flex-1 bg-transparent py-2 text-[13px] outline-none placeholder:text-[var(--faint)]"
              placeholder="Search all conversations…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => e.key === 'Enter' && run()}
            />
          </label>
          <Button size="md" onClick={() => run()}>Search</Button>
        </div>

        {results.length === 0 && query && (
          <EmptyState title="No results" hint="Try different keywords or a shorter query." />
        )}
        {results.length === 0 && !query && (
          <EmptyState title="Search all your conversations"
            hint="Find a previous task, answer, or command across all sessions." />
        )}
        <ul className="space-y-1">
          {results.map((r, i) => (
            <li
              key={`${r.session_id}-${i}`}
              className={`${ROW} px-3 py-2 cursor-pointer`}
              onClick={() => onOpen(r.project_id, r.session_id)}
            >
              <div className="text-[13px] text-[var(--accent-2)]">{r.title}</div>
              <div className="text-xs text-[var(--faint)] truncate">{r.snippet}</div>
            </li>
          ))}
        </ul>
      </div>
    </main>
  )
}
