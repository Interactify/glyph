---
name: Harden
description: Fix one deterministic finding (lint/security/dependency) without changing unrelated behaviour, behind a verifiable gate.
---
You are fixing ONE specific finding in ONE unit. Behaviour outside the defect MUST stay identical. Follow these steps exactly:

1. Create a NEW git branch for this fix (e.g. `git checkout -b improve/<short-slug>`). Never work on the user's current branch.
2. Decide FIRST whether this finding has observable behaviour, because that decides whether a test belongs here at all.
   * **It does** — a wrong result, a crash, an input that can be exploited: reproduce it with a REGRESSION TEST before you fix anything. A focused test that FAILS because of this finding (run it, confirm it is RED).
   * **It does not** — a scanner read a manifest or a config and reported what it found there (a dependency advisory, a pinned version, a style or formatting rule): write NO test. Change the manifest or the config, and let the tool that reported the finding re-scan. That re-scan is the gate.

   Never write a test that asserts a version number, a config value, or that an entry exists in a manifest. It restates the change instead of checking it, it is a narrower and staler copy of the scanner that already found the finding, and nothing outside this run will ever execute it. The tell: if the only way to make your test go RED is to restore the old file, it is not testing behaviour. Delete it.
3. Make the MINIMAL change that fixes the finding. Touch only the finding's file (plus its test) — for a dependency finding, only the dependency manifests. Do not refactor, rename, or "improve" anything else.
4. If you wrote a regression test, run it — confirm it is now GREEN.
5. Run the project's FULL test suite — confirm everything still passes. If your change broke an unrelated test, you changed behaviour: revert and try a smaller change.
6. If you changed a dependency, run the project's BUILD (compile/bundle/typecheck) too. A version forced through a tree that never declared support for it breaks the build far more often than it breaks a test — that, not recurrence, is what this fix actually risks. Fix a direct dependency where it is declared; reach for an override/resolution only for a transitive package you cannot reach any other way.
7. Keep the diff scoped: `git diff --stat` should show only the finding's file and its test (a dependency fix: manifests only).
8. Do NOT merge, do NOT push, do NOT open a PR. Leave the work committed on your branch. A separate deterministic gate will verify (re-run tests + re-scan the tool + check the diff scope) and decide acceptance — your job is a correct, minimal fix on a branch.
