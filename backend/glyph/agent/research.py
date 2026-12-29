"""Deep research orchestration: clarify → decompose → research each sub-question via a
sub-agent → synthesise → gap-iterate, producing a cited markdown report.
"""
from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import time
from typing import Callable, Optional

from glyph.agent import events as ev
from glyph.agent import offclock
from glyph.agent.offclock import bounded
from glyph.agent.loop import run_agent, _estimate_tokens
from glyph.tools.base import MALFORMED_TOOL_CALL

# Safety nets against an infinite hang in a direct llm.complete (the failure that silently
# stalled a whole deep-research run). The single orchestration calls have no intermediate
# progress, so they keep a plain wall-clock ceiling. A researcher sub-question DOES stream
# progress (search/browse/tokens), so it is bounded by INACTIVITY instead: a slow-but-working
# sub-question is never cut off — only one that goes silent this long is treated as stuck.
from glyph import config as _cfg
_ORCH_TIMEOUT = _cfg.RESEARCH_ORCH_TIMEOUT   # decompose / synthesise / gaps (one llm.complete each)
_SUBQ_INACTIVITY = _cfg.RESEARCH_SUBQ_INACTIVITY   # silence allowed within one sub-question

log = logging.getLogger(__name__)

# The activity clock of the sub-question whose task is running. Sub-questions run CONCURRENTLY, so
# one run-wide clock would let a busy researcher keep a silent one alive for ever. A ContextVar set
# inside each sub-question's own task is inherited by every task that researcher spawns, so any
# progress it reports — however deep in its sub-agent — lands on its own clock and no other.
_subq_clock: contextvars.ContextVar[Optional[dict]] = contextvars.ContextVar(
    "research_subq_clock", default=None)


def note_activity() -> None:
    """Mark progress for the sub-question this code runs under (no-op outside one). Every event a
    research sub-agent forwards calls this; a researcher that does its work without emitting can
    call it too, so the inactivity watchdog does not mistake it for a stall."""
    clock = _subq_clock.get()
    if clock is not None:
        clock["t"] = time.monotonic()


#: How long a cancelled researcher is given to clean up before the watchdog returns without it.
_CLEANUP_WAIT_S = 2.0


class _Stopped(Exception):
    """The run's stop was requested while a watched task ran; the task has been cancelled."""


class _Held:
    """A researcher's model call queued behind a video is not silence: while any of its calls is
    held (offclock.off_the_clock) it reads as active, and the silence counts from when the last
    one got through. A full video holds the server ~6 minutes against 180 s of allowed silence."""

    __slots__ = ("depth", "since")

    def __init__(self) -> None:
        self.depth = 0
        self.since = 0.0

    def pause(self) -> None:
        self.depth += 1

    def resume(self) -> None:
        if self.depth:
            self.depth -= 1
        self.since = time.monotonic()

    def silent_for(self, last_activity: float) -> float:
        return 0.0 if self.depth else time.monotonic() - max(last_activity, self.since)


async def _run_with_inactivity_watchdog(make_task, last_activity, inactivity: float, poll: float = 2.0,
                                        should_stop: Optional[Callable] = None):
    """Run make_task() to completion, cancelling it only if it makes NO progress for `inactivity`
    seconds. `last_activity()` returns the monotonic time of the last progress signal; a task that
    keeps reporting progress is never cancelled — only a genuinely stalled one is. Raises
    asyncio.TimeoutError on a stall so callers can fall back. When `should_stop()` turns true the
    task is cancelled too and `_Stopped` is raised — stop must reach a branch that is still running."""
    held = _Held()
    with offclock.register(held):        # the task copies this context: its gate waits reach `held`
        task = asyncio.create_task(make_task())
    try:
        while True:
            done, _ = await asyncio.wait({task}, timeout=poll)
            if task in done:
                return task.result()
            stopped = bool(should_stop and should_stop())
            if stopped or held.silent_for(last_activity()) > inactivity:
                task.cancel()
                try:
                    await task
                except BaseException:
                    pass
                raise _Stopped() if stopped else asyncio.TimeoutError()
    finally:
        if not task.done():
            task.cancel()
            # Let it finish its own cleanup — a researcher releases its registry (closes its
            # browser) on the way out — before this returns; bounded, so a cleanup that hangs
            # cannot hold the caller.
            await asyncio.wait({task}, timeout=_CLEANUP_WAIT_S)


