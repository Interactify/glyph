"""Drive one journey and say what each part did while it ran.

Drives `BrowserTool` DIRECTLY, like `_capture_design` and `_uxwalk_core`, not through an agent
session: a session's BrowserTool is constructed without accounts (`build_registry`, server.py:661)
and cannot sign in at all.

Three outcomes, and the third is the important one. `green` — every assertion held. `red` — an
assertion was checked and failed. `unverifiable` — the harness could not check it: the page would
not load, the environment was unreachable, no carrier was found. A run that could not happen is
never red (spec §8.2); reporting it as red would reject fixes for an outage the fix did not cause."""
from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field

from glyph.journeys.collect import CouldNotRead
from glyph.tools.browser import BrowserArgs

__all__ = ["JourneyResult", "is_development_host", "run_journey"]

_POLL = 0.25            # seconds between re-reads while an assertion's `within` window is open


@dataclass
class JourneyResult:
    name: str
    state: str                                  # "green" | "red" | "unverifiable"
    carrier: str | None = None
    reasons: list[str] = field(default_factory=list)
    timeline: list[dict] = field(default_factory=list)


def _unverifiable(res: JourneyResult, reason: str) -> JourneyResult:
    """Say why, and stop — but never downgrade a red. `unverifiable` is not a soft red, and the
    converse binds just as hard: an assertion that WAS checked and failed is a real finding, and
    `state` is the only field a proposal is keyed on. Overwriting it because a LATER step could not
    run discards that finding entirely, so one flaky step would hide a genuine defect for good."""
    res.reasons.append(reason)
    if res.state != "red":
        res.state = "unverifiable"
    return res


def _hit(observed, part: str, token: str) -> bool:
    """Per part, deliberately. The claim a journey makes is that THIS part saw it; matching the
    whole timeline instead would let the api's own `created renderqueue 4711` satisfy
    `part: render`, and a worker that never picked the job up — the exact defect the journey was
    written to catch — would report green."""
    return any(o.part == part and token in o.line for o in observed)


async def _act(browser, **kw) -> dict:
    """`BrowserTool.run` guards only browser STARTUP: `_navigate` calls `page.goto(..., timeout=
    20000)` unwrapped (browser.py:191), so the likeliest reason a journey cannot run — the dev
    server is not up — arrives as a raise, not as `{"ok": False}`. That is `unverifiable`, which the
    caller can only be told if it comes back as a result. `_capture_design` wraps the same call for
    the same reason (server.py:5046)."""
    try:
        out = await browser.run(BrowserArgs(**kw))
    except Exception as exc:
        return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
    return out if isinstance(out, dict) else {}


async def _read(browser) -> dict:
    return await _act(browser, action="read")


_DEV_HOSTS = ("localhost", "127.0.0.1", "0.0.0.0", "::1", "host.docker.internal")
# Only suffixes that CANNOT name a live machine: `.test` and `.example` are reserved for exactly
# this by RFC 2606, `.localhost` resolves to the loopback by RFC 6761, and `.local` is mDNS
# (RFC 6762) — a name a machine gives itself, which no cloud provider hands out.
_DEV_SUFFIXES = (".test", ".localhost", ".local", ".example")


def is_development_host(url: str) -> bool:
    """A journey clicks Submit on real forms and writes real rows, so it may only ever be pointed at
    a development environment (spec §6, §9). Allowlist, never a denylist: a denylist that misses one
    production hostname is a feature that quietly edits a live database.

    A private-range IP is deliberately NOT accepted — a staging box on the office LAN is somebody's
    real environment, and this rule exists precisely to keep 'nearly local' out. `.internal` is out
    for the same reason and is worth naming, because it reads as ours and is not: AWS names every
    EC2 instance `ip-10-0-1-42.<region>.compute.internal` and GCE names every VM `.internal` too,
    so admitting the suffix admits production."""
    from urllib.parse import urlparse
    host = (urlparse(url if "://" in url else f"http://{url}").hostname or "").lower()
    if not host:
        return False
    return host in _DEV_HOSTS or any(host.endswith(sfx) for sfx in _DEV_SUFFIXES)


