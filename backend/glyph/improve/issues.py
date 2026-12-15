"""The GitHub issue is Glyph's WORK QUEUE — the durable, reviewable, collaborative view of what the
improve loop is doing, in the place the team already works. Two directions:

  outward — every item the autopilot works on is filed as a bot-authored issue BEFORE execution and
            carries a visible lease label while in flight, so you can see what it's on right now;
  inward  — a human-filed issue is ingested as a Proposal, so it enters the SAME value-prioritised
            queue and the same safety gate as everything Glyph finds itself.

Everything here is pure (formatting, dedup, ingest); the caller (server) owns the RepoManager calls."""
from __future__ import annotations

import hashlib

from glyph.knowledge.improve import Proposal, _sig_similar, _title_sig

_FOOTER = "\n\n---\n🔎 Surfaced by Glyph's improve loop."

#: The lease — visible on GitHub while Glyph holds an item, reconciled at shift start so a crash can't
#: leave a permanent claim. `needs-human` marks an item the gate refused and a person must look at.
LEASE_LABEL = "glyph:in-progress"
NEEDS_HUMAN_LABEL = "glyph:needs-human"
#: Permanent mark on every issue Glyph filed itself. `gh issue list` returns labels but NOT bodies, so
#: this is how the loop recognises its own work cheaply — for dedup (never fuzzy-match onto a human's
#: issue and hijack it) and for the inward ingest.
GLYPH_LABEL = "glyph"
LABEL_COLOURS = {LEASE_LABEL: ("1d76db", "Glyph is working on this right now"),
                 NEEDS_HUMAN_LABEL: ("d93f0b", "Glyph could not land this — needs a human"),
                 GLYPH_LABEL: ("5319e7", "Filed by Glyph's improve loop")}


def label_names(issue: dict) -> list[str]:
    """Label names off a `gh issue list/view` row (labels come back as objects, sometimes as strings)."""
    return [(l.get("name") if isinstance(l, dict) else str(l)) for l in (issue.get("labels") or []) if l]


def is_glyph_authored(body: str) -> bool:
    """Whether an issue came from Glyph's own loop (so the inward ingest never re-adopts its own work)."""
    return _FOOTER.strip() in (body or "")


_SEVERITIES = {"high", "med", "medium", "low"}


def issue_labels(proposal: dict) -> list[str]:
    """Category + severity as real LABELS. They were body text because a `gh --label` for a label the
    repo doesn't have fails the whole create — but the caller now ensures labels first, and labels are
    what GitHub actually filters, sorts and triages on."""
    src = proposal.get("source", {}) or {}
    out = [GLYPH_LABEL]
    cat = (proposal.get("category") or "").strip()
    if cat:
        out.append(f"glyph:{cat}")
    sev = str(src.get("severity") or "").lower()
    if sev in _SEVERITIES:
        out.append(f"severity:{'med' if sev == 'medium' else sev}")
    return out


def code_link(file: str, line, repo_url: str = "", ref: str = "") -> str:
    """A clickable permalink to the exact line, when we know the repo — a reader shouldn't have to go
    hunting for `src/foo.ts:42`. Degrades to plain code formatting when we don't."""
    where = f"{file}:{line}" if line else file
    if not (repo_url and file):
        return f"`{where}`"
    anchor = f"#L{line}" if line else ""
    return f"[`{where}`]({repo_url.rstrip('/')}/blob/{ref or 'HEAD'}/{file}{anchor})"


def _done_when(proposal: dict) -> list[str]:
    """Acceptance criteria — the single thing most missing from a machine-filed issue. These are
    deliberately the SAME bar Glyph's own gate applies, so whoever picks this up (person or agent)
    finishes to one standard rather than two."""
    src = proposal.get("source", {}) or {}
    cat, area = proposal.get("category", ""), (proposal.get("area") or "").strip()
    out: list[str] = []
    if src.get("tool") and src.get("rule_id"):
        # "at this location" is meaningless for a finding with no file — a vulnerable package is
        # reported against the project, not a line.
        at = " at this location" if src.get("file") else ""
        out.append(f"`{src['tool']}` no longer reports `{src['rule_id']}`{at}")
    elif src.get("audit_kind") and src.get("url"):
        out.append(f"the {src['audit_kind']} problem is gone when `{src['url']}` is re-checked")
    elif proposal.get("planned_change"):
        out.append("the change described above is in place")
    if cat == "issue":
        out.append("a test covers the reported behaviour and fails without the fix")
    # `build` joins health/issue here: the gate treats scope as ADVISORY for a compile failure, which
    # is often fixed in a manifest or a shared config rather than the file the compiler named. Asking
    # a reviewer to confirm a boundary the gate deliberately does not enforce sets two standards, and
    # on a PR it directly contradicts the scope note the body already carries.
    if area and cat not in ("health", "issue", "build"):
        out.append(f"the change stays within `{area}`")
    out.append("the full test suite and the build stay green")
    return out


