const { test } = require('node:test')
const assert = require('node:assert')
const fs = require('fs')
const os = require('os')
const path = require('path')
const c = require('./connection')

test('normalizeServerUrl fills scheme + default port', () => {
  assert.equal(c.normalizeServerUrl('192.168.1.50'), 'http://192.168.1.50:8765')
  assert.equal(c.normalizeServerUrl('192.168.1.50:9000'), 'http://192.168.1.50:9000')
  assert.equal(c.normalizeServerUrl('http://host:8765/'), 'http://host:8765')
})

test('normalizeServerUrl rejects empty/garbage', () => {
  assert.equal(c.normalizeServerUrl(''), null)
  assert.equal(c.normalizeServerUrl('   '), null)
  assert.equal(c.normalizeServerUrl(null), null)
})

test('healthUrl derives /health', () => {
  assert.equal(c.healthUrl('http://host:8765'), 'http://host:8765/health')
})

test('resolveTarget local spawns sidecar', () => {
  const t = c.resolveTarget({ mode: 'local' })
  assert.equal(t.mode, 'local')
  assert.equal(t.spawnSidecar, true)
  assert.equal(t.loadUrl, 'http://127.0.0.1:8765/')
})

test('resolveTarget remote skips sidecar + points at server', () => {
  const t = c.resolveTarget({ mode: 'remote', remoteUrl: '192.168.1.50' })
  assert.equal(t.spawnSidecar, false)
  assert.equal(t.loadUrl, 'http://192.168.1.50:8765/')
  assert.equal(t.healthUrl, 'http://192.168.1.50:8765/health')
})

test('resolveTarget remote with bad url falls back to local', () => {
  const t = c.resolveTarget({ mode: 'remote', remoteUrl: '' })
  assert.equal(t.mode, 'local')
  assert.equal(t.spawnSidecar, true)
})

test('readConfig returns default when missing/corrupt; writeConfig round-trips', () => {
  const p = path.join(fs.mkdtempSync(path.join(os.tmpdir(), 'glyph-')), 'connection.json')
  assert.deepEqual(c.readConfig(p), { mode: 'local', remoteUrl: '', recentServers: [] })
  c.writeConfig(p, { mode: 'remote', remoteUrl: 'http://host:8765', recentServers: [] })
  assert.equal(c.readConfig(p).mode, 'remote')
  fs.writeFileSync(p, '{ not json')
  assert.equal(c.readConfig(p).mode, 'local') // corrupt → default
})

test('addRecentServer dedupes + caps at 5', () => {
  let cfg = { mode: 'local', remoteUrl: '', recentServers: [] }
  cfg = c.addRecentServer(cfg, 'host1')
  cfg = c.addRecentServer(cfg, 'host2')
  cfg = c.addRecentServer(cfg, 'host1') // moves to front, no dup
  assert.deepEqual(cfg.recentServers, ['http://host1:8765', 'http://host2:8765'])
  assert.equal(c.addRecentServer(cfg, 'bad url??').recentServers.length, 2) // invalid ignored
})
