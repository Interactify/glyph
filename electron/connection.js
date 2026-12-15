// Pure logic for choosing/persisting the desktop app's connection target.
// No Electron imports so it is unit-testable with `node --test`.
const fs = require('fs')

const LOCAL_BASE = 'http://127.0.0.1:8765'
const DEFAULT_PORT = '8765'
const defaultConfig = () => ({ mode: 'local', remoteUrl: '', recentServers: [] })

function normalizeServerUrl(input) {
  if (!input || typeof input !== 'string') return null
  let s = input.trim()
  if (!s) return null
  if (!/^https?:\/\//i.test(s)) s = 'http://' + s
  let u
  try { u = new URL(s) } catch (_) { return null }
  if (!u.hostname) return null
  return `${u.protocol}//${u.hostname}:${u.port || DEFAULT_PORT}`
}

function healthUrl(baseUrl) {
  return baseUrl.replace(/\/+$/, '') + '/health'
}

function resolveTarget(config) {
  if (config && config.mode === 'remote') {
    const base = normalizeServerUrl(config.remoteUrl)
    if (base) return { mode: 'remote', spawnSidecar: false, loadUrl: base + '/', healthUrl: healthUrl(base) }
  }
  return { mode: 'local', spawnSidecar: true, loadUrl: LOCAL_BASE + '/', healthUrl: healthUrl(LOCAL_BASE) }
}

function readConfig(p) {
  try { return { ...defaultConfig(), ...JSON.parse(fs.readFileSync(p, 'utf8')) } }
  catch (_) { return defaultConfig() }
}

function writeConfig(p, config) {
  fs.writeFileSync(p, JSON.stringify(config, null, 2))
  return config
}

function addRecentServer(config, url) {
  const norm = normalizeServerUrl(url)
  if (!norm) return config
  const recent = [norm, ...(config.recentServers || []).filter((u) => u !== norm)].slice(0, 5)
  return { ...config, recentServers: recent }
}

module.exports = { normalizeServerUrl, healthUrl, resolveTarget, readConfig, writeConfig, addRecentServer }
