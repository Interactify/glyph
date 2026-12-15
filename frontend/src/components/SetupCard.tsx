import { useEffect, useState } from 'react'
import { api, type Provider } from '../lib/api'
import { serverRows } from '../lib/modelServers'
import { Button, Card, PixelGlyph, ROW, SectionHeader } from './ui'
import { Icon } from './Icon'

type Phase = 'loading' | 'ready' | 'saving' | 'no-providers' | 'error'

export function SetupCard({ onReady, onOpenSettings }: { onReady: () => void; onOpenSettings?: () => void }) {
  const [providers, setProviders] = useState<Provider[]>([])
  const [phase, setPhase] = useState<Phase>('loading')
  const [savingKey, setSavingKey] = useState<string | null>(null)
  const [errorMsg, setErrorMsg] = useState<string | null>(null)

  const detect = async () => {
    setPhase('loading')
    setErrorMsg(null)
    try {
      const { providers: found } = await api.detectProviders()
      setProviders(found)
      const reachable = found.filter((p) => p.reachable)
      setPhase(reachable.length === 0 ? 'no-providers' : 'ready')
    } catch {
      setPhase('error')
      setErrorMsg('Could not reach the backend. Is Glyph running?')
    }
  }

  useEffect(() => {
    detect()
  }, [])

  const pick = async (provider: Provider, model: string) => {
    const key = `${provider.id}:${model}`
    setSavingKey(key)
    setPhase('saving')
    try {
      const current = await api.getSettings()
      // The primary server's row moves with base_url: a save that carries the servers decides the
      // primary from its rows, so changing only base_url would leave the old address in force.
      const [primary, ...others] = serverRows(current)
      await api.saveSettings({
        ...current,
        base_url: provider.base_url,
        model,
        model_servers: [{ ...primary, base_url: provider.base_url }, ...others],
      })
      const status = await api.modelStatus()
      if (status.ready) {
        onReady()
      } else {
        setPhase('error')
        setErrorMsg(`Model not ready: ${status.reason}`)
      }
    } catch {
      setPhase('error')
      setErrorMsg('Failed to save settings. Try again.')
    } finally {
      setSavingKey(null)
    }
  }

  const reachableProviders = providers.filter((p) => p.reachable)

  if (phase === 'loading') {
    return (
      <Card className="g-boot p-6 text-center">
        <div className="flex items-center justify-center gap-2 text-[13px] text-[var(--muted)]">
          <Icon name="refresh" size={16} className="animate-spin" />
          Looking for local model servers (Ollama, LM Studio, vLLM, llama.cpp)…
        </div>
      </Card>
    )
  }

  if (phase === 'error') {
    return (
      <Card tone="danger" className="p-6 text-center">
        <div className="flex flex-col items-center gap-3">
          <Icon name="alert" size={20} className="text-[var(--danger)]" />
          <p className="text-sm text-[var(--text)]">{errorMsg ?? 'Something went wrong.'}</p>
          <Button variant="subtle" onClick={detect}>
            <Icon name="refresh" size={14} />
            Try again
          </Button>
        </div>
      </Card>
    )
  }

  if (phase === 'no-providers') {
    return (
      <Card className="p-6">
        <div className="flex flex-col items-center gap-4 text-center">
          <Icon name="alert" size={20} className="text-[var(--muted)]" />
          <p className="text-sm text-[var(--text)]">
            Start a local model server (Ollama, LM Studio, vLLM, or llama.cpp) and try again, or open Settings to configure a custom endpoint.
          </p>
          <div className="flex gap-2">
            <Button variant="subtle" onClick={detect}>
              <Icon name="refresh" size={14} />
              Search again
            </Button>
            {onOpenSettings && (
              <Button
                variant="ghost"
                onClick={onOpenSettings}
              >
                <Icon name="settings" size={14} />
                Open Settings
              </Button>
            )}
          </div>
        </div>
      </Card>
    )
  }

  // ready or saving: show providers
  return (
    <Card className="p-4">
      <div className="flex flex-col gap-4">
        <p className="flex items-center gap-2 text-[15px] font-bold text-[var(--text)]"><PixelGlyph /> Choose a model to get started</p>
        {reachableProviders.map((provider) => (
          <div key={provider.id} className="flex flex-col gap-2">
            <SectionHeader className="flex items-center gap-1.5">
              <Icon name="globe" size={12} />
              {provider.name}
            </SectionHeader>
            {provider.models.length === 0 ? (
              <div className="border border-[var(--border)] bg-[var(--bg)] p-3">
                <p className="text-xs text-[var(--muted)]">
                  No models found — e.g. run{' '}
                  <code className="border border-[var(--border)] bg-[var(--panel)] px-1 py-0.5 text-[var(--text)]">
                    ollama pull qwen2.5-coder:7b
                  </code>
                </p>
              </div>
            ) : (
              <div className="flex flex-col gap-1.5">
                {provider.models.map((model) => {
                  const key = `${provider.id}:${model}`
                  const isSaving = savingKey === key
                  return (
                    <div
                      key={model}
                      className={`${ROW} flex items-center justify-between gap-3 px-3 py-2`}
                    >
                      <span className="truncate text-xs text-[var(--text)]">{model}</span>
                      <Button
                        variant="primary"
                        size="sm"
                        disabled={phase === 'saving'}
                        onClick={() => pick(provider, model)}
                      >
                        {isSaving ? (
                          <>
                            <Icon name="refresh" size={12} className="animate-spin" />
                            Saving…
                          </>
                        ) : (
                          'Use this'
                        )}
                      </Button>
                    </div>
                  )
                })}
              </div>
            )}
          </div>
        ))}
        {onOpenSettings && (
          <div className="pt-2 border-t border-[var(--border)] flex justify-end">
            <Button variant="ghost" size="sm" onClick={onOpenSettings}>
              <Icon name="settings" size={12} />
              Other server? Open Settings
            </Button>
          </div>
        )}
      </div>
    </Card>
  )
}
