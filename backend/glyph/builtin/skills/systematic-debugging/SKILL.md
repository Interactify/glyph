---
name: Systematic debugging
description: Find the real cause of a bug methodically instead of guessing.
---
1. Reproduce the bug reliably first — find the exact steps or inputs that trigger it.
2. Read the actual error message and stack trace; do not guess what it says.
3. Narrow it down — add prints/logging or bisect the code/inputs until you isolate the failing piece.
4. Form ONE hypothesis about the cause and make the smallest change to test it.
5. Verify the fix resolves the reproduction, and run the suite to confirm nothing else broke.
6. If the hypothesis was wrong, revert it and form a new one — never pile up speculative changes.