def research_round(llm, n: int, window: int) -> tuple[int, int]:
    """`(width, per-researcher window)` for a round of `n` sub-questions: at most the `parallel`
    slots of the server the researcher's model runs on (read live, as its limiter does), each
    researcher keeping the window (model_servers.concurrent_budget). A client with no known
    server → one at a time."""
    from glyph.model_servers import concurrent_budget
    return concurrent_budget(getattr(llm, "server", None), n, window,
                             model=getattr(llm, "model", "") or "")


def _measure(emit: Callable, limit: int, *texts: str, label: str = "") -> int:
    """Emit a context-usage reading for an orchestration step that bypasses the agent loop
    (synthesis especially) — so the status bar reflects the REAL peak, not just the small,
    self-resetting per-sub-question contexts. `label` names the phase for the UI."""
    used = _estimate_tokens([{"content": t} for t in texts if t])
    emit(ev.ContextUsage(used=used, limit=limit, label=label))
    return used


def _trim_findings(findings: list[str], limit: int) -> list[str]:
    """Cap the findings fed into synthesis so the prompt can't exceed the context window
    (the overflow that triggered the stall). ~55% of the window goes to the input, leaving
    room for the system prompt and the model's output."""
    budget = max(2000, int(limit * 4 * 0.55))  # chars (~4 chars/token)
    out: list[str] = []
    used = 0
    for f in findings:
        if used >= budget:
            break
        room = budget - used
        if len(f) > room:
            f = f[:room] + "\n…(truncated)"
        out.append(f)
        used += len(f)
    return out

# depth -> (sub-questions, sources per sub-question, gap-iteration rounds)
DEPTH = {
    "hurtig": (3, 3, 1),
    "grundig": (5, 5, 2),
    "udtømmende": (8, 6, 3),
}

# Adaptive scoping: keep asking clarifying questions in rounds (learning from each answer)
# until the model says it has everything — bounded by these safety caps so it can't loop.
SCOPE_MAX_ROUNDS = 4
SCOPE_MAX_Q = 10

# How many PRODUCTIVE searches one researcher sub-agent may run, per depth. This used to be
# `max(3, sources-per-sub-question)` — 5 on the default depth — which conflated two different
# things: sources are what a researcher must end with, searches are the attempts it takes to find
# them, and needing two or three phrasings for one good source is ordinary. Tied together there was
# no slack at all, and since the protocol below asks for "search once, twice at most", a run that
# reached the cap had been reformulating — which a model only does when it is getting nothing back.
#
# What makes a bigger number safe rather than just bigger: the search tool now charges only for
# searches that FOUND something (see glyph/tools/search.py), so a blocked engine can no longer
# spend the budget, and its own attempt ceiling stops a run whose engines never answer. Identical
# queries anywhere in the run are served from a shared cache and are free.
SEARCH_CALLS = {
    "hurtig": 6,
    "grundig": 12,
    "udtømmende": 20,
}
SEARCH_CALLS_DEFAULT = 12

_SCOPE_SYS = (
    "You are about to conduct deep research on the user's topic. Ask the clarifying questions "
    "you need to narrow down and frame the task precisely (e.g. target audience, angle, "
    "purpose, scope, context, what the answer will be used for). Ask only questions that "
    "genuinely change how you approach the task — avoid unnecessary questions. One SHORT question per "
    "line, no numbering. If you already have everything you need, reply with a blank line."
)
_DECOMPOSE_SYS = (
    "Break the research topic into exactly {n} focused, non-overlapping sub-questions that "
    "together cover the topic. One per line, no numbering, no other text."
)
_SYNTH_SYS = (
    "Write a thorough research report in markdown based on the findings. Structure: '## Summary', "
    "then thematic '## sections', and finally '## Sources' that ONLY lists the source URLs "
    "that appear in the findings (no duplicates). Be precise and cite sources."
)
_GAPS_SYS = (
    "Based on the brief and the report so far: list up to {k} important sub-questions that "
    "are still UNANSWERED or weak. One per line, no numbering. If the report is comprehensive, "
    "reply with a blank line."
)


