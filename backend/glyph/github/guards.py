"""Pure rules for the `github` tool's closing writes: which PR may be merged, how, and what the
checks said. No I/O — the tool reads GitHub through RepoManager and asks these.

A merge is judged on what GitHub itself reports about the PR, read immediately before, so a refusal
names GitHub's own reason. CI is never a reason (memory verification-must-be-local): the check
status is summarised for the result and nothing waits on it.
"""
from __future__ import annotations

import re

#: The agent's words for a close reason → the value `gh issue close --reason` takes.
CLOSE_REASONS = {"completed": "completed", "not_planned": "not planned"}

#: Preference order when the caller names no method: a merge commit keeps the PR's own commits and
#: its history visible on the base branch; squash and rebase only when the repo forbids that.
MERGE_PREFERENCE = ("merge", "squash", "rebase")
_ALLOWED_KEYS = {"merge": "mergeCommitAllowed", "squash": "squashMergeAllowed",
                 "rebase": "rebaseMergeAllowed"}


def merge_refusal(pr: dict) -> str | None:
    """Why this PR must not be merged now, in GitHub's terms — or None when it may be tried.

    Only what makes a merge impossible or wrong is refused here: a PR that is already merged or
    closed, a draft, one that conflicts, one GitHub has not finished judging. Branch protection and
    required checks are GitHub's to enforce; its refusal is passed through by the merge itself."""
    number = pr.get("number")
    state = str(pr.get("state") or "").upper()
    if state == "MERGED" or pr.get("mergedAt"):
        return f"PR #{number} is already merged — nothing to merge."
    if state == "CLOSED":
        return f"PR #{number} is closed on GitHub — reopen it there before merging."
    if pr.get("isDraft"):
        return f"PR #{number} is a draft — mark it ready for review before merging."
    mergeable = str(pr.get("mergeable") or "").upper()
    base, head = pr.get("baseRefName") or "", pr.get("headRefName") or ""
    if mergeable == "CONFLICTING" or str(pr.get("mergeStateStatus") or "").upper() == "DIRTY":
        return (f"PR #{number} conflicts with '{base}' — GitHub reports it as not mergeable. "
                f"Bring '{head}' up to date with '{base}' and push it, then merge.")
    if mergeable == "UNKNOWN":
        return (f"GitHub has not finished working out whether PR #{number} merges — "
                f"try again in a moment.")
    return None


def choose_merge_method(requested: str | None, repo: dict | None) -> tuple[str | None, str | None]:
    """`(method, error)`. The repo's settings decide what is allowed; an unreadable settings answer
    allows everything and leaves GitHub to refuse (it will, with its own reason)."""
    allowed = [m for m in MERGE_PREFERENCE
               if not repo or repo.get(_ALLOWED_KEYS[m]) is not False]
    if requested:
        req = requested.strip().lower()
        if req not in _ALLOWED_KEYS:
            return None, f"unknown merge method '{requested}' — use merge, squash or rebase"
        if req not in allowed:
            return None, (f"this repository does not allow '{req}' merges — allowed: "
                          f"{', '.join(allowed) or 'none'}")
        return req, None
    if not allowed:
        return None, "this repository allows no merge method"
    return allowed[0], None


def checks_summary(rollup) -> dict:
    """`{passing, failing, pending}` over GitHub's statusCheckRollup — reported, never waited on."""
    out = {"passing": 0, "failing": 0, "pending": 0}
    for c in rollup or []:
        if not isinstance(c, dict):
            continue
        if c.get("__typename") == "StatusContext" or ("state" in c and "status" not in c):
            s = str(c.get("state") or "").upper()
            key = ("passing" if s == "SUCCESS" else "pending" if s in ("PENDING", "EXPECTED", "")
                   else "failing")
        else:
            status = str(c.get("status") or "").upper()
            concl = str(c.get("conclusion") or "").upper()
            if status and status != "COMPLETED":
                key = "pending"
            elif concl in ("SUCCESS", "NEUTRAL", "SKIPPED"):
                key = "passing"
            else:
                key = "failing"
        out[key] += 1
    return out


# --- closing claims ------------------------------------------------------------------------------
#
# A comment that SAYS an issue is closed or a PR merged, posted while GitHub says otherwise, is the
# failure this guards: an agent commented "Lukket — rettet i PR #147" and told the person "issuet er
# lukket" with the issue still open and the PR unmerged. The detector is deliberately narrow — a
# false refusal costs a progress comment, so it only fires on a claim ABOUT this issue/PR's state:
#   - the claim word opens the clause ("Closed — …", "Merged in #147", "Mergen er gennemført"),
#   - a subject that names the issue/PR + a copula + the word ("this issue is resolved", "PR #147
#     er merget"),
#   - the word bound to a PR/branch ("merged into beta", "closed via #147", "closing this"),
#   - "… and closed" / "… og lukket".
# Code, URLs and questions are ignored, and any future/conditional/negating word before the claim
# in the same clause ("once #147 is merged", "når PR'en er merget", "not merged") makes it no claim.