def format_issue(proposal: dict, repo_url: str = "", ref: str = "") -> tuple[str, str]:
    """(title, body) for a GitHub issue. Written to the shape a human maintainer expects: what and why,
    a clickable link to the exact code, the evidence it's real, and explicit acceptance criteria — so
    someone other than Glyph can pick it up and know when they're done."""
    src = proposal.get("source", {}) or {}
    title = _short_title(proposal.get("title") or "Improvement", 120)
    parts: list[str] = []

    if proposal.get("rationale"):
        parts += [proposal["rationale"].strip(), ""]
    if proposal.get("planned_change"):
        parts += ["### Suggested change", proposal["planned_change"].strip(), ""]

    where = ""
    if src.get("file"):
        where = code_link(src["file"], src.get("line"), repo_url, ref)
    elif src.get("url"):
        where = src["url"]
    elif src.get("dep_paths"):
        # A vulnerable package has no file, so this section used to be skipped entirely — leaving the
        # reader with no idea the thing is transitive. The chain IS its location.
        where = "\n".join(f"- `{p}`" for p in src["dep_paths"])
    elif proposal.get("area"):
        where = f"`{proposal['area']}`"
    if where:
        parts += ["### Where", where, ""]

    evidence: list[str] = []
    if src.get("tool") and src.get("rule_id"):
        evidence.append(f"Reported by `{src['tool']}` as `{src['rule_id']}`.")
    if src.get("audit_kind"):
        evidence.append(f"Found by a {src['audit_kind']} check of the running site.")
    if src.get("cves"):
        evidence.append("CVE: " + ", ".join(src["cves"]))
    if src.get("ghsas"):
        evidence.append("Advisories: " + ", ".join(src["ghsas"]))
    for a in (src.get("affected") or []):
        # One line per INSTALLED copy: they are fixed separately, and a reader who sees only the first
        # will fix half the problem and be told it did not work.
        evidence.append(f"Installed `{a['installed']}`"
                        + (f" — needs `{a['needs']}`" if a.get("needs") else "")
                        + (f", via `{a['via']}`" if a.get("via") else ""))
    if src.get("vulnerable_versions"):                     # npm v7 shape carries a range, not copies
        evidence.append(f"Affected versions: `{src['vulnerable_versions']}`")
    for u in (src.get("advisory_urls") or [])[:4]:
        evidence.append(f"Reference: {u}")
    for u in (src.get("research_urls") or [])[:4]:
        evidence.append(f"Reference: {u}")
    if evidence:
        parts += ["### Evidence", *(f"- {e}" for e in evidence), ""]

    parts += ["### Done when", *(f"- [ ] {c}" for c in _done_when(proposal))]
    return title, "\n".join(parts).strip() + _FOOTER


def _short_title(text: str, limit: int) -> str:
    """Trim to `limit` on a WORD boundary. PR #72 shipped as "…(src/app/blog/[slu" — a path sliced in
    half helps nobody, and for these titles the tail that gets cut is the location, which the body
    carries as a proper permalink anyway."""
    t = " ".join((text or "").split())
    if len(t) <= limit:
        return t
    cut = t[:limit - 1]
    if " " in cut:
        cut = cut[:cut.rfind(" ")]
    return cut.rstrip(" .-–—([{/,;:") + "…"