_URL_RE = re.compile(r"https?://\S+")
#: Punctuation that belongs to the sentence, never to the link.
_URL_TRAILING = ".,;:!?\u2026\"'\u00ab\u00bb"


def urls_in(text: str) -> set[str]:
    """Every http(s) URL written in a piece of prose, with the prose's own punctuation trimmed off.
    A trailing `.` or `,` or quote is the sentence's; so is a `)` or `]` with no opener inside the
    URL — but a BALANCED pair is part of the link (`.../Foo_(bar)`), so brackets are counted rather
    than blindly stripped. This is also what makes a markdown `[text](url)` come out clean."""
    out: set[str] = set()
    for raw in _URL_RE.findall(text or ""):
        u = raw
        while u:
            if u[-1] in _URL_TRAILING:
                u = u[:-1]
            elif u[-1] == ")" and u.count(")") > u.count("("):
                u = u[:-1]
            elif u[-1] == "]" and u.count("]") > u.count("["):
                u = u[:-1]
            else:
                break
        if len(u) > len("https://"):
            out.add(u)
    return out


#: How many lines of a scoping reply we look at before filtering. Generous — the cap the USER feels is
#: SCOPE_MAX_Q, applied after the junk is removed, so a preamble can't eat one of their question slots.
_SCOPE_LINES = 40


def askable_question(line: str) -> bool:
    """Is this line something a person can actually answer?

    The scoping model is asked for "one SHORT question per line", but it also writes preambles ("Here
    are my questions:"), sign-offs ("That's all I need."), the occasional leaked thought, and now and
    then a mis-parsed tool call. Each of those was put to the user as a prompt headed "Question — write
    your answer" with nothing in it to answer. Asking a human has NO timeout, so a meaningless prompt
    can hold a whole run.

    A question mark is the rule the system prompt already implies. Being strict costs at most one
    scoping question — a real question phrased as an imperative gets dropped — which is a far better
    trade than a prompt that asks nothing. The `clarify` TOOL applies the junk half of this guard on
    its own input; this is the path that bypasses the tool and calls `asker()` directly."""
    q = (line or "").strip()
    if not q or MALFORMED_TOOL_CALL.search(q):
        return False
    return "?" in q


def _parse_list(text: str, limit: int) -> list[str]:
    items: list[str] = []
    for line in (text or "").splitlines():
        s = line.strip().lstrip("-*0123456789.) ").strip()
        if s:
            items.append(s)
    return items[:limit]


async def _ask_one(llm, system: str, user: str, *, emit: Optional[Callable] = None,
                   timeout: float = _ORCH_TIMEOUT) -> str:
    # The timeout cancels the underlying HTTP call, so a stalled model can't hang the run forever —
    # it raises TimeoutError, which callers turn into a fallback. `asyncio.timeout`, not `wait_for`:
    # on 3.11 `wait_for` swallows a cancel that lands as the call completes (gh-86296).
    async with bounded(timeout):             # not counting a wait at the video gate
        turn = await llm.complete(
            [{"role": "system", "content": system}, {"role": "user", "content": user}], []
        )
    # Count these orchestration calls toward the always-growing token meter too, so it reflects
    # the WHOLE deep research (they bypass run_agent, which is the only other place TokenUsage fires).
    if emit is not None and getattr(turn, "usage", None):
        emit(ev.TokenUsage(prompt=turn.usage.get("prompt", 0), completion=turn.usage.get("completion", 0)))
    return turn.content or ""


