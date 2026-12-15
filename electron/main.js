// Electron shell: spawn the Python backend as a sidecar, wait for /health, then
// load the UI. In dev (GLYPH_DEV=1) load the Vite dev server; otherwise the built
// frontend. The employee's own browser always runs as a real, off-screen window (a headless
// one is exactly what sites and search engines detect and block) — headless only as a
// fallback, when no window can be opened at all.
const { app, BrowserWindow, shell, dialog, ipcMain, Menu } = require('electron')
const { spawn } = require('child_process')
const fs = require('fs')
const path = require('path')
const http = require('http')
const conn = require('./connection')

const ROOT = path.join(__dirname, '..')
const BACKEND_DIR = path.join(ROOT, 'backend')
const FRONTEND_DIR = path.join(ROOT, 'frontend')
const PYTHON = path.join(BACKEND_DIR, '.venv', 'bin', 'python')
const CONFIG_PATH = () => path.join(app.getPath('userData'), 'connection.json')
const ICON = path.join(__dirname, 'icon.png')

let backend = null
let frontend = null  // dev-only: the Glyph frontend Vite server (GLYPH_DEV, local mode)

// Keep the renderer fully alive when the window is in the background. By default Chromium
// throttles (and can freeze) background windows, so live WebSocket events (token streaming,
// tool calls) pile up while you're in another app and then flood in all at once on return —
// which looks like a multi-second freeze. We're a live agent app that must keep working in the
// background, so disable the throttling/backgrounding entirely.
app.commandLine.appendSwitch('disable-renderer-backgrounding')
app.commandLine.appendSwitch('disable-background-timer-throttling')
app.commandLine.appendSwitch('disable-backgrounding-occluded-windows')

function startBackend() {
  if (!fs.existsSync(PYTHON)) {
    return false
  }
  backend = spawn(PYTHON, ['-m', 'glyph.server'], {
    cwd: BACKEND_DIR,
    detached: true,
    stdio: 'inherit',
  })
  backend.on('error', (err) => {
    console.error('Failed to start Glyph backend:', err.message)
  })
  return true
}

// Dev only: bring up Glyph's OWN frontend Vite server so `npm run dev` is one command.
// Detached (own process group) so killChildren() can take down vite AND its esbuild children
// together — otherwise they leak as orphaned dev servers.
function startFrontendDev() {
  frontend = spawn('npm', ['--prefix', FRONTEND_DIR, 'run', 'dev'], {
    cwd: ROOT,
    env: process.env,
    detached: true,
    stdio: 'inherit',
  })
}

function waitForHealth(url, done, tries = 0) {
  http
    .get(url, (res) => {
      res.resume()
      done(true)
    })
    .on('error', () => {
      if (tries > 120) return done(false) // give up gating after ~60s
      setTimeout(() => waitForHealth(url, done, tries + 1), 500)
    })
}

function createWindow(target) {
  const win = new BrowserWindow({
    width: 1280,
    height: 820,
    backgroundColor: '#0c1011',
    icon: ICON,
    webPreferences: {
      preload: path.join(__dirname, 'preload.js'),
      backgroundThrottling: false,
      // hand the renderer its connection target (read in preload.js)
      additionalArguments: ['--glyph-connection=' + JSON.stringify({
        mode: target.mode,
        serverUrl: target.mode === 'remote' ? target.loadUrl.replace(/\/$/, '') : '',
      })],
    },
  })
  // Dev: Vite server (local mode only). Otherwise load the target's UI — for remote that is the
  // server's own UI (same-origin), for local the sidecar (loading file:// breaks ES-module/CSS
  // loading due to CORS).
  const appUrl = (process.env.GLYPH_DEV && target.mode === 'local') ? 'http://localhost:5273' : target.loadUrl
  win.loadURL(appUrl)
  // Dev: the Vite server we just spawned may still be booting → retry the load until it answers
  // instead of leaving a permanent "connection refused" page.
  if (process.env.GLYPH_DEV && target.mode === 'local') {
    win.webContents.on('did-fail-load', (_e, code, _desc, _url, isMainFrame) => {
      if (isMainFrame && code === -102 && !win.isDestroyed()) setTimeout(() => win.loadURL(appUrl), 500) // -102 = CONNECTION_REFUSED
    })
  }

  // Links the employee writes must open in the user's real browser — NOT navigate
  // the app window (which would turn the whole app into a browser). Any link to a
  // different origin (or a non-app scheme like mailto:) is handed to the OS.
  const appOrigin = new URL(appUrl).origin
  const isExternal = (target) => {
    try {
      const u = new URL(target)
      if (u.protocol === 'http:' || u.protocol === 'https:') return u.origin !== appOrigin
      return u.protocol !== 'file:' // mailto:, tel:, etc.
    } catch (_) {
      return false
    }
  }
  // target="_blank" / window.open → open externally, never spawn an in-app window
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (isExternal(url)) shell.openExternal(url)
    return { action: 'deny' }
  })
  // plain <a href> clicks that would navigate the renderer away → open externally
  win.webContents.on('will-navigate', (e, url) => {
    if (isExternal(url)) {
      e.preventDefault()
      shell.openExternal(url)
    }
  })
}