def format_pr(proposal: dict, repo_url: str = "", ref: str = "") -> tuple[str, str]:
    """(title, body) for the PR that delivers a fix.

    The body is built from the gate result this fix actually got. It used to be a fixed string ending
    "Verified by the improvement-loop gate (regression test + full suite + re-scan)" — which was a
    claim rather than evidence, and untrue for every category in at least one clause: the regression
    test only runs on the subjective tier, the finding re-scan only on verifiable, and a `build` fix
    runs neither. A reviewer trusts that sentence, so it has to be the truth or nothing.

    Shares its parts with `format_issue` on purpose: same permalink, same evidence, and a review
    checklist that is the SAME bar the gate applies, so a human and the loop finish to one standard."""
    src = proposal.get("source", {}) or {}
    gate = src.get("last_gate") or {}
    title = "Improve: " + _short_title(proposal.get("title") or "fix", 111)
    parts: list[str] = []

    if proposal.get("rationale"):
        parts += [proposal["rationale"].strip(), ""]
    if proposal.get("planned_change"):
        parts += ["### What changed", proposal["planned_change"].strip(), ""]

    if src.get("file"):
        parts += ["### Where", code_link(src["file"], src.get("line"), repo_url, ref), ""]
    elif proposal.get("area"):
        parts += ["### Where", f"`{proposal['area']}`", ""]

    evidence: list[str] = []
    if src.get("tool") and src.get("rule_id"):
        evidence.append(f"Reported by `{src['tool']}` as `{src['rule_id']}`.")
    if src.get("audit_kind"):
        evidence.append(f"Found by a {src['audit_kind']} check of the running site.")
    if evidence:
        parts += ["### Evidence", *(f"- {e}" for e in evidence), ""]

    lines = _gate_lines(gate)
    if lines:
        parts += ["### Verification", *lines]
        if gate.get("reason"):
            parts += ["", gate["reason"].strip()]
        if gate.get("diff_stat"):
            parts += ["", "```", gate["diff_stat"].strip("\n"), "```"]   # keep its column alignment
        # Nothing above could have come back red. `passed: True` is then a statement about which
        # checks EXIST, not about the fix. The gate already says so in `unverified` — but it said it
        # only to the record, and the record is not what gets merged.
        if gate.get("unverified"):
            parts += ["", "> **Nothing verified this automatically.** " + gate["unverified"].strip()]
        # Say it out loud when the change reaches beyond the file in the title. It is legitimate — a
        # compile error is often fixed in a dependency, and scope is advisory for that reason — but a
        # reviewer opening the PR on the strength of the title should not have to work it out.
        if gate.get("scoped_diff") is False:
            parts += ["", "> This fix reaches beyond the file named above. That is expected for this "
                          "kind of change (a build or cross-cutting fix often lands in a manifest or "
                          "a shared config), so scope is recorded here rather than enforced."]
        parts += [""]

    parts += ["### Review checklist", *(f"- [ ] {c}" for c in _done_when(proposal))]

    issue_no = src.get("issue_number")
    if issue_no:
        parts += ["", f"Closes #{issue_no}"]
    return title, "\n".join(parts).strip() + _FOOTER


def find_duplicate_issue(title: str, open_issues: list[dict]) -> dict | None:
    """The first open issue whose title is a fuzzy match for `title`, or None. Lets us link an existing
    issue instead of filing a duplicate."""
    sig = _title_sig(title)
    for iss in open_issues or []:
        if _sig_similar(sig, _title_sig(iss.get("title", ""))):
            return iss
    return None


# --- progress reports on the issue (the audit trail a human reads) --------------------------------

def _gate_lines(gate: dict) -> list[str]:
    """The gate's layers as the reader sees them — the line a human merges on.

    A layer that LAUNCHED NOTHING is not a tick. `_run_command_checks` returns passed for an empty
    check list, deliberately, so a project with no tests is never falsely REJECTED — which means
    `checks["suite"]` is True both for a suite that ran and was green and for one that does not
    exist. Rendering both as "✅ suite" is how 24 fixes were merged into a repository with no test
    command, each carrying a green suite layer as its evidence. `layers_ran` (execute.py) carries the
    count the runner observed, and a zero is drawn as its own mark instead of a pass.

    What this does NOT cover, and cannot from here:
      * whether the checks that DID run were worth running — a suite whose every test is skipped
        executes, counts 1, and gets an ordinary tick;
      * a gate recorded before `layers_ran` existed, which has no count at all and renders exactly as
        it always did. An absent measurement changes nothing, the same rule `_layer_ran` follows.
    A count of 0 beside a FAILING check is still drawn as a failure: the layer refused the fix, and
    "nothing ran" over a rejection would be the same collapse inverted."""
    gate = gate or {}
    checks = gate.get("checks") or {}
    ran = gate.get("layers_ran") or {}
    out = []
    for name, res in checks.items():
        ok = res.get("ok") if isinstance(res, dict) else bool(res)
        if ok and ran.get(name) == 0:
            out.append(f"- ⚪ {name} — nothing to run in this repository")
        else:
            out.append(f"- {'✅' if ok else '❌'} {name}")
    return out


