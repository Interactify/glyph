"""The Steward's standup: when a shift ends, summarise what it did and — crucially — what now needs
the human. An accountable employee PUSHES a status, it doesn't only expose feeds. Pure `summarize_shift`
so it's testable; the server posts it to the activity feed. The notification a shift used to push
went to the morning digest (improve/digest.py): a digest of the night, not a stream.
Deterministic (no LLM) so it's cheap and fully transparent."""
from __future__ import annotations


def summarize_shift(proposals: list[dict], autopilot: dict) -> dict:
    """A shift report from the proposal ledger + the autopilot counters. Returns {summary, needs_you[],
    counts}. `needs_you` is the human's action list — empty means nothing is waiting."""
    from glyph.improve.dispatch import path_for

    def n(**pred) -> int:
        return sum(1 for p in proposals if all(p.get(k) == v for k, v in pred.items()))

    def plan_done(p: dict) -> bool:
        return p.get("status") == "delivered" and bool((p.get("source") or {}).get("plan_done"))

    fixed = int(autopilot.get("fixed") or 0)
    failed = int(autopilot.get("failed") or 0)
    # On the autopilot branch, awaiting your merge. A finding whose PLAN finished is `delivered` too
    # (improve/dispatch.py settle_planned_findings), but it has no branch to merge — not counted.
    delivered = sum(1 for p in proposals if p.get("status") == "delivered" and not plan_done(p))
    review = n(category="initiative", status="review")      # features built, awaiting accept/reject
    needs_manual = n(status="needs_manual")
    rejected = n(status="failed")
    health = n(category="health", status="proposed")
    # In ship mode a passed fix never rests at `delivered` — it becomes `merged` or, when the base
    # moved under it, `pr_open`. That is the ONE state a shift can end in that genuinely requires a
    # person, and it was counted nowhere: an overnight shift could leave three PRs open across three
    # repositories with an empty "waiting for you" and no notification pushed.
    pr_open = n(status="pr_open")
    merged = n(status="merged")
    # Too large for one pull request: autopilot never takes these, so without a line here they wait
    # in silence. Pressing Plan is the person's decision.
    to_plan = sum(1 for p in proposals if p.get("status") == "proposed" and path_for(p) == "plan")

    needs_you: list[str] = []
    if pr_open:
        needs_you.append(f"{pr_open} PR(s) opened but not merged — review and merge them on GitHub")
    if delivered:
        needs_you.append(f"{delivered} fix(es) on the improve/autopilot branch — merge or open a PR when ready")
    if review:
        needs_you.append(f"{review} initiative(s) built and ready for your review (accept / reject)")
    if rejected:
        needs_you.append(f"{rejected} fix(es) were gate-rejected — see why, retry, or take over")
    if needs_manual:
        needs_you.append(f"{needs_manual} item(s) need a human (e.g. a major dependency upgrade)")
    if health:
        needs_you.append(f"{health} product-audit finding(s) waiting to be worked")
    if to_plan:
        needs_you.append(f"{to_plan} finding(s) too large for one pull request — Plan them")

    # `merged` is a LEDGER total, not this shift's. Appending it to a sentence about this shift read
    # as "3 landed tonight" and grew every night: by night ten a shift that merged one announced 34.
    # It stays in `counts` for anything that wants the standing figure.
    summary = f"Shift done — {fixed} delivered" + (f", {failed} couldn't be verified" if failed else "")
    return {"summary": summary, "needs_you": needs_you,
            "counts": {"fixed": fixed, "failed": failed, "delivered": delivered, "review": review,
                       "needs_manual": needs_manual, "health": health, "pr_open": pr_open,
                       "merged": merged, "to_plan": to_plan}}

