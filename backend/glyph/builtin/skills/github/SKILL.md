---
name: Working with GitHub
description: Use when the user wants Glyph to work on a GitHub repository — clone it, make changes, and push or open a pull request. Drives the work through the `github` tool as the Glyph bot.
---
1. Use the `github` tool for all remote operations — do NOT use `shell git clone`/`git push`. The tool authenticates as the Glyph bot and gates pushes; raw git won't.
2. Get the repo: if it isn't cloned yet, `github clone` with the URL (or the user adds it in the Repos panel). Note the returned `slug` (owner__name) — later actions need it.
3. Work inside the clone like a normal developer: read and edit with `files`/`code_search`/`shell`, on a task branch. Local commits happen automatically — don't hand-commit unless asked.
4. Keep up to date: if you've been away or the push is rejected, `github sync` (slug) to fast-forward before pushing.
5. Publish with `github push` (slug). The push may be gated — the user is asked to approve before it leaves the machine. If it's not approved, stop and tell the user; do not try to work around it.
6. Open a PR with `github open_pr` (slug, title, body) when the change is a reviewable unit. Report the returned PR URL to the user; they review and merge on GitHub.
7. Never push straight to the default branch; always a branch + PR unless the user set the repo to direct push.
8. If a step fails with "add the Glyph bot as a collaborator", tell the user the bot's login and that it needs collaborator access — you cannot fix that yourself.