async def run_journey(journey, *, browser, base_url: str, observe,
                      carrier=None, account: str = "", judge: bool = True) -> JourneyResult:
    """`browser` is an already-signed-in `BrowserTool`: signing in needs `_sign_in_before`, which
    lives in `server.py`, so the caller does it and passes `account` only so a result can say who
    the run was made as. `observe` returns the `Observation`s collected since the last call, and an
    assertion's `within` is a deadline rather than a sleep: the runner keeps asking until the
    assertion holds or the window closes, so a fast part costs nothing.

    `carrier` is the value, OR a zero-argument callable returning it (or None while it is still
    unknown). The callable is not a convenience: a carrier is by definition the value that DIFFERS
    between two runs (§4.2), so the run carrying it must already have printed something before
    anything can name it — a value bound at call time can never be that run's own carrier. The
    resolver is asked again on every look, which is what lets a `within` window cover discovery as
    well as delivery.

    `judge=False` drives the CONTROL pass: every step is taken and every window is waited out, but
    nothing is checked. It is not an option so much as the only way that pass can exist — a control
    run has no carrier to check against by construction, so judging it stops it at the first
    `saw: carrier` and the run it is meant to be compared with ends up compared against a prefix."""
    res = JourneyResult(name=journey.name, state="green",
                        carrier=None if callable(carrier) else carrier)

    def token_for(e) -> str | None:
        return (carrier() if callable(carrier) else carrier) if e.value == "carrier" else e.value

    def look() -> list:
        """Whatever the parts said since the last call, onto the timeline as it arrives. Raises
        `CouldNotRead` (collect.py) rather than returning `[]` when a part was not READ."""
        fresh = list(observe() or [])
        res.timeline.extend({"part": o.part, "at": o.at, "line": o.line} for o in fresh)
        return fresh

    # Checked before the browser is touched at all: a refusal must not have already loaded a page.
    if not is_development_host(base_url):
        return _unverifiable(res, f"{base_url} is not a development environment — journeys write "
                                  f"real data and only run against localhost, a .test/.localhost "
                                  f"host, or similar")

    for i, step in enumerate(journey.steps):
        where = f"step {i + 1} ({step.action} {step.target!r})"
        if step.action == "goto":
            url = step.target if "://" in step.target else base_url.rstrip("/") + "/" + step.target.lstrip("/")
            page = await _act(browser, action="navigate", url=url)
            if not page.get("ok"):
                return _unverifiable(res, f"{where}: could not load — "
                                          f"{page.get('error') or page.get('status')}")
        else:
            page = await _read(browser)
            if not page.get("ok"):
                return _unverifiable(res, f"{where}: could not read the page to find {step.target!r}")
            # BrowserTool has no selector-, text- or role-based addressing; element_index into the
            # last read is the only handle. Match on the visible name the read already gives us.
            idx = next((e.get("index") for e in page.get("elements") or []
                        if str(e.get("name") or "").strip().lower() == step.target.strip().lower()), None)
            if idx is None:
                return _unverifiable(res, f"{where}: no element named {step.target!r} on {page.get('url')}")
            done = await _act(browser, action=step.action, element_index=idx,
                              text=step.text or None, submit=bool(step.text))
            if not done.get("ok"):
                return _unverifiable(res, f"{where}: the {step.action} did not complete")

        try:
            observed = look()
        except CouldNotRead as exc:
            return _unverifiable(res, f"{where}: {exc}")

        for e in step.expect:
            deadline = time.monotonic() + max(0.0, e.within)
            if not judge:
                # The control pass, which by definition has no carrier: it exists to BE the run the
                # judged one differs from (§4.2), so there is nothing yet for a carrier to differ
                # from. Judging it therefore ends it here — `token_for` answers None and the check
                # below returns `unverifiable` — and every remaining step goes unrun, leaving the
                # judged run to compare itself against a prefix of its own journey. Every token the
                # un-run tail produced then reads as "differs between runs", which is the one clause
                # a carrier is chosen by.
                #
                # The window is still waited out rather than skipped, and that costs the full
                # `within` even when the part answers at once: output the control did not stay to
                # observe is a constant it will not recognise as one, and an unrecognised constant
                # becomes a candidate carrier on the judged run. Longer than the judged window is
                # the safe direction — it can only take candidates AWAY (§4.3 prefers "none" to a
                # guess); shorter invents them.
                while time.monotonic() < deadline:
                    await asyncio.sleep(min(_POLL, max(0.0, deadline - time.monotonic())))
                    try:
                        look()
                    except CouldNotRead as exc:
                        return _unverifiable(res, f"{where}: {exc}")
                continue
            token = token_for(e)
            hit = token is not None and _hit(observed, e.part, token)
            # A part picks work up asynchronously — that IS the premise — so one look at the instant
            # the click returned answers a question the system has not finished answering. `within`
            # keeps looking until the deadline. `absent` waits it out too: there the impatient
            # answer is a false GREEN, since a part that logs the carrier two seconds later has
            # still logged it. (`deadline` is taken above, before the control pass's own wait.)
            while not hit and time.monotonic() < deadline:
                await asyncio.sleep(min(_POLL, max(0.0, deadline - time.monotonic())))
                try:
                    observed += look()
                except CouldNotRead as exc:
                    return _unverifiable(res, f"{where}: {exc}")
                token = token_for(e)         # discovery is one of the things `within` waits for
                hit = token is not None and _hit(observed, e.part, token)
            if token is None:
                # §4.3: no carrier means the cross-service question cannot be answered. Falling back
                # to matching arbitrary log text is exactly the coupling `saw: carrier` avoids.
                return _unverifiable(res, f"{where}: no carrier was found, so `{e.kind}: carrier` "
                                          f"on part {e.part!r} cannot be checked")
            res.carrier = token if e.value == "carrier" else res.carrier
            if e.kind in ("saw", "created") and not hit:
                res.state = "red"
                res.reasons.append(f"{where}: part {e.part!r} never saw {token!r}")
            elif e.kind == "absent" and hit:
                res.state = "red"
                res.reasons.append(f"{where}: part {e.part!r} saw {token!r} and must not have")

    return res
