// Minimal preload — no nodeIntegration. Exposes a native folder picker and the
// current connection target (mode + server URL), injected by main via additionalArguments.
const { contextBridge, ipcRenderer } = require('electron')

let connection = { mode: 'local', serverUrl: '' }
const arg = process.argv.find((a) => a.startsWith('--glyph-connection='))
if (arg) {
  try { connection = JSON.parse(arg.slice('--glyph-connection='.length)) } catch (_) { /* keep default */ }
}

contextBridge.exposeInMainWorld('glyph', {
  connection,
  pickFolder: (opts) => ipcRenderer.invoke('pick-folder', opts),
})
