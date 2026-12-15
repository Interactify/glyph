"""A four-part solution shaped like the real one: a TS website talking to two producers, a Laravel
backend owning the database, a Node relay that writes columns and emits events, and a Python worker
that calls the backend and shares a status literal with it."""
from pathlib import Path


def _write(p: Path, text: str) -> None:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def build_multirepo(tmp_path) -> dict[str, Path]:
    root = Path(tmp_path)
    website, backend = root / "website", root / "backend"
    relay, worker = root / "relay", root / "worker"

    _write(website / "src" / "api.ts", """
const API = import.meta.env.VITE_API
export async function listJobs() {
  const r = await fetch(`${API}/api/jobs`)
  return r.json()
}
export async function getJob(id: string) {
  return fetch(`${API}/api/jobs/${id}`).then(r => r.json())
}
export async function retire(id: string) {
  return fetch("/api/jobs/" + id + "/retire", { method: 'DELETE' })
}
""".lstrip())

    _write(website / "src" / "live.ts", """
import { socket } from './socket'
socket.on('render:progress', (p) => console.log(p.percent))
socket.on('render:done', (p) => console.log(p.url))
""".lstrip())

    _write(backend / "routes" / "api.php", """
<?php
Route::get('/api/jobs', [JobController::class, 'index']);
Route::get('/api/jobs/{id}', [JobController::class, 'show']);
Route::post('/api/jobs', [JobController::class, 'store']);
Route::get('/api/unused', [JobController::class, 'nobody']);
""".lstrip())

    _write(backend / "database" / "migrations" / "2024_01_01_000000_create_jobs_table.php", """
<?php
Schema::create('jobs', function (Blueprint $table) {
    $table->id();
    $table->string('status');
    $table->integer('percent');
    $table->string('output_url');
});
""".lstrip())

    _write(backend / "app" / "Jobs" / "Render.php", """
<?php
class Render {
    public const DONE = 'render_complete';
}
""".lstrip())

    _write(relay / "index.js", """
const knex = require('knex')(config)
async function progress(id, percent) {
  await knex('jobs').where({ id }).update({ status: 'running', percent })
  io.emit('render:progress', { id, percent })
}
async function finish(id, url) {
  await knex('jobs').where({ id }).update({ status: 'done', output_url: url })
  io.emit('render:done', { id, url })
}
""".lstrip())

    _write(worker / "main.py", """
import httpx

BASE = "http://backend"
STATUS_DONE = "render_complete"


def report(job_id: str, payload: dict) -> None:
    httpx.post(f"{BASE}/api/jobs/{job_id}/report", json=payload)
""".lstrip())

    _write(worker / "render.rs", "// deliberately unscannable: proves UNCHECKED is reported\n")
    return {"website": website, "backend": backend, "relay": relay, "worker": worker}
