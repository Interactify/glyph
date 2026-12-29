import { useSettings } from '../../store/settings'
import { INPUT } from '../ui'
import { MediaStatus } from '../MediaStatus'
import { VideoSettings } from '../VideoSettings'
import { ComputerSettings } from '../ComputerSettings'
import { Field, KeyInput } from './parts'
import { SectionSave } from './SectionSave'
import { sectionById } from './sections'

/** What Glyph can reach beyond the files: the browser, search, images, video, Godot, this Mac,
 *  GitHub and where cloned repos live. */
export function ToolsSection() {
  const { settings, setField, saved } = useSettings()
  return (
    <>
      <section className="space-y-3" aria-labelledby="settings-browser">
        <h3 id="settings-browser" className="eyebrow">Browser</h3>
        <label className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
          <input
            type="checkbox"
            className="w-5 h-5 md:w-4 md:h-4 shrink-0"
            checked={settings.browser_vision}
            onChange={(e) => setField('browser_vision', e.target.checked)}
          />
          Browser vision: show a page screenshot to the model (requires a vision model)
        </label>
        <label className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
          <input
            type="checkbox"
            className="w-5 h-5 md:w-4 md:h-4 shrink-0"
            checked={!!settings.stop_containers_on_quit}
            onChange={(e) => setField('stop_containers_on_quit', e.target.checked)}
          />
          <span>
            <span className="font-medium">Stop browser containers on quit</span>
            <span className="block text-xs text-[var(--faint)]">Stop Glyph's own Docker browser containers when closing Glyph (off = keep them warm for faster startup; you can always stop them in Processes).</span>
          </span>
        </label>
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-search">
        <h3 id="settings-search" className="eyebrow">Search</h3>
        <Field label="Search with — the others are tried when it does not answer">
          <select
            className={`${INPUT} w-full px-2 py-1.5 text-xs`}
            value={settings.search_provider ?? 'browser'}
            onChange={(e) => setField('search_provider', e.target.value)}
          >
            <option value="browser">Browser — a Chromium in Docker Glyph starts itself (no window here)</option>
            <option value="searxng">SearXNG</option>
            <option value="brave">Brave Search API (needs a key)</option>
          </select>
        </Field>

        <Field label="Brave API key — optional; Brave is used only when a key is set">
          <KeyInput
            value={settings.brave_api_key ?? ''}
            isSet={!!settings.brave_api_key_set}
            placeholder="(none)"
            onChange={(v) => setField('brave_api_key', v)}
            onRemove={() => { setField('brave_api_key', ''); setField('brave_api_key_set', false) }}
          />
        </Field>
        {settings.search_provider === 'brave' && !(settings.brave_api_key ?? '').trim() && (
          <p className="text-[10px] text-[var(--faint)]">Brave is chosen without a key, so search uses the browser and SearXNG until one is added.</p>
        )}

        <Field label="SearXNG URL (web search — run locally via Docker, see README)">
          <input
            className={`${INPUT} w-full px-2 py-1.5`}
            value={settings.searxng_url}
            placeholder="http://localhost:8888"
            onChange={(e) => setField('searxng_url', e.target.value)}
          />
        </Field>
      </section>

      {/* Images: made by a model server's image model, found from its own model list */}
      <section className="space-y-3 pt-6" aria-labelledby="settings-images">
        <h3 id="settings-images" className="eyebrow">Images</h3>
        <label className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
          <input
            type="checkbox"
            className="w-5 h-5 md:w-4 md:h-4 shrink-0"
            checked={!!settings.image_gen_enabled}
            onChange={(e) => setField('image_gen_enabled', e.target.checked)}
          />
          Image generation: let Glyph create images when the work needs them
        </label>

        <MediaStatus kind="image" draft={!!settings.image_gen_enabled} saved={saved} />
      </section>

      {/* Video: rendered by a model server's router, found from its own model list */}
      <section className="space-y-3 pt-6" aria-labelledby="settings-video">
        <h3 id="settings-video" className="eyebrow">Video</h3>
        <label className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
          <input
            type="checkbox"
            className="w-5 h-5 md:w-4 md:h-4 shrink-0"
            checked={!!settings.video_gen_enabled}
            onChange={(e) => setField('video_gen_enabled', e.target.checked)}
          />
          Video generation: let Glyph render short clips when the work needs them
        </label>
        <VideoSettings draft={!!settings.video_gen_enabled} saved={saved} />
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-godot">
        <h3 id="settings-godot" className="eyebrow">Godot</h3>
        <Field label="Godot backend">
          <select
            className={`${INPUT} w-full px-2 py-1.5 text-xs`}
            value={settings.godot_backend ?? 'both'}
            onChange={(e) => setField('godot_backend', e.target.value)}
          >
            <option value="both">Godot: CLI and Fennara</option>
            <option value="fennara">Godot: Fennara only (CLI exports)</option>
            <option value="cli">Godot: CLI only</option>
          </select>
        </Field>

        <label className="flex items-center gap-2 text-sm min-h-[44px] md:min-h-0">
          <input
            type="checkbox"
            className="w-5 h-5 md:w-4 md:h-4 shrink-0"
            checked={settings.godot_editor_autorestart ?? true}
            onChange={(e) => setField('godot_editor_autorestart', e.target.checked)}
          />
          Restart the Godot editor when Fennara's daemon dies
        </label>
        <p className="text-[10px] text-[var(--faint)]">
          A dead daemon otherwise ends the run. Glyph only restarts an editor it started
          itself (Dev-env tab), and only once Fennara's own status says the daemon is gone —
          but a restart closes the editor, so unsaved scene edits in it are lost.
        </p>
      </section>

      {/* Computer use: Cua Driver on this Mac, and its macOS permissions */}
      <section className="space-y-3 pt-6" aria-labelledby="settings-computer">
        <h3 id="settings-computer" className="eyebrow">Computer use</h3>
        <ComputerSettings />
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-github">
        <h3 id="settings-github" className="eyebrow">GitHub</h3>
        {/* No global switch: the issue desk is turned on per repository, on the project's Parts
            tab, where the branch it works on is chosen too. */}
        <p className="text-[11px] text-[var(--faint)] mb-2">
          Glyph investigates a repository's issues when you set its part to <b>Investigate</b> on the
          project's Parts tab.
        </p>
      </section>

      <section className="space-y-3 pt-6" aria-labelledby="settings-workspace">
        <h3 id="settings-workspace" className="eyebrow">Workspace</h3>
        <Field label="Workspace — where cloned GitHub repos live">
          <input
            className={`${INPUT} w-full px-2 py-1.5`}
            value={settings.workspace ?? ''}
            placeholder="~/.glyph/workspace"
            onChange={(e) => setField('workspace', e.target.value)}
          />
        </Field>
        <p className="text-[10px] text-[var(--faint)]">
          Repos clone to <code>&lt;workspace&gt;/repos/&lt;owner&gt;__&lt;name&gt;</code>. Leave empty for the
          default. Changing it only affects repos cloned afterwards.
        </p>
      </section>

      <SectionSave section={sectionById('tools')} />
    </>
  )
}