async def _scope_questions(brief: str, llm, *, already_asked: list[str] | None = None,
                           limit: int = SCOPE_MAX_Q, emit: Optional[Callable] = None,
                           ctx: str = "") -> list[str]:
    user = brief
    if already_asked:
        user += ("\n\nAlready asked questions (do NOT repeat them; ask only NEW questions "
                 "if something important is still missing):\n"
                 + "\n".join(f"- {q}" for q in already_asked))
    system = f"{ctx}\n\n{_SCOPE_SYS}" if ctx else _SCOPE_SYS
    lines = _parse_list(await _ask_one(llm, system, user, emit=emit), _SCOPE_LINES)
    return [q for q in lines if askable_question(q)][:limit]   # filter BEFORE the cap


async def _decompose(brief: str, n: int, llm, *, emit: Optional[Callable] = None,
                     ctx: str = "") -> list[str]:
    system = f"{ctx}\n\n{_DECOMPOSE_SYS.format(n=n)}" if ctx else _DECOMPOSE_SYS.format(n=n)
    return _parse_list(await _ask_one(llm, system, brief, emit=emit), n)


async def _synthesize(brief: str, findings: list[str], knowledge: str, llm,
                      *, emit: Optional[Callable] = None) -> str:
    parts = [f"BRIEF:\n{brief}", "FINDINGS:\n" + "\n\n".join(findings)]
    if knowledge:
        parts.append("PROJECT KNOWLEDGE:\n" + knowledge)
    return await _ask_one(llm, _SYNTH_SYS, "\n\n".join(parts), emit=emit)


async def _gaps(brief: str, report: str, k: int, llm, *, emit: Optional[Callable] = None,
                ctx: str = "") -> list[str]:
    system = f"{ctx}\n\n{_GAPS_SYS.format(k=k)}" if ctx else _GAPS_SYS.format(k=k)
    return _parse_list(
        await _ask_one(llm, system, f"BRIEF:\n{brief}\n\nRAPPORT:\n{report}", emit=emit), k)