// Native folder picker for project and session folders (invoked from the renderer
// via the preload bridge). Returns the chosen absolute path, or '' if cancelled.
ipcMain.handle('pick-folder', async (_e, opts) => {
  const rawDefault = opts && typeof opts.defaultPath === 'string' ? opts.defaultPath.trim() : ''
  const defaultPath = rawDefault && fs.existsSync(rawDefault) ? rawDefault : undefined
  const title = (opts && typeof opts.title === 'string' && opts.title.trim()) || 'Choose folder'
  const res = await dialog.showOpenDialog({
    title,
    defaultPath,
    properties: ['openDirectory', 'createDirectory'],
  })
  if (res.canceled || !res.filePaths.length) return ''
  return res.filePaths[0]
})

// Standalone connection screen — deliberately NOT part of the served React app (you can't use a
// server's UI to choose which server to connect to). Shown at startup if the target is unreachable,
// and any time via File → Connect to server…
function openConnectScreen(errorMsg) {
  const win = new BrowserWindow({
    width: 520,
    height: 460,
    backgroundColor: '#0c1011',
    icon: ICON,
    webPreferences: { preload: path.join(__dirname, 'preload.js') },
  })
  const cfg = conn.readConfig(CONFIG_PATH())
  const q = new URLSearchParams({ config: JSON.stringify(cfg), error: errorMsg || '' })
  win.loadFile(path.join(__dirname, 'connect.html'), { search: q.toString() })
  return win
}

// Health-check a URL for the connect screen's Test button. Returns {ok, name?}.
ipcMain.handle('test-connection', async (_e, url) => {
  const base = conn.normalizeServerUrl(url)
  if (!base) return { ok: false, error: 'Invalid URL' }
  return await new Promise((resolve) => {
    const req = http.get(conn.healthUrl(base), (res) => {
      let data = ''
      res.on('data', (d) => (data += d))
      res.on('end', () => {
        try { resolve({ ok: true, name: JSON.parse(data).name }) } catch (_) { resolve({ ok: true }) }
      })
    })
    req.on('error', () => resolve({ ok: false, error: 'Unreachable' }))
    req.setTimeout(4000, () => { req.destroy(); resolve({ ok: false, error: 'Timeout' }) })
  })
})

// Persist a chosen target and restart the app so startup logic picks it up cleanly.
ipcMain.handle('connect', (_e, { mode, url }) => {
  let cfg = conn.readConfig(CONFIG_PATH())
  cfg = { ...cfg, mode }
  if (mode === 'remote') {
    cfg.remoteUrl = conn.normalizeServerUrl(url) || ''
    cfg = conn.addRecentServer(cfg, url)
  }
  conn.writeConfig(CONFIG_PATH(), cfg)
  app.relaunch()
  app.exit(0)
})

function buildMenu() {
  const template = [
    ...(process.platform === 'darwin' ? [{ role: 'appMenu' }] : []),
    {
      label: 'File',
      submenu: [
        { label: 'Connect to server…', click: () => openConnectScreen('') },
        { type: 'separator' },
        { role: 'quit' },
      ],
    },
    { role: 'editMenu' },
    { role: 'viewMenu' },
    { role: 'windowMenu' },
  ]
  Menu.setApplicationMenu(Menu.buildFromTemplate(template))
}

app.whenReady().then(() => {
  // custom dock icon on macOS (dev) so it isn't the default Electron icon
  if (process.platform === 'darwin' && app.dock) {
    try {
      app.dock.setIcon(ICON)
    } catch (_) {
      /* ignore */
    }
  }
  buildMenu()
  const target = conn.resolveTarget(conn.readConfig(CONFIG_PATH()))
  if (target.spawnSidecar) {
    if (!startBackend()) {
      openConnectScreen('Backend virtualenv is missing (backend/.venv). Run ./scripts/setup.sh first.')
      return
    }
  }
  // Dev + local: also run Glyph's own frontend Vite server (createWindow retries the load until
  // it answers, so the window doesn't have to wait for Vite here).
  if (process.env.GLYPH_DEV && target.mode === 'local') startFrontendDev()
  waitForHealth(target.healthUrl, (ok) => {
    if (ok) createWindow(target)
    else openConnectScreen(`Could not reach server at ${target.loadUrl}`)
  })
})

function killProc(proc) {
  if (proc && proc.pid) {
    try {
      process.kill(-proc.pid) // whole process group (vite + its esbuild children)
    } catch (_) {
      /* already gone */
    }
  }
}

function killChildren() {
  killProc(backend)
  killProc(frontend)
  backend = null
  frontend = null
}

app.on('window-all-closed', () => {
  killChildren()
  app.quit()
})
app.on('quit', killChildren)
