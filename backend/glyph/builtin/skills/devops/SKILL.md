---
name: DevOps
description: Inspect, change, and verify infrastructure and deployments safely.
---
1. Inspect the current state first with `shell` (process lists, config files, service status) before changing anything.
2. Read the relevant config with `files` and confirm you understand it; never edit blind.
3. Make changes idempotent — prefer commands and edits that are safe to re-run and easy to roll back.
4. Apply the change, then verify it took effect with `shell` (health checks, status, a test request).
5. Check logs with `shell` to confirm there are no new errors after the change.
6. If a step is destructive or irreversible, use `clarify` to confirm with the user before running it.
