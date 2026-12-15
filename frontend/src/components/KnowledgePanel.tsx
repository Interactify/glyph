import { useEffect, useState } from 'react'
import { useKnowledge, type ApiSkill } from '../store/knowledge'
import type { ToolInfo } from '../lib/api'
import { Icon } from './Icon'
import { RowMenu, type RowAction } from './RowMenu'
import { Button, CARD_ROW, INPUT, PanelHeader, ROW, SectionHeader, Textarea } from './ui'

export function KnowledgePanel({
  projectId,
  embedded = false,
  tiers = ['global', 'project'],
}: {
  projectId: string | null
  embedded?: boolean                              // true inside the Project hub: just the tier sections
  tiers?: readonly ('global' | 'project')[]       // which tiers to show (hub passes ['project'])
}) {
  const {
    skills,
    archived,
    memory,
    tools,
    load,
    refresh,
    removeSkill,
    removeMemory,
    saveSkill,
    editMemory,
    setToolEnabled,
    setSkillEnabled,
    restoreSkill,
  } = useKnowledge()

  useEffect(() => {
    if (projectId) load(projectId)
  }, [projectId, load])

  // Built-in skills have tier === "builtin" (not global/project), so they live in
  // their own section rather than inside the per-tier loop.
  const builtinSkills = skills.filter((s) => s.source === 'builtin')
  const learnedByTier = (t: string) =>
    skills.filter((s) => s.tier === t && s.source !== 'builtin')

  const tierSections = tiers.map((tier) => (
    <section key={tier}>
      <SectionHeader as="h2" className="mb-2">{tier === 'global' ? 'Global' : 'Project'}</SectionHeader>

      <div className="text-[11px] text-[var(--faint)] mb-1">Learned skills</div>
      {learnedByTier(tier).length === 0 && (
        <div className="text-[var(--faint)] text-xs mb-2">No skills yet.</div>
      )}
      <div className="space-y-1 mb-3">
        {learnedByTier(tier).map((s) => (
          <SkillCard
            key={s.name}
            skill={s}
            onToggle={(en) => setSkillEnabled(s.name, en)}
            onDelete={() => removeSkill(s.name, tier)}
            onSave={(desc, body) => saveSkill({ ...s, description: desc, body })}
          />
        ))}
      </div>

      <div className="text-[11px] text-[var(--faint)] mb-1">Memory</div>
      {memory[tier].length === 0 && (
        <div className="text-[var(--faint)] text-xs">No facts yet.</div>
      )}
      <ul className="space-y-1">
        {memory[tier].map((fact) => (
          <FactRow
            key={fact}
            fact={fact}
            onEdit={(nf) => editMemory(fact, nf, tier)}
            onDelete={() => removeMemory(fact, tier)}
          />
        ))}
      </ul>
    </section>
  ))

  // Inside the Project hub: only the tier sections, no page chrome / builtin / tools / archive.
  if (embedded) return <div className="space-y-6">{tierSections}</div>

  return (
    <main className="flex-1 flex flex-col bg-[var(--bg)] text-[var(--text)] min-w-0 overflow-y-auto">
      <PanelHeader title="Skills &amp; memory">
        <Button variant="ghost" onClick={() => refresh()}><Icon name="refresh" size={12} /> refresh</Button>
      </PanelHeader>

      <div className="p-4 space-y-6">
        <section>
          <SectionHeader as="h2" className="mb-2">Built-in skills</SectionHeader>
          {builtinSkills.length === 0 && (
            <div className="text-[var(--faint)] text-xs mb-2">No built-in skills.</div>
          )}
          <div className="space-y-1">
            {builtinSkills.map((s) => (
              <SkillCard
                key={s.name}
                skill={s}
                builtin
                onToggle={(en) => setSkillEnabled(s.name, en)}
                onSave={(desc, body) => saveSkill({ ...s, description: desc, body })}
              />
            ))}
          </div>
        </section>

        {tierSections}

        <section>
          <SectionHeader as="h2" className="mb-2">Tools</SectionHeader>
          {tools.length === 0 && (
            <div className="text-[var(--faint)] text-xs">No tools.</div>
          )}
          <div className="space-y-1">
            {tools.map((t) => (
              <ToolRow key={t.name} tool={t} onToggle={(en) => setToolEnabled(t.name, en)} />
            ))}
          </div>
        </section>

        <section>
          <SectionHeader as="h2" className="mb-2">Archive</SectionHeader>
          {archived.length === 0 && (
            <div className="text-[var(--faint)] text-xs mb-2">No archived skills.</div>
          )}
          <div className="space-y-1">
            {archived.map((s) => (
              <div key={`${s.tier}:${s.name}`} className={`${ROW} flex items-center gap-2 text-xs px-2 py-1.5`}>
                <span className="flex-1 truncate" title={s.description}>{s.name}</span>
                {s.last_used && <span className="sys text-[var(--faint)]">{s.last_used.slice(0, 10)}</span>}
                <Button variant="secondary" onClick={() => restoreSkill(s.name, s.tier)}>Restore</Button>
              </div>
            ))}
          </div>
        </section>
      </div>
    </main>
  )
}

