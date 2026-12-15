// Runs in the connect-window renderer. Chooses/tests a connection target and hands the
// choice to main (which persists it and restarts the app).
const { ipcRenderer } = require('electron')
const params = new URLSearchParams(location.search)
let cfg = { mode: 'local', remoteUrl: '', recentServers: [] }
try { cfg = { ...cfg, ...JSON.parse(params.get('config') || '{}') } } catch (_) { /* default */ }

const statusEl = document.getElementById('status')
const urlEl = document.getElementById('url')
const remoteBox = document.getElementById('remoteBox')
const initialErr = params.get('error')
if (initialErr) { statusEl.textContent = initialErr; statusEl.className = 'status err' }

urlEl.value = cfg.remoteUrl || ''
document.getElementById('recent').innerHTML = (cfg.recentServers || []).map((u) => `<option value="${u}">`).join('')
for (const r of document.querySelectorAll('input[name=mode]')) {
  if (r.value === cfg.mode) r.checked = true
  r.addEventListener('change', syncMode)
}
function currentMode() { return document.querySelector('input[name=mode]:checked').value }
function syncMode() { remoteBox.style.display = currentMode() === 'remote' ? 'block' : 'none' }
syncMode()

document.getElementById('test').addEventListener('click', async () => {
  statusEl.textContent = 'Testing…'; statusEl.className = 'status'
  const res = await ipcRenderer.invoke('test-connection', urlEl.value)
  if (res.ok) { statusEl.textContent = 'Reachable' + (res.name ? ` — ${res.name}` : ''); statusEl.className = 'status ok' }
  else { statusEl.textContent = res.error || 'Unreachable'; statusEl.className = 'status err' }
})

document.getElementById('connect').addEventListener('click', () => {
  ipcRenderer.invoke('connect', { mode: currentMode(), url: urlEl.value })
})
