---
name: Requesting code review
description: Review your own diff critically before declaring it finished.
---
1. Re-read your full change with fresh eyes, as if reviewing a stranger's code.
2. Check for missed edge cases, error handling, and inputs you did not test.
3. Look for behaviour you removed or broke, and for scope creep beyond the task.
4. Check names and comments are clear and match the surrounding code's style.
5. Fix what you find, then re-run the tests.
6. Only then report done, noting anything you deliberately left out.