def delivered_comment(proposal: dict, branch: str = "") -> str:
    """Posted when a fix passed the gate and landed on the autopilot branch — the evidence that the
    work is done and what verified it.

    The opening sentence is a claim, so it has to match the gate. "built and verified" was printed
    over a layer list of green ticks for a repository with no test command and no build command; the
    gate's own `unverified` says when nothing could judge the fix, and the headline now follows it
    rather than asserting past it. `unverified` is set only on a gate that PASSED with nothing that
    could have failed, so a blocked fix (`blocked_comment`) is unaffected, and a gate recorded before
    the key existed keeps the original sentence."""
    src = proposal.get("source", {}) or {}
    gate = src.get("last_gate") or {}
    parts = ["🤖 Glyph built a fix for this — but nothing could verify it automatically."
             if gate.get("unverified") else "🤖 Glyph built and verified a fix for this."]
    if branch:
        parts.append(f"\nDelivered to `{branch}`.")
    lines = _gate_lines(gate)
    if lines:
        parts.append("\n**Verification**\n" + "\n".join(lines))
    if gate.get("unverified"):
        parts.append(f"\n{gate['unverified'].strip()}")
    if src.get("summary"):
        parts.append(f"\n{src['summary']}")
    return "\n".join(parts).strip()


def blocked_comment(proposal: dict) -> str:
    """Posted when the gate refused the fix — says WHY, so a human can pick it up informed."""
    src = proposal.get("source", {}) or {}
    parts = ["🤖 Glyph attempted this but could not land it — handing it back."]
    lines = _gate_lines(src.get("last_gate") or {})
    if lines:
        parts.append("\n**What the gate found**\n" + "\n".join(lines))
    for key, label in (("manual_reason", "Reason"), ("repair_feedback", "Last error")):
        if src.get(key):
            parts.append(f"\n**{label}:** {str(src[key])[:800]}")
    return "\n".join(parts).strip()


# --- inward: a human-filed issue becomes a work item ----------------------------------------------

def issue_proposal_id(slug: str, number) -> str:
    return hashlib.sha1(f"issue|{slug}|{number}".encode("utf-8")).hexdigest()[:16]


def issue_to_proposal(issue: dict, slug: str, issue_url: str = "", area: str = "") -> Proposal | None:
    """Adopt an open, human-filed GitHub issue as a work item so it runs through the SAME prioritisation
    and gate as everything Glyph finds itself. Subjective tier: an issue has no deterministic
    finding-gone oracle, so the human stays the judge of 'fixed'.

    `area` MUST be a real source folder: a subjective proposal with no area has no scope a fix could be
    held to, so `path_for` (improve/dispatch.py) sends it to Plan and autopilot never takes it — an
    unscoped issue would be adopted only to wait for a person. The caller passes the project's primary
    source area; without one there is nothing to scope a fix to, so we decline to adopt the issue at all
    and leave it to a human (or the issue watcher). Returns None for anything unusable."""
    number = issue.get("number")
    title = str(issue.get("title") or "").strip()[:120]
    if number is None or not title or not (area or "").strip():
        return None
    body = str(issue.get("body") or "").strip()
    labels = [(l.get("name") if isinstance(l, dict) else str(l)) for l in (issue.get("labels") or [])]
    return Proposal(
        id=issue_proposal_id(slug, number),
        category="issue", area=area.strip(), title=title,
        rationale=(body[:2000] or "Filed as a GitHub issue."),
        planned_change="Resolve what the issue asks for, then verify it.",
        tier="subjective",
        source={"issue_number": number, "issue_repo": slug, "issue_url": issue_url,
                "from_github": True,
                "severity": "high" if any("bug" in (l or "").lower() for l in labels) else "med",
                "labels": [l for l in labels if l]},
        est_risk="med", status="proposed", found_by="human")
