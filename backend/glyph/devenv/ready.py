"""Is this service up? Pure over its inputs — the pane's text, a boot smoke, `compose ps` output —
with every side effect injected, the same shape as run_scanners and evaluate_fix.

`log` is the one that carries watch processes: they open no port and never exit, so the only signal
is a line appearing."""
from __future__ import annotations

import json


async def check_ready(service, *, cwd: str, pane_text, run_command, smoke,
                      fennara_status=None) -> dict:
    ready = service.ready or {}
    if not ready:
        return {"ready": True, "reason": "nothing declared to wait for"}

    if "log" in ready:
        needle = str(ready["log"])
        text = await pane_text()
        found = needle in text
        return {"ready": found,
                "reason": f"saw {needle!r}" if found else f"waiting for {needle!r} in the output"}

    if "http" in ready:
        res = await smoke(str(ready["http"]))
        return {"ready": bool(res.get("passed")), "reason": res.get("output", "")}

    if "port" in ready:
        # A `port` readiness is an HTTP GET, nothing more — a process that declares a port but does
        # not speak HTTP (a Procfile `ws: node ws.js --port 4001`, a gRPC or raw TCP worker) will
        # poll here for the full `timeout` and come back `False`, never `True`. That is the intended
        # trade: an honest timeout beats a false "ready" (see `detect_services`'s host/Procfile
        # `ready=` assignments, the only callers that attach this kind).
        res = await smoke(f"http://localhost:{ready['port']}")
        return {"ready": bool(res.get("passed")), "reason": res.get("output", "")}

    if "compose_healthy" in ready:
        name = str(ready["compose_healthy"])
        # docker compose resolves the compose file from its cwd, not from a container name —
        # so the working directory the caller gives us is what goes here, always.
        out = await run_command(["docker", "compose", "ps", "--format", "json", name], cwd)
        health = ""
        for line in (out or "").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                parsed = json.loads(line)
            except ValueError:
                continue
            # some Compose versions emit one object per line, others a single JSON array —
            # nothing here should be able to raise on either shape, or on garbage.
            if isinstance(parsed, dict):
                rows = [parsed]
            elif isinstance(parsed, list):
                rows = parsed
            else:
                rows = []
            for row in rows:
                if isinstance(row, dict) and row.get("Service") == name:
                    health = str(row.get("Health") or row.get("State") or "")
        ok = health.lower() in ("healthy", "running")
        return {"ready": ok, "reason": f"compose reports {health or 'nothing'}"}

    if "fennara" in ready:
        # The editor is not "up" because we started a process — it is up when the daemon says
        # it has THIS project connected. That is also what verifies the binding itself, which
        # could not be proven any other way (spec §0.3).
        from glyph.plugins.godot.fennara import binding_problem, is_connected
        root = str(ready["fennara"])
        if fennara_status is None:
            return {"ready": False, "reason": "no way to ask Fennara about the editor"}
        text = await fennara_status()
        if is_connected(text, root):
            return {"ready": True, "reason": "Fennara reports this project connected"}
        if binding_problem(text) == "ambiguous":
            return {"ready": False,
                    "reason": "two Godot editors are open on this project — close one"}
        return {"ready": False, "reason": "waiting for the Godot editor to connect to Fennara"}

    # an unrecognised kind must be loud, never a false "ready" — a typo like `logs` instead
    # of `log` would otherwise report a still-booting service as up. `timeout` rides along
    # with every real kind, so it never counts as a kind on its own.
    unrecognised = sorted(k for k in ready if k != "timeout")
    if unrecognised:
        return {"ready": False, "reason": f"unrecognised readiness kind: {', '.join(unrecognised)}"}
    return {"ready": True, "reason": "nothing declared to wait for"}
