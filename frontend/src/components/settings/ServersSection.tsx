import { useEffect } from 'react'
import { useSettings, providerKey } from '../../store/settings'
import { useRouterStatus, canModelsCoexist } from '../../store/routerStatus'
import { Button, Card, INPUT, Pill } from '../ui'
import { Icon } from '../Icon'
import { RouterNodesPanel } from '../RouterNodesPanel'
import { serverRows, splitRef } from '../../lib/modelServers'
import { effortLevelsFor } from '../../lib/effort'
import { effortsForModel, useChatModels } from '../../lib/sessionModel'
import { Field, KeyInput, ModelPicker, OtherServerPicker, ParallelField, ProviderSelect, type PickerGroup } from './parts'
import { SectionSave } from './SectionSave'
import { sectionById } from './sections'

/** Where the models run, and which model does which job: the servers, the main model, the roles
 *  and the categories. Saved together, with the server list. */
export function ServersSection() {
  const {
    settings,
    presets,
    models: fetchedModels,
    modelsFor,
    testResult,
    setField,
    testConnection,
    addCategory,
    updateCategory,
    removeCategory,
    serverModels,
    addServer,
    updateServer,
    removeServer,
    refreshServer,
  } = useSettings()

  const routerByServer = useRouterStatus((s) => s.byServer)
  const chatListing = useChatModels((s) => s.listing)
  useEffect(() => { void useChatModels.getState().load() }, [])

  // Only the list the CURRENT provider gave. A list from before the base URL or key changed is not
  // offered at all — picking from it is how a save ends in "not available on this provider".
  const models = modelsFor === providerKey(settings) ? fetchedModels : []

  // The servers, primary first. Each one's list is shown only while it is the list for the address
  // and key on screen, exactly as the primary's is.
  const servers = serverRows(settings)
  const serverIdsKey = servers.map((s) => s.id).join(',')
  useEffect(() => {
    if (!serverIdsKey) return
    void useRouterStatus.getState().fetchAll(serverIdsKey.split(','))
  }, [serverIdsKey])
  const groups: PickerGroup[] = servers.map((r, i) => {
    const listed = (serverModels ?? {})[r.id]
    return {
      id: r.id,
      name: r.name || (i === 0 ? 'Primary' : r.id),
      primary: i === 0,
      models: i === 0 ? models : listed && listed.for === providerKey(r) ? listed.models : [],
    }
  })
  // The main model's own server, decided as the backend decides it (model_servers.resolve): the
  // server it names, else the first whose list has it, else the primary.
  const [mainSid, mainPlain] = splitRef(settings.model)
  const mainServerId =
    (mainSid && groups.some((g) => g.id === mainSid) && mainSid)
    || groups.find((g) => g.models.includes(mainPlain))?.id
    || groups[0].id
  const otherGroups = groups.filter((g) => g.id !== mainServerId)
  const roleOnOtherServer = !!settings.single_model && otherGroups.length > 0

  // Check if Main + Execution are two different models on the same Slipstream router that cannot
  // run simultaneously (e.g. a 2-node model paired with another model).
  const [execSid, execPlain] = splitRef(settings.execution_model || '')
  const execServerId =
    (execSid && groups.some((g) => g.id === execSid) && execSid)
    || (execPlain ? groups.find((g) => g.models.includes(execPlain))?.id : undefined)
    || groups[0].id
  const execCoexist =
    !settings.single_model && mainPlain && execPlain && mainPlain !== execPlain && mainServerId === execServerId
      ? canModelsCoexist(routerByServer[mainServerId], mainPlain, execPlain)
      : null

  const applyPreset = (id: string) => {
    const preset = presets.find((p) => p.id === id)
    if (preset && preset.base_url) setField('base_url', preset.base_url)
  }

  return (
    <>
      <section className="space-y-4" aria-labelledby="settings-servers">
        <h3 id="settings-servers" className="eyebrow">Servers</h3>
        <p className="text-xs text-[var(--faint)]">
          Any OpenAI-compatible server (LM Studio, Ollama, vLLM, …). The first is the primary; add
          more to run some roles on another machine. Each server sets its own window, cache and
          sampling — Glyph reads the window it reports.
        </p>

        {/* The primary: today's connection, presets and all. Its address and key ARE base_url /
            api_key, which every older client reads and writes. */}
        <Card className="p-3 space-y-3">
          <div className="flex items-center gap-2">
            <span data-primary-badge className="eyebrow shrink-0">Primary</span>
            <input
              aria-label="Server name"
              className={`${INPUT} flex-1 min-w-0 px-2 py-1 text-xs`}
              value={servers[0].name}
              placeholder="Primary"
              onChange={(e) => updateServer(0, 'name', e.target.value)}
            />
          </div>

          <Field label="Provider">
            <ProviderSelect presets={presets} onPick={(p) => applyPreset(p.id)} />
          </Field>

          <Field label="Base URL (OpenAI-compatible /v1)">
            <input
              className={`${INPUT} w-full px-2 py-1.5`}
              value={settings.base_url}
              placeholder="http://localhost:1234/v1"
              onChange={(e) => setField('base_url', e.target.value)}
            />
          </Field>

          <Field label="API key (optional — local servers ignore it)">
            <KeyInput
              value={settings.api_key}
              isSet={!!settings.api_key_set}
              placeholder=""
              onChange={(v) => setField('api_key', v)}
              onRemove={() => { setField('api_key', ''); setField('api_key_set', false) }}
            />
          </Field>

          <ParallelField value={servers[0].parallel} onChange={(n) => updateServer(0, 'parallel', n)} />

          <div className="flex flex-wrap gap-2 items-center">
            <button className="g-press bg-transparent border border-[var(--border-soft)] text-[var(--text)] hover:border-[var(--accent)] hover:text-[var(--accent)] px-3 py-2 min-h-[44px] md:min-h-0 md:py-1.5" onClick={() => testConnection()}>
              Test connection
            </button>
            {testResult && (
              <span className={`self-center text-xs ${testResult.ok ? 'text-[var(--accent)]' : 'text-[var(--danger)]'}`}>
                {testResult.ok ? '✓' : '✗'} {testResult.msg}
              </span>
            )}
          </div>

          {routerByServer[servers[0].id]?.supported && (
            <div className="pt-2 border-t border-[var(--border)]">
              <RouterNodesPanel serverId={servers[0].id} compact />
            </div>
          )}
        </Card>

        {servers.slice(1).map((server, j) => {
          const i = j + 1
          const listed = (serverModels ?? {})[server.id]
          const current = listed && listed.for === providerKey(server) ? listed : null
          return (
            <Card key={server.ui_key ?? server.id} className="p-3 space-y-3">
              <div className="flex items-center gap-2">
                <input
                  aria-label="Server name"
                  className={`${INPUT} flex-1 min-w-0 px-2 py-1 text-xs`}
                  value={server.name}
                  placeholder="Name, e.g. Mac Studio"
                  onChange={(e) => updateServer(i, 'name', e.target.value)}
                />
                <Button variant="ghost" aria-label={`Remove server ${server.name || server.id}`}
                        onClick={() => removeServer(i)}>
                  <Icon name="delete" size={13} />
                </Button>
              </div>
              <Field label="Provider">
                <ProviderSelect presets={presets} onPick={(p) => {
                  // The same known local servers as the primary: fill the address, and name an
                  // unnamed server after its provider. The host is the part the person edits.
                  if (!p.base_url) return
                  updateServer(i, 'base_url', p.base_url)
                  if (!server.name.trim()) updateServer(i, 'name', p.name)
                }} />
              </Field>
              <Field label="Address (OpenAI-compatible /v1)">
                <input
                  className={`${INPUT} w-full px-2 py-1.5`}
                  value={server.base_url}
                  placeholder="http://192.168.1.20:8000/v1"
                  onChange={(e) => updateServer(i, 'base_url', e.target.value)}
                />
              </Field>
              <Field label="API key (optional)">
                <KeyInput
                  value={server.api_key}
                  isSet={!!server.api_key_set}
                  placeholder=""
                  onChange={(v) => updateServer(i, 'api_key', v)}
                  onRemove={() => { updateServer(i, 'api_key', ''); updateServer(i, 'api_key_set', false) }}
                />
              </Field>
              <ParallelField value={server.parallel} onChange={(n) => updateServer(i, 'parallel', n)} />
              <div className="flex flex-wrap gap-2 items-center">
                <Button variant="subtle" disabled={!server.base_url} onClick={() => refreshServer(server.id)}>
                  List models
                </Button>
                {current && (
                  <span className={`text-xs ${current.ok ? 'text-[var(--accent)]' : 'text-[var(--danger)]'}`}>
                    {current.ok ? '✓' : '✗'} {current.msg}
                  </span>
                )}
              </div>
              {routerByServer[server.id]?.supported && (
                <div className="pt-2 border-t border-[var(--border)]">
                  <RouterNodesPanel serverId={server.id} compact />
                </div>
              )}
            </Card>
          )
        })}

        <div>
          <Button variant="subtle" onClick={() => addServer()}>＋ Add server</Button>
        </div>
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-main-model">
        <h3 id="settings-main-model" className="eyebrow">Main model</h3>
        <Field label="Model">
          <ModelPicker
            value={settings.model}
            onChange={(v) => setField('model', v)}
            groups={groups}
            emptyLabel="Select a model…"
            emptyDisabled
            placeholder="e.g. qwen2.5-coder:14b — or press 'Test connection' for a list"
            className={`${INPUT} w-full px-2 py-1.5`}
          />
        </Field>
        {/* What is in force for the main model: what its server reports, and a ceiling learned from
            a rejection. Shown, never set — the server decides its window. */}
        {(settings.loaded_context ?? 0) > 0 && (
          <p className="text-xs text-[var(--muted)]">
            Your server reports this model is loaded with{' '}
            {(settings.loaded_context ?? 0).toLocaleString()} tokens.
          </p>
        )}
        {(settings.learned_context ?? 0) > 0 && (
          <p className="text-xs text-[var(--warn)]">
            Glyph is capping runs at {(settings.learned_context ?? 0).toLocaleString()} tokens because
            this provider once refused a prompt and named that window. It retires once the server is
            seen running a different window.
          </p>
        )}
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-roles">
        <h3 id="settings-roles" className="eyebrow">Roles</h3>
        <label className="flex items-center gap-2 text-xs text-[var(--muted)] mb-2">
          <input
            type="checkbox"
            className="w-4 h-4"
            checked={!!settings.single_model}
            onChange={(e) => setField('single_model', e.target.checked)}
          />
          Use one model for everything
        </label>
        {settings.single_model && (
          <p className="text-[10px] text-[var(--faint)] mb-2">
            Every role runs the main model — ideal when running a single local model.
          </p>
        )}
        {settings.single_model && (
          <p className="text-[10px] text-[var(--faint)] mb-2">
            One model on the main server; a role can still use a model on another server.
          </p>
        )}
        <p className="text-xs text-[var(--faint)]">
          Assign a model to each role. Roles marked "(inherit main)" fall back to the main model when left empty.
        </p>

        {/* Size legend */}
        <p className="text-[10px] text-[var(--faint)]">
          🐢 Large ≥ ~30B · 🟡 Medium ~13–32B · 🐇 Small ~7–13B · 🌱 Mini ≤ ~4B
        </p>

        <div className="space-y-3">
          {(
            [
              { role: 'Decomposition', roleKey: 'decomposition', desc: 'Breaks large tasks into subtasks',          badge: '🐢 Large',  field: 'decomposition_model', inherit: true  },
              { role: 'Verification',  roleKey: 'verification',  desc: 'Checks results before reporting done',      badge: '🟡 Medium', field: 'verification_model',  inherit: true  },
              { role: 'Execution',     roleKey: 'execution',     desc: 'Runs delegated leaf subtasks',              badge: '🐇 Small',  field: 'execution_model',     inherit: true  },
              { role: 'Utility',       roleKey: 'utility',       desc: 'Reflection, compression, title generation', badge: '🌱 Mini',   field: 'utility_model',       inherit: false },
              { role: 'Escalation',    roleKey: 'escalation',    desc: 'Handles stuck or ambiguous situations',     badge: '🐢 Large',  field: 'escalation_model',    inherit: true  },
            ] as const
          ).map(({ role, roleKey, desc, badge, field, inherit }) => {
            const currentVal = (settings[field] ?? '') as string
            const roleEfforts = settings.role_reasoning_effort ?? {}
            const effortVal =
              roleEfforts[roleKey] ??
              (roleKey === 'execution' ? (settings.worker_reasoning_effort ?? '') : '')
            const roleEffortOptions = effortLevelsFor(
              effortsForModel(chatListing, currentVal || settings.model),
              effortVal,
            )
            const setRoleEffort = (val: string) => {
              const next = { ...roleEfforts }
              if (val) next[roleKey] = val
              else delete next[roleKey]
              setField('role_reasoning_effort', next)
              if (roleKey === 'execution') {
                setField('worker_reasoning_effort', val)
              }
            }
            return (
              <div key={field} data-role-field={field} className="border border-[var(--border)] bg-[var(--panel)] px-3 py-2 space-y-1.5">
                <div className="flex items-center gap-2 flex-wrap">
                  <span className="text-xs font-medium text-[var(--text)]">{role}</span>
                  <Pill className="pointer-events-none cursor-default">{badge}</Pill>
                  <span className="text-[10px] text-[var(--faint)]">{desc}</span>
                </div>
                {/* One model for everything still lets a role run on ANOTHER server. */}
                {roleOnOtherServer ? (
                  <OtherServerPicker
                    value={currentVal}
                    onChange={(v) => setField(field, v)}
                    others={otherGroups}
                    mainId={mainServerId}
                    className={`${INPUT} w-full px-2 py-1.5 text-xs`}
                  />
                ) : (
                <ModelPicker
                  value={currentVal}
                  onChange={(v) => setField(field, v)}
                  groups={groups}
                  emptyLabel={inherit ? '(inherit main)' : 'Select a model…'}
                  emptyDisabled={!inherit}
                  disabled={!!settings.single_model}
                  placeholder={inherit ? '(inherit main) — or enter a model name' : 'e.g. qwen2.5:14b — press Test connection for a list'}
                  className={`${INPUT} w-full px-2 py-1.5 text-xs ${settings.single_model ? 'opacity-50' : ''}`}
                />
                )}
                {field === 'execution_model' && execCoexist === false && (
                  <p data-testid="exec-coexist-warning" className="text-[11px] text-[var(--warn)]">
                    {mainPlain} and {execPlain} cannot be loaded simultaneously on this cluster — calls will swap between them.
                  </p>
                )}
                <div className="flex items-center justify-between gap-2 pt-0.5">
                  <label htmlFor={`role-reasoning-${roleKey}`} className="text-[11px] text-[var(--muted)]">
                    Reasoning
                  </label>
                  <select
                    id={`role-reasoning-${roleKey}`}
                    data-testid={`role-reasoning-${roleKey}`}
                    value={effortVal}
                    onChange={(e) => setRoleEffort(e.target.value)}
                    className={`${INPUT} px-2 py-1 text-xs`}
                  >
                    <option value="">{roleKey === 'utility' ? '(default: off)' : '(inherit orchestrator)'}</option>
                    {roleEffortOptions.map((l) => (
                      <option key={l} value={l}>{l}</option>
                    ))}
                  </select>
                </div>
              </div>
            )
          })}
        </div>
      </section>

      <section className="space-y-4 pt-6" aria-labelledby="settings-categories">
        <h3 id="settings-categories" className="eyebrow">Categories</h3>
        <div>
          <div className="flex items-center justify-between mb-1">
            <span className="block text-xs text-[var(--muted)]">
              Model categories (choose one per session in the conversation header, or with /category &lt;name&gt;)
            </span>
            <button className="g-press text-xs text-[var(--accent)] hover:underline" onClick={addCategory}>
              ＋ category
            </button>
          </div>
          {settings.categories.length === 0 && (
            <p className="text-xs text-[var(--faint)]">No categories yet — e.g. "code" → large model.</p>
          )}
          <div className="space-y-1">
            {settings.categories.map((c, i) => (
              <div key={i} className="flex flex-wrap gap-2 items-center">
                <input
                  className={`${INPUT} w-32 px-2 py-1 text-xs`}
                  placeholder="name (code)"
                  value={c.name}
                  onChange={(e) => updateCategory(i, 'name', e.target.value)}
                />
                <span className="text-[var(--faint)]">→</span>
                <div className="flex-1 min-w-0">
                  <ModelPicker
                    value={c.model}
                    onChange={(v) => updateCategory(i, 'model', v)}
                    groups={groups}
                    emptyLabel="select model…"
                    emptyDisabled
                    placeholder="model — press 'Test connection' for a list"
                    className={`${INPUT} w-full px-2 py-1 text-xs`}
                  />
                </div>
                <button className="g-press text-[var(--danger)]" onClick={() => removeCategory(i)}>
                  <Icon name="delete" size={13} />
                </button>
              </div>
            ))}
          </div>
        </div>

        <label className={`flex items-center gap-2 text-sm min-h-[44px] md:min-h-0 ${settings.single_model ? 'opacity-50' : ''}`}>
          <input
            type="checkbox"
            className="w-5 h-5 md:w-4 md:h-4 shrink-0"
            checked={settings.model_routing}
            disabled={!!settings.single_model}
            onChange={(e) => setField('model_routing', e.target.checked)}
          />
          Switch model automatically by category — disable to always use the main model
        </label>
      </section>

      <SectionSave section={sectionById('servers')} note="takes effect on the next task" />
    </>
  )
}