_CLOSED_WORDS = r"(?:closed|resolved|lukket|løst)"
_MERGED_WORDS = r"(?:merged|merget|mergede|mergen)"
_SUBJECT = (r"(?:this(?:\s+(?:issue|pr|pull\s+request|ticket))?|it|that|the\s+(?:issue|pr|pull\s+"
            r"request|ticket)|issue|issuet|issuen|sagen|pr(?:'en|-en|en)?|pull\s+request|den|det|"
            r"denne|dette|(?:pr\s+)?#\d+)")
_COPULA = (r"(?:\s+(?:is|was|has\s+been|have\s+been|got|er|blev|er\s+blevet)|['’]s)"
           r"(?:\s+(?:now|also|already|successfully|nu|også|allerede|hermed))?")
_FOLLOW = r"(?:\s*$|\s*[—–:,!(✅]|\s+-(?:\s|$)|\s+(?:in|into|via|by|as|and|now|i|ind|som|og|med|nu|hermed)\b|\s+#)"
_BOUND = r"\s+(?:in|into|to|via|by|i|ind\s+i|på)\s+(?:#\d+|pr\b|pull\b|beta\b|main\b|master\b|develop\b|the\s+\w+\s+branch|branch)"

_NOT_A_CLAIM_BEFORE = re.compile(
    r"\b(?:will|would|once|when|after|before|until|unless|if|can|could|should|shall|may|might|"
    r"must|not|never|pending|awaiting|waiting|ready|about\s+to|going\s+to|to\s+be|i'll|we'll|"
    r"let's|let\s+me|vil|skal|kan|når|efter|før|inden|indtil|hvis|ikke|aldrig|venter|afventer|"
    r"klar|bør|må|bliver)\b|n't\b", re.IGNORECASE)

_PATTERNS = {
    "closed": [
        re.compile(rf"^\W*(?:done\W+|now\W+|nu\W+)?{_CLOSED_WORDS}(?={_FOLLOW})", re.IGNORECASE),
        re.compile(rf"\b{_SUBJECT}{_COPULA}\s+{_CLOSED_WORDS}\b", re.IGNORECASE),
        re.compile(rf"\b{_CLOSED_WORDS}{_BOUND}", re.IGNORECASE),
        re.compile(r"\b(?:closing|lukker)\s+(?:this|it|the\s+issue|as\b|issuet|issuen|sagen|den|"
                   r"det|denne|dette)", re.IGNORECASE),
        re.compile(rf"\b(?:and|og|&)\s+{_CLOSED_WORDS}\b", re.IGNORECASE),
        re.compile(r"\bmark(?:ing|ed)?\s+(?:this|it)\s+as\s+(?:resolved|closed)\b", re.IGNORECASE),
    ],
    "merged": [
        re.compile(rf"^\W*(?:done\W+|now\W+|nu\W+)?(?:{_MERGED_WORDS}(?={_FOLLOW})|mergen\s+"
                   rf"(?:er|blev|gik)\b)", re.IGNORECASE),
        re.compile(rf"\b{_SUBJECT}{_COPULA}\s+{_MERGED_WORDS}\b", re.IGNORECASE),
        re.compile(rf"\b{_MERGED_WORDS}{_BOUND}", re.IGNORECASE),
        re.compile(rf"\b(?:and|og|&)\s+{_MERGED_WORDS}\b", re.IGNORECASE),
    ],
}

_CODE_FENCE = re.compile(r"```.*?```", re.DOTALL)
_INLINE_CODE = re.compile(r"`[^`\n]*`")
_URL = re.compile(r"https?://\S+")
_SLASH_COMMAND = re.compile(r"^\s*/(?:close|merge|reopen|resolve)\b", re.IGNORECASE)


def _clauses(text: str) -> list[str]:
    """Sentences and lines, each without its trailing punctuation; questions are dropped — asking
    whether something is merged claims nothing."""
    out = []
    for m in re.finditer(r"[^.!?;\n]+([.!?;\n]|$)", text):
        body, end = m.group(0).rstrip(".!?;\n").strip(), m.group(1)
        if body and end != "?":
            out.append(body)
    return out


def closing_claims(text: str | None) -> set[str]:
    """The state claims `text` makes about its issue/PR: a subset of {"closed", "merged", "slash"}.
    "slash" is a `/close`-style command — a comment nothing on GitHub reacts to."""
    text = text or ""
    if _SLASH_COMMAND.match(text):
        return {"slash"}
    prose = _URL.sub(" ", _INLINE_CODE.sub(" ", _CODE_FENCE.sub(" ", text)))
    kinds: set[str] = set()
    for clause in _clauses(prose):
        for kind, patterns in _PATTERNS.items():
            if kind in kinds:
                continue
            for pat in patterns:
                m = pat.search(clause)
                if m and not _NOT_A_CLAIM_BEFORE.search(clause[: m.start()]):
                    kinds.add(kind)
                    break
    return kinds


def referenced_numbers(text: str | None) -> list[int]:
    """`#N` references in the prose (code blocks excluded), in order, without repeats."""
    prose = _INLINE_CODE.sub(" ", _CODE_FENCE.sub(" ", text or ""))
    seen: list[int] = []
    for m in re.finditer(r"(?<![\w/])#(\d+)\b", prose):
        n = int(m.group(1))
        if n not in seen:
            seen.append(n)
    return seen