async def deep_research(brief: str, depth: str = "grundig", *, llm, registry_factory: Callable,
                        store, emit: Callable, asker: Optional[Callable] = None,
                        should_stop: Optional[Callable] = None, context_limit: int = 8192,
                        researcher: Optional[Callable] = None,
                        release: Optional[Callable] = None,
                        record: Optional[Callable] = None,
                        subq_inactivity: float = _SUBQ_INACTIVITY,
                        context_block: str = "",
                        delegation: Optional[Callable] = None) -> str:
    """`delegation(title, work)`, when given, runs one sub-question's researcher (`work()`) as its
    own delegation and returns what it found — the engine's, so each researcher has its own row,
    start and end, and its events carry its own id. Called inside that sub-question's own task.
    Without it (a caller with no timeline) the researcher just runs."""
    n_sub, n_src, n_iter = DEPTH.get(depth, DEPTH["grundig"])

    # Every event a sub-agent forwards bumps ITS sub-question's clock (see `_subq_clock`) — the
    # sub-question watchdog reads it, so a researcher that keeps browsing is never interrupted; only
    # true silence trips the timeout. Outside a sub-question this is a plain pass-through.
    _user_emit = emit

    def emit(e):  # noqa: F811 — wrap to record progress, then forward to the real sink
        note_activity()
        _user_emit(e)

    emit(ev.RunStarted(task=brief, model=getattr(llm, "model", "")))

    if asker is not None:
        # Ask in rounds until the model has everything (empty round) or a safety cap trips.
        asked: list[str] = []
        for _ in range(SCOPE_MAX_ROUNDS):
            if len(asked) >= SCOPE_MAX_Q:
                break
            try:
                qs = await _scope_questions(brief, llm, already_asked=asked,
                                            limit=SCOPE_MAX_Q - len(asked), emit=emit,
                                            ctx=context_block)
            except asyncio.TimeoutError:
                # The very first orchestration call stalled (the failure that silently killed a
                # whole run). Don't let it crash the run: skip clarification and research as briefed.
                emit(ev.Notice(message="⏱️ Clarification questions took too long — continuing without "
                                       "them and researching the topic as described."))
                break
            if not qs:
                break  # the model says the scope is clear enough now
            for q in qs:
                ans = await asker(q)
                asked.append(q)
                if ans:
                    brief += f"\n\n[Clarification] {q} → {ans}"
                if len(asked) >= SCOPE_MAX_Q:
                    break

    # Shared across every researcher in this run: identical queries hit SearXNG once (the
    # rest are served from cache), and any URL found anywhere is navigable — so overlapping
    # sub-questions don't re-run the same searches over and over.
    search_cache: dict = {}
    # Seeded with every URL the HUMAN wrote — in the brief, in the project context, or in an answer to
    # a clarification question (the clarify loop above appends those to `brief`). The allowlist exists
    # to stop a researcher citing links it invented; a link handed over by the user is the one link in
    # the run that provably wasn't, and refusing it sent the model off searching for a page it had
    # already been given.
    seen_urls: set = urls_in(brief) | urls_in(context_block)
    search_cap = SEARCH_CALLS.get(depth, SEARCH_CALLS_DEFAULT)
    # The active phase, stamped onto each sub-agent's context_usage so the bar's resets read as
    # "next sub-question started" rather than a glitch. Mutated as the run progresses.
    phase = {"text": ""}
    # The window each researcher of the CURRENT round compacts to: its share of the server's KV
    # pool when several run at once (`research_round`), else the run's whole window.
    sub_window = {"n": context_limit}

    # A URL the user handed over is a legitimate source the protocol below must not talk the model out
    # of — allowing it in the browser is only half the fix if the instructions still say "search first".
    _given_urls_note = (
        (", or one of the URLs the user supplied: " + ", ".join(sorted(seen_urls)[:5]))
        if seen_urls else "")        # capped: a brief full of links must not crowd out the protocol

    if researcher is None:
        async def _research_with(reg, subq: str) -> str:
            # Restrict browsing to URLs the model actually found via search: search records
            # every result URL into the shared set, and the browser refuses to navigate to
            # anything else — so it can't cite invented, dead links.
            _search = reg.get("search")
            if _search is not None:
                _search.seen_urls = seen_urls
                _search.cache = search_cache
                _search.max_calls = search_cap
            _browser = reg.get("browser")
            if _browser is not None:
                _browser.allowed_urls = seen_urls
            captured: list[str] = []

            def sub_emit(e):
                t = getattr(e, "type", None)
                if t == "assistant_message_complete":
                    captured.append(e.content)
                    return  # the sub-agent's "final" is a finding, not a chat message
                if t in ("run_started", "run_finished", "run_error"):
                    return  # sub-run lifecycle (incl. "reached max steps") is internal
                if t == "context_usage" and phase["text"]:
                    e.label = phase["text"]  # name the sub-task so the bar's reset is legible
                emit(e)  # forward live progress only: tool calls, tokens, reasoning, notices

            # subq already includes the context_block prefix (prepended at the call site below).
            # While it runs it holds a sequence on the researcher's server: other runs count it.
            from glyph.model_servers import SERVER_LOAD
            with SERVER_LOAD.branch(getattr(llm, "server", None),
                                    model=getattr(llm, "model", "") or ""):
                transcript = await run_agent(
                  subq + "\n\n"
                  "Follow this protocol EXACTLY:\n"
                  "1) Call 'search' with 2-4 CORE terms — no quotes, no AND/OR, no long sentence. "
                  "If the topic is international, search in English. Usually one search is enough; "
                  "never repeat an identical query. If a search reports that the engines did not "
                  "answer, that is a failure and NOT evidence the topic is empty — try once more "
                  "with different wording, and if it keeps failing, say so in your answer instead "
                  "of writing from memory.\n"
                  "2) Pick 2-3 results and COPY their 'url' field verbatim from the search results. "
                  "NEVER invent a URL, and never guess a link from a title — only use URLs that "
                  "actually appear in the search results" + _given_urls_note + ".\n"
                  "3) Open each source with 'browser' action=navigate and the copied URL. 'navigate' "
                  "returns the full page text, so you must NOT call 'read' afterwards — and NEVER "
                  "call 'read' before you have navigated to a page.\n"
                  "4) Once you have enough from 2-3 sources, finish with a short summary of the "
                  "concrete, factual findings WITH source URLs (no further tool calls).",
                  # generous budget: real multi-source browsing needs room (each navigate+read
                  # is ~2 steps), or the sub-agent hits the cap before it can summarise.
                  llm, reg, sub_emit, max_steps=max(14, n_src * 3), context_limit=sub_window["n"],
                  should_stop=should_stop,
                  extra_system="",
                )
            if captured:
                return captured[-1]
            # the sub-agent may have hit its step cap before a clean final answer —
            # fall back to its last assistant text so the findings aren't lost.
            for m in reversed(transcript):
                c = m.get("content")
                if m.get("role") == "assistant" and isinstance(c, str) and c.strip():
                    return c
            return ""

        async def researcher(subq: str) -> str:  # noqa: F811
            """Own the registry for exactly one sub-question.

            A registry owns a `BrowserTool`, and this sub-agent's whole protocol is to go and open
            pages — so every sub-question that ran held a headful Chromium. The caller knows how to
            let one go (the engine passes `Engine._close_registry_browser`); only here is it known
            WHEN, because only here does a sub-agent end. `release` is optional so a caller that
            builds registries owning nothing needs no teardown."""
            reg = registry_factory()
            try:
                return await _research_with(reg, subq)
            finally:
                if release is not None:
                    await release(reg)

    findings: list[str] = []
    phase["text"] = "Planning"
    try:
        subqs = await _decompose(brief, n_sub, llm, emit=emit, ctx=context_block)
    except asyncio.TimeoutError:
        emit(ev.Notice(message="⏱️ Decomposition took too long — researching the full topic as one."))
        subqs = [brief]
    emit(ev.Notice(message=f"🔬 Decomposed into {len(subqs)} sub-questions"))

    report = ""
    # Poll often enough that stop reaches a running branch within a second.
    _poll = max(0.05, min(1.0, subq_inactivity / 4))
    for rnd in range(n_iter):
        n = len(subqs)
        # Sub-questions are read-only, so a round runs them CONCURRENTLY — as many at once as the
        # researcher's server has parallel slots for (its limiter bounds the model calls
        # anyway; this also bounds the sub-agents, so a big round does not queue every researcher
        # behind the slots and run their inactivity clocks down while they wait).
        width, sub_window["n"] = research_round(llm, n, context_limit)
        slots: list[Optional[str]] = [None] * n       # findings by SUB-QUESTION index
        count = {"running": 0, "done": 0}
        gate = asyncio.Semaphore(width)
        record_lock = asyncio.Lock()

        def _label() -> None:
            phase["text"] = f"Research {count['running']} running · {count['done']}/{n} done"

        async def _progress() -> None:
            # Persist what this round has so far AS EACH sub-question finishes — a crash mid-round
            # keeps the finished ones. Built under the lock from the slots, so every write is in
            # sub-question order and a later write never carries less than an earlier one.
            if record is None:
                return
            async with record_lock:
                done = [s for s in slots if s is not None]
                text = (report + "\n\n" if report else "") + (
                    f"## Research in progress\n\n_{len(done)} of {n} sub-questions done._\n\n"
                    + "\n\n".join(done))
                try:
                    await record(text)
                except Exception:   # noqa: BLE001 — a progress write must not fail the branch
                    log.warning("deep research: progress write failed", exc_info=True)

        async def _one(i: int, q: str) -> None:
            async with gate:
                if should_stop and should_stop():
                    return                            # stopped while waiting for a slot
                count["running"] += 1
                _label()
                emit(ev.Notice(message=f"🔎 Researcher: {q}"))
                # Prepend the context block so ANY researcher (default or injected) sees the
                # project context — the default researcher also receives it via extra_system.
                task_text = (context_block + "\n\n" if context_block else "") + q
                clock = {"t": time.monotonic()}       # this sub-question's own activity clock

                async def _go():
                    _subq_clock.set(clock)            # inherited by every task the researcher spawns
                    if delegation is None:
                        return await researcher(task_text)
                    return await delegation(q, lambda: researcher(task_text))

                try:
                    # Bounded by inactivity, not total time: a sub-question that keeps browsing is
                    # never cut off — only one that goes silent for subq_inactivity seconds is skipped.
                    found = await _run_with_inactivity_watchdog(
                        _go, lambda: clock["t"], subq_inactivity, poll=_poll,
                        should_stop=should_stop)
                except _Stopped:
                    return                            # cancelled by stop: no finding
                except asyncio.TimeoutError:
                    emit(ev.Notice(message=f"⏱️ Sub-question went completely silent (no activity for "
                                           f"~{int(subq_inactivity)}s) — skipping ahead: {q}"))
                    found = "_(no findings — sub-question stalled)_"
                except Exception as exc:  # noqa: BLE001 — one branch's failure is its own finding
                    # It used to crash the whole run with a traceback; now it is this branch's finding,
                    # so the traceback must still reach the server log or a real bug goes unseen.
                    log.warning("deep research: sub-question %r failed", q, exc_info=True)
                    why = str(exc)[:300]
                    emit(ev.Notice(message=f"⚠️ Sub-question failed ({why}) — skipping ahead: {q}"))
                    found = f"_(no findings — sub-question failed: {why})_"
                finally:
                    count["running"] -= 1
                slots[i] = f"### {q}\n{found}"
                count["done"] += 1
                _label()
            await _progress()

        tasks = [asyncio.create_task(_one(i, q)) for i, q in enumerate(subqs)]
        try:
            await asyncio.gather(*tasks)
        finally:
            # A cancelled run (or a bug) must not leave researchers running behind it.
            for t in tasks:
                if not t.done():
                    t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        findings.extend(s for s in slots if s is not None)

        phase["text"] = "Syntese"
        emit(ev.Notice(message="🧩 Syntetiserer…"))
        trimmed = _trim_findings(findings, context_limit)
        knowledge = store.render_context()
        _measure(emit, context_limit, brief, *trimmed, knowledge, label="Syntese")  # real synthesis load
        try:
            report = await _synthesize(brief, trimmed, knowledge, llm, emit=emit)
        except asyncio.TimeoutError:
            emit(ev.Notice(message="⏱️ Synthesis took too long — saving the raw findings instead."))
            report = ("## Summary\n\n_Synthesis was interrupted (timeout). Raw findings below._\n\n"
                      + "\n\n".join(trimmed))
        if record is not None:
            await record(report)  # persist the report NOW — survives a later crash/kill
        if rnd + 1 >= n_iter or (should_stop and should_stop()):
            break
        phase["text"] = "Finding gaps"
        try:
            subqs = await _gaps(brief, report, n_sub, llm, emit=emit, ctx=context_block)
        except asyncio.TimeoutError:
            break  # gap-finding stalled → treat the report as complete
        if not subqs:
            break

    slug = "".join(c if c.isalnum() else "-" for c in brief.lower())[:40].strip("-") or "research"
    rdir = store.project_dir / "research"
    rdir.mkdir(parents=True, exist_ok=True)
    path = rdir / f"{slug}-{time.strftime('%Y%m%d-%H%M%S')}.md"
    path.write_text(report, encoding="utf-8")
    emit(ev.Notice(message=f"📄 Rapport gemt: {path}"))

    emit(ev.AssistantMessageComplete(content=report))
    emit(ev.RunFinished())
    return report
