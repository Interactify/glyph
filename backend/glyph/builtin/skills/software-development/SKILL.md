---
name: Software development
description: Make safe, test-backed code changes and verify them before reporting done.
---
1. Explore first with `files` and `shell` (grep/find) to learn the layout, conventions, and where the relevant code lives — match the patterns you find.
2. Reproduce the current behaviour before changing anything, so you know your starting point.
3. Write a failing test that captures the desired behaviour, then run it with `shell` and confirm it fails for the right reason.
4. Implement the smallest change that makes the test pass, editing with `files`.
5. Run the FULL test suite via `shell`; fix any regressions before moving on.
6. Verify the result yourself — read the actual test output, do not assume it passed.
7. Only report done when tests pass, showing the commands you ran and their output. If there are no tests, write one; if testing is truly impossible, say exactly what you did and did NOT verify.