function Toggle({ checked, onChange }: { checked: boolean; onChange: (v: boolean) => void }) {
  return (
    <input
      type="checkbox"
      className="shrink-0 accent-[var(--accent)] cursor-pointer"
      checked={checked}
      title={checked ? 'Disable' : 'Enable'}
      onChange={(e) => onChange(e.target.checked)}
    />
  )
}

function ToolRow({
  tool,
  onToggle,
}: {
  tool: ToolInfo
  onToggle: (enabled: boolean) => void
}) {
  return (
    <div className={`${ROW} flex items-center gap-2 text-[13px] px-2 py-1.5`}>
      <Toggle checked={tool.enabled} onChange={onToggle} />
      <span className="text-[var(--accent-2)]">{tool.name}</span>
      {tool.dangerous && (
        <span className="text-[9px] uppercase tracking-wide px-1 py-0.5 border border-[var(--danger)] text-[var(--danger)] shrink-0">
          dangerous
        </span>
      )}
      {tool.description && (
        <span className="text-[var(--faint)] truncate"> — {tool.description}</span>
      )}
    </div>
  )
}

function FactRow({
  fact,
  onEdit,
  onDelete,
}: {
  fact: string
  onEdit: (newFact: string) => void
  onDelete: () => void
}) {
  const [editing, setEditing] = useState(false)
  const [val, setVal] = useState(fact)
  if (editing) {
    const commit = () => {
      const v = val.trim()
      setEditing(false)
      if (v && v !== fact) onEdit(v)
      else setVal(fact)
    }
    return (
      <li>
        <input
          autoFocus
          aria-label="Edit fact"
          className={`${INPUT} w-full px-2 py-1 text-[13px]`}
          value={val}
          onChange={(e) => setVal(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === 'Enter') commit()
            if (e.key === 'Escape') { setEditing(false); setVal(fact) }
          }}
          onBlur={commit}
        />
      </li>
    )
  }
  return (
    <li data-fact-row="" className={`${ROW} flex items-start gap-2 text-[13px] px-2 py-1`}>
      <span className="flex-1">{fact}</span>
      {/* Editing and deleting a fact are the row's housekeeping: its menu (redesign A2 Task 5). */}
      <RowMenu label="Fact actions" actions={[
        { key: 'edit', label: 'Edit', icon: 'edit', onSelect: () => { setVal(fact); setEditing(true) } },
        { key: 'delete', label: 'Delete', icon: 'delete', danger: true, onSelect: onDelete },
      ]} />
    </li>
  )
}

function SkillCard({
  skill,
  builtin = false,
  onToggle,
  onDelete,
  onSave,
}: {
  skill: ApiSkill
  builtin?: boolean
  onToggle?: (enabled: boolean) => void
  onDelete?: () => void
  onSave: (description: string, body: string) => void
}) {
  const [open, setOpen] = useState(false)
  const [editing, setEditing] = useState(false)
  const [desc, setDesc] = useState(skill.description)
  const [body, setBody] = useState(skill.body)

  return (
    <div data-skill-row={skill.name} className={CARD_ROW}>
      <div className="flex items-start gap-2 px-2 py-1.5">
        {onToggle && (
          <input
            type="checkbox"
            className="mt-0.5 shrink-0 accent-[var(--accent)] cursor-pointer"
            checked={skill.enabled ?? true}
            title={(skill.enabled ?? true) ? 'Disable' : 'Enable'}
            onChange={(e) => onToggle(e.target.checked)}
          />
        )}
        <button className="flex-1 text-left text-[13px] flex items-center gap-1.5" onClick={() => setOpen((o) => !o)}>
          <Icon name="skills" size={13} className="text-[var(--accent)]" />
          <span className="text-[var(--accent-2)]">{skill.name}</span>
          {builtin && (
            <span className="text-[9px] uppercase tracking-wide px-1 py-0.5 border border-[var(--border-soft)] text-[var(--faint)] shrink-0">
              built-in
            </span>
          )}
          <span className="text-[var(--faint)]"> — {skill.description}</span>
        </button>
        {/* Edit and delete are the card's housekeeping: its menu (redesign A2 Task 5). */}
        <RowMenu label="Skill actions" actions={[
          { key: 'edit', label: editing ? 'Stop editing' : 'Edit', icon: 'edit',
            onSelect: () => { setEditing((e) => !e); setOpen(true) } },
          ...(onDelete ? [{ key: 'delete', label: 'Delete', icon: 'delete' as const, danger: true, onSelect: onDelete }] : []),
        ] satisfies RowAction[]} />
      </div>
      {open && !editing && (
        <pre className="px-2 pb-2 text-[11px] text-[var(--muted)] whitespace-pre-wrap">{skill.body}</pre>
      )}
      {open && editing && (
        <div className="px-2 pb-2 space-y-1">
          <input
            className={`${INPUT} w-full px-2 py-1 text-xs`}
            value={desc}
            placeholder="description"
            onChange={(e) => setDesc(e.target.value)}
          />
          <Textarea
            rows={5}
            value={body}
            onChange={(e) => setBody(e.target.value)}
          />
          <Button
            onClick={() => {
              onSave(desc, body)
              setEditing(false)
            }}
          >
            Save
          </Button>
        </div>
      )}
    </div>
  )
}
