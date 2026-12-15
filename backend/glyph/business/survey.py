"""A survey on the person's rhythm: the task a `survey` run is given, built in CODE.

What the Improve tab's Scan, Audit site, Walk the site, Design review and Review area buttons did,
on the rhythm the person set in words ("check the site every night, the payment flow first"). The
run is unattended, may not write code (engine SURVEY_BLOCKED, `files` read-only), runs the product
checks through `product_check` — the same code the buttons ran — reviews the areas the person named,
and files what it finds with `propose_improvements`, each finding saying what it serves. Every model
finding passes the second check before it is listed; the morning digest reports the night.

The checks that look at the running product are listed only when the project has a surface (or a
preview URL) to look at: a task that asks for them anyway would only collect "why not" answers.
"""
from __future__ import annotations

SURVEY_INSTRUCTION = """Survey this project — nobody is watching this run, so decide on your own \
evidence and say what you could not settle.

{checks}
Then review the code of the areas below with `files` and `code_search`: read the code, and look for \
defects, costs, and what stands between the product and what its website promises.
File what you found with `propose_improvements`, in ONE call. Each finding cites its file and a \
literal quote from it, and says what it SERVES: a promise's claim id from `business_picture` \
(action=read), an active requirement, or the defect or cost its evidence shows. A finding that \
serves nothing is not worth the person's time — leave it out.

CONTENT RULE — this is a real business: never propose content that speaks for an identifiable real \
customer (no client names or logos, testimonials, quotes, reviews, ratings, awards, press mentions, \
or figures presented as results for a named customer). Example work is written as ARCHETYPES.

End with a short list: what each check reported, what you filed, and what you could not check."""

#: The checks a survey runs, in order. `needs_surface`: it looks at the running product.
SURVEY_CHECKS = (("scan", False, "the code scanners"),
                 ("audit", True, "links, SEO, accessibility and page weight of the running site"),
                 ("uxwalk", True, "each route of the running site, reviewed"))


def survey_task(words: str, focus: str = "", *, has_surface: bool = True) -> str:
    """The whole task of one survey run: the checks it runs (the product checks only when there is
    a running product to look at), the rhythm it came from, and the areas the person named first."""
    lines = []
    n = 0
    for kind, needs_surface, what in SURVEY_CHECKS:
        if needs_surface and not has_surface:
            continue
        n += 1
        lines.append(f"{n}. `product_check` kind={kind} — {what}. Pass the rhythm's words as its quote.")
    if not has_surface:
        lines.append("(This project has no surface or preview URL, so the running site is not "
                     "audited or walked — say so in your report.)")
    checks = "Run these checks first, one at a time:\n" + "\n".join(lines) + "\n"
    out = SURVEY_INSTRUCTION.format(checks=checks)
    words = " ".join((words or "").split()).replace('"', "'")
    out += f"\n\nRhythm: \"{words}\""
    focus = " ".join((focus or "").split())
    if focus:
        out += f"\nThe person's focus — review these areas first: {focus}"
    else:
        out += "\nNo area was named: review the areas where the checks found the most."
    return out
