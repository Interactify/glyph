"""A document is verified claim by claim, in code, and its findings go back to the agent.

Session 6bacac55…, delegation verify-6069a675… (2026-10-16): the document verifier APPROVED an upgrade
plan after checking "a fair sample". It called an invented Laravel 9 claim well-founded because the
call sites existed. It doubted a correct "98 tests" from a grep, where a command in the project's
container lists 98. Its findings never reached the main agent: only a REJECTED is fed back.

Design: docs/superpowers/specs/2026-10-17-document-claim-ledger-design.md
"""
import json

import pytest

from glyph.agent.claims import (Ledger, LedgerReport, containers_near, run_document_passes)
from glyph.agent.llm import AssistantTurn, ToolCall
from glyph.agent.loop import run_agent
from glyph.builtin.tools import FilesTool
from glyph.tools.base import ToolRegistry

PLAN = """# Upgrade plan

Intro: the app runs Laravel 8 on PHP 7.4.

## Packages

Drop the hand registration in config/app.php:108 for Madzipper.
At L9 public_path() moves to storage_path('app/public').

## Baseline

The suite has 98 tests, all green.

## Estimate

This takes 3 days; the biggest risk is auth0.

1. Do step one first.
Written 2026-10-16 at 18:16.
"""


def _ledger(tmp_path, text=PLAN):
    doc = tmp_path / "UPGRADE.md"
    doc.write_text(text)
    return Ledger.from_paths([str(doc)]), str(doc)


# ── what "every claim" means is decided by code ─────────────────────────────────────────────────

def test_the_checklist_holds_every_reference_version_and_number_and_no_noise(tmp_path):
    led, _ = _ledger(tmp_path)
    texts = {a.text for a in led.anchors()}
    assert {"config/app.php:108", "L9", "Laravel 8", "PHP 7.4", "98", "3 days"} <= texts
    # headings, the ordered-list marker, the date and the time are not claims to check
    assert not texts & {"1", "2026-10-16", "18:16", "10", "16"}


def test_a_quote_that_is_not_in_the_document_is_refused(tmp_path):
    led, _ = _ledger(tmp_path)
    claim, why = led.record({"quote": "The suite has 120 tests", "kind": "runtime",
                             "status": "confirmed", "source": "phpunit --list-tests",
                             "evidence": "120"})
    assert claim is None and "not in the document" in why


def test_a_dependency_claim_cannot_be_confirmed_from_the_apps_own_code(tmp_path):
    led, _ = _ledger(tmp_path)
    quote = "At L9 public_path() moves to storage_path('app/public')."
    claim, why = led.record({"quote": quote, "kind": "dependency", "status": "confirmed",
                             "source": "app/Services/ProjectService.php:79",
                             "evidence": "public_path(\"projects/\")"})
    assert claim is None and "authoritative" in why
    claim, why = led.record({"quote": quote, "kind": "dependency", "status": "contradicted",
                             "source": "docs/laravel-upgrade/9.x.md",
                             "evidence": "no mention of public_path or storage_path"})
    assert claim is not None and claim.id == "C1"


def test_a_count_needs_a_command_and_a_judgement_is_never_confirmed(tmp_path):
    led, _ = _ledger(tmp_path)
    _, why = led.record({"quote": "The suite has 98 tests", "kind": "runtime",
                         "status": "contradicted", "source": "tests/Feature",
                         "evidence": "grep found 164 @test"})
    assert "command" in why
    _, why = led.record({"quote": "This takes 3 days", "kind": "judgement", "status": "confirmed",
                         "source": "-", "evidence": "-"})
    assert "judgement" in why
    ok, _ = led.record({"quote": "This takes 3 days", "kind": "judgement", "status": "judgement"})
    assert ok is not None


# ── (a) the whole document, against the right sources, until it is all covered ─────────────────

def _record_all_wrong(led):
    led.record({"quote": "config/app.php:108 for Madzipper", "kind": "code", "status": "contradicted",
                "source": "config/app.php:177", "evidence": "line 108 is 'faker_locale'; Madzipper is "
                "on 177 and 227"})
    led.record({"quote": "At L9 public_path() moves to storage_path('app/public').",
                "kind": "dependency", "status": "contradicted", "source": "docs/laravel-upgrade/9.x.md",
                "evidence": "the 9.x guide says nothing about public_path"})
    led.record({"quote": "The suite has 98 tests", "kind": "runtime", "status": "contradicted",
                "source": "docker exec app vendor/bin/phpunit --list-tests",
                "evidence": "Tests: 97"})


async def test_a_false_version_claim_a_wrong_count_and_a_wrong_line_come_out_contradicted(tmp_path):
    led, _ = _ledger(tmp_path)
    briefs = []

    async def run_pass(brief, checklist, recheck_ids):
        briefs.append(brief)
        if len(briefs) == 1:
            _record_all_wrong(led)     # the first pass leaves the intro and the estimate unchecked
        else:
            led.record({"quote": "the app runs Laravel 8 on PHP 7.4", "kind": "code",
                        "status": "confirmed", "source": "composer.json", "evidence": "laravel/framework ^8"})
            led.record({"quote": "This takes 3 days; the biggest risk is auth0.", "kind": "judgement",
                        "status": "judgement"})
        return "done"

    await run_document_passes(led, run_pass, budget_chars=100_000)
    assert len(briefs) == 2                         # missing coverage → another pass, not a verdict
    assert "Laravel 8" in briefs[1] and "98" not in briefs[1].split("CHECKLIST")[-1]
    assert {c.quote[:12] for c in led.contradicted()} == {"config/app.p", "At L9 public", "The suite ha"}
    assert led.approved() is False
    report = LedgerReport.of(led)
    assert str(report).strip().splitlines()[-1] == "REJECTED"


async def test_what_stays_uncovered_is_said_never_passed_as_checked(tmp_path):
    led, _ = _ledger(tmp_path)

    async def run_pass(brief, checklist, recheck_ids):
        _record_all_wrong(led) if not led.entries else None
        return "done"

    await run_document_passes(led, run_pass, budget_chars=100_000, extra_passes=2)
    unchecked = [c for c in led.entries.values() if c.kind == "unchecked"]
    assert unchecked and all(c.status == "could_not_check" for c in unchecked)
    assert any("Laravel 8" in c.quote for c in unchecked)


async def test_a_long_document_is_split_into_passes_that_fit_the_window(tmp_path):
    body = "".join(f"## Part {i}\n\nStep {i} touches app/F{i}.php:{i + 10} and takes {i + 20} minutes.\n\n"
                   for i in range(40))
    led, _ = _ledger(tmp_path, "# Long\n\n" + body)
    sizes = []

    async def run_pass(brief, checklist, recheck_ids):
        sizes.append(len(brief))
        for a in checklist:
            line = led.docs[a.doc].lines[a.line - 1]
            led.record({"quote": line.strip(), "kind": "code", "status": "confirmed",
                        "source": "app/x.php", "evidence": "ok"})
        return "done"

    await run_document_passes(led, run_pass, budget_chars=1500)
    assert len(sizes) >= 3 and max(sizes) < 1500 * 3  # several small passes, each bounded
    assert led.uncovered() == [] and led.approved() is True


def test_containers_near_the_project_are_found_from_docker_itself():
    ps = ("acme-php-fpm\t/w/sol/api\nglyph-searxng\t\nother\t/elsewhere/x\n")
    mounts = {"acme-php-fpm": "/w/sol/api -> /application"}
    hint = containers_near(["/w/sol/site", "/w/sol"], ps, lambda name: mounts.get(name, ""))
    assert "acme-php-fpm" in hint and "/application" in hint
    assert "glyph-searxng" not in hint and "other" not in hint


# ── (c) a rebuttal reaches the re-check, which re-checks only what is disputed ─────────────────

async def test_a_rebuttal_with_evidence_is_rechecked_and_closes_the_entry(tmp_path):
    led, path = _ledger(tmp_path)
    led.record({"quote": "The suite has 98 tests", "kind": "runtime", "status": "contradicted",
                "source": "grep -c @test", "evidence": "164"})
    led.record({"quote": "the app runs Laravel 8 on PHP 7.4", "kind": "code", "status": "confirmed",
                "source": "composer.json", "evidence": "^8"})
    led.attach_rebuttals("C1: rebut — `docker exec php vendor/bin/phpunit --list-tests` lists 98 "
                         "tests; grep counts helpers and commented tests")
    again = led.recheck()
    briefs = []

    async def run_pass(brief, checklist, recheck_ids):
        briefs.append((brief, set(recheck_ids)))
        again.record({"id": "C1", "kind": "runtime", "status": "confirmed",
                      "source": "docker exec php vendor/bin/phpunit --list-tests",
                      "evidence": "98 tests listed"})
        return "done"

    await run_document_passes(again, run_pass, budget_chars=100_000, extra_passes=0)
    brief, ids = briefs[0]
    assert ids == {"C1"} and "phpunit --list-tests` lists 98" in brief
    assert "Laravel 8 on PHP 7.4" not in brief.split("RE-CHECK")[-1].split("CHECKLIST")[0]
    assert again.entries["C1"].status == "confirmed" and again.entries["C2"].status == "confirmed"
    assert not again.contradicted()


def test_an_entry_whose_text_was_edited_is_dropped_and_its_new_text_is_checked_again(tmp_path):
    led, path = _ledger(tmp_path)
    led.record({"quote": "config/app.php:108 for Madzipper", "kind": "code", "status": "contradicted",
                "source": "config/app.php", "evidence": "177/227"})
    with open(path, "w") as f:
        f.write(PLAN.replace("config/app.php:108", "config/app.php:177,227"))
    again = led.recheck()
    assert "C1" not in again.entries
    assert any(a.text == "config/app.php:177,227" for a in again.uncovered())


# ── the loop: findings go back whatever the verdict; a cap hands the rest to the person ─────────

class ScriptedLLM:
    def __init__(self, turns):
        self.turns, self.calls, self.seen = list(turns), 0, []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        self.seen.append([dict(m) for m in messages])
        turn = self.turns[min(self.calls, len(self.turns) - 1)]
        self.calls += 1
        return turn


def _doc_run(tmp_path, replies):
    doc = tmp_path / "PLAN.md"
    files = FilesTool()
    files.base_dir = str(tmp_path)
    write = AssistantTurn(content="", tool_calls=[ToolCall("w", "files", json.dumps(
        {"action": "write", "path": str(doc), "content": PLAN}))])
    return doc, ToolRegistry([files]), ScriptedLLM([write] + [AssistantTurn(content=r, tool_calls=[])
                                                             for r in replies])


async def test_an_approving_verdict_with_findings_still_feeds_them_back(tmp_path):
    doc, reg, llm = _doc_run(tmp_path, ["Reviewed.", "C1 cannot be checked from here; left as is.",
                                        "Done."])
    calls = []

    async def verifier(messages, **kw):
        calls.append(kw)
        led = kw["recheck"].recheck() if kw.get("recheck") else Ledger.from_paths([str(doc)])
        if not kw.get("recheck"):
            led.record({"quote": "The suite has 98 tests", "kind": "runtime",
                        "status": "could_not_check", "evidence": "host php is broken"})
            led.record({"quote": "the app runs Laravel 8 on PHP 7.4", "kind": "code",
                        "status": "confirmed", "source": "composer.json", "evidence": "^8"})
        rep = LedgerReport.of(led)
        return led.approved(), rep

    out = []
    await run_agent("Review the plan", llm, reg, out.append, verifier=verifier)
    told = "\n".join(str(m.get("content", "")) for m in llm.seen[2])
    assert "C1" in told and "98 tests" in told and "rebut" in told   # fed back although approved
    assert len(calls) == 2 and calls[1]["recheck"] is not None
    notices = [e.message for e in out if e.type == "notice"]
    assert any("could not check" in n.lower() and "98 tests" in n for n in notices)


async def test_a_rebuttal_in_the_reply_reaches_the_recheck_and_the_work_surfaces(tmp_path):
    rebut = "C1: rebut — `vendor/bin/phpunit --list-tests` in the container lists 98 tests."
    doc, reg, llm = _doc_run(tmp_path, ["Reviewed.", rebut])
    seen = []

    async def verifier(messages, **kw):
        led = kw.get("recheck")
        if led is None:
            led = Ledger.from_paths([str(doc)])
            led.record({"quote": "The suite has 98 tests", "kind": "runtime", "status": "contradicted",
                        "source": "grep -c @test tests", "evidence": "164"})
        else:
            seen.append(led.entries["C1"].rebuttal)
            led = led.recheck()
            led.record({"id": "C1", "kind": "runtime", "status": "confirmed",
                        "source": "docker exec php vendor/bin/phpunit --list-tests", "evidence": "98"})
        return led.approved(), LedgerReport.of(led)

    out = []
    await run_agent("Review the plan", llm, reg, out.append, verifier=verifier)
    assert seen and "lists 98 tests" in seen[0]
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert final == rebut


async def test_after_the_round_cap_open_contradictions_go_to_the_person(tmp_path):
    doc, reg, llm = _doc_run(tmp_path, ["Reviewed."] * 8)
    asked = []

    async def verifier(messages, **kw):
        led = kw.get("recheck")
        led = Ledger.from_paths([str(doc)]) if led is None else led.recheck()
        if "C1" in led.entries:
            led.record({"id": "C1", "kind": "code", "status": "contradicted",
                        "source": "config/app.php", "evidence": "line 108 is faker_locale"})
        else:
            led.record({"quote": "config/app.php:108 for Madzipper", "kind": "code",
                        "status": "contradicted", "source": "config/app.php",
                        "evidence": "line 108 is faker_locale"})
        return led.approved(), LedgerReport.of(led)

    async def escalate(feedback, **kw):
        asked.append(str(feedback))
        return "stop"

    out = []
    await run_agent("Review the plan", llm, reg, out.append, verifier=verifier,
                    on_verify_escalate=escalate)
    assert len(asked) == 1 and "config/app.php:108" in asked[0]
    fed = sum("Concrete" not in str(m.get("content", "")) and "rebut" in str(m.get("content", ""))
              for m in llm.seen[-1] if m.get("role") == "user")
    assert fed == 2                                  # two rounds back to the agent, then the person
    final = next(e.content for e in reversed(out) if e.type == "assistant_message_complete")
    assert "NOT" in final and "config/app.php:108" in final


# ── the engine: a document verification runs as ledger passes with the `claims` tool ───────────

import pytest_asyncio

from glyph.agent.engine import Engine
from glyph.agent.verification import NoVerdict
from glyph.knowledge.store import KnowledgeStore
from glyph.persistence.db import Database
from glyph.tools.shell import ShellTool


@pytest_asyncio.fixture
async def db(tmp_path):
    d = await Database.connect(str(tmp_path / "t.db"))
    try:
        yield d
    finally:
        await d.close()


class LedgerJudge:
    """Records one claim per line of the plan that holds a checklist item, then says it is done."""

    def __init__(self, record=True, last="done"):
        self.record, self.last = record, last
        self.prompts, self.tools = [], []

    async def complete(self, messages, tools, on_token=None, on_reasoning=None, should_stop=None):
        prompt = "\n".join(str(m.get("content", "")) for m in messages)
        self.prompts.append(prompt)
        self.tools.append([t["function"]["name"] for t in (tools or [])])
        if self.record and len(self.prompts) == 1:
            entries = [
                {"quote": "the app runs Laravel 8 on PHP 7.4", "kind": "code", "status": "confirmed",
                 "source": "composer.json", "evidence": "laravel/framework ^8.0"},
                {"quote": "config/app.php:108 for Madzipper", "kind": "code",
                 "status": "contradicted", "source": "config/app.php:177",
                 "evidence": "108 is faker_locale"},
                {"quote": "At L9 public_path() moves to storage_path('app/public').",
                 "kind": "dependency", "status": "could_not_check",
                 "evidence": "no upgrade guide in reach"},
                {"quote": "The suite has 98 tests", "kind": "runtime", "status": "confirmed",
                 "source": "docker exec php vendor/bin/phpunit --list-tests", "evidence": "98"},
                {"quote": "This takes 3 days; the biggest risk is auth0.", "kind": "judgement",
                 "status": "judgement"},
            ]
            return AssistantTurn(content="", tool_calls=[ToolCall("c1", "claims", json.dumps(
                {"entries": entries}))])
        return AssistantTurn(content=self.last, tool_calls=[])


async def _verifier(db, tmp_path, judge, limit=262_144):
    await db.create_project("p1", "P")
    await db.create_session("s1", "p1", "S")
    store = KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))
    out = []
    engine = Engine(db=db, llm_factory=lambda model=None: judge,
                    registry_factory=lambda store=None, disabled=None: ToolRegistry(
                        [FilesTool(), ShellTool()]),
                    store_factory=lambda pid: store, broadcast=lambda d: None)
    site = tmp_path / "site"
    site.mkdir(exist_ok=True)
    v = engine._make_verifier(project_id="p1", session_id="s1", store=store, main_model="m",
                              disabled_tools=set(), limit=limit, sub_cap=8, emit=out.append,
                              work_dir=str(site))
    return v, out


async def test_the_engine_verifies_a_document_through_the_ledger(db, tmp_path):
    _led, path = _ledger(tmp_path)
    judge = LedgerJudge()
    verify, out = await _verifier(db, tmp_path, judge)
    ok, report = await verify([{"role": "user", "content": "Review the plan"}],
                              changed=(path,), kind="document")
    assert "claims" in judge.tools[0]
    first = judge.prompts[0]
    assert "CHECKLIST" in first and "config/app.php:108" in first
    assert "262,144" in first and "fair sample" not in first and "is small" not in first
    assert isinstance(report, LedgerReport)
    assert ok is False                                       # C2 is contradicted
    assert [c.id for c in report.ledger.contradicted()] == ["C2"]


async def test_a_document_verifier_that_records_nothing_has_no_verdict_whatever_it_says(db, tmp_path):
    _led, path = _ledger(tmp_path)
    verify, out = await _verifier(db, tmp_path, LedgerJudge(record=False, last="Looks fine.\nAPPROVED"))
    ok, report = await verify([{"role": "user", "content": "Review the plan"}],
                              changed=(path,), kind="document")
    assert ok is False and isinstance(report, NoVerdict)


# ═══ what the first live run showed (2026-10-17, 60 minutes, stopped unfinished) ══════════════

async def test_the_checklist_puts_references_and_versions_before_plain_numbers(tmp_path):
    led, _ = _ledger(tmp_path, "# Plan\n\nThe guide lists 12 steps.\n\nSee app/Kernel.php:37 for L9.\n")
    got = []

    async def run_pass(brief, checklist, ids):
        got.append((brief, [a.text for a in checklist]))
        return "done"

    await run_document_passes(led, run_pass, budget_chars=100_000, extra_passes=0)
    brief, order = got[0]
    assert order.index("app/Kernel.php:37") < order.index("12")
    assert brief.index("app/Kernel.php:37") < brief.index("`12`")


def test_a_count_of_the_document_itself_is_checked_in_the_document():
    from glyph.agent.verification import DOCUMENT_VERIFICATION_PLAYBOOK as P
    assert "the document itself" in P and "read it there once" in P


def test_an_entry_without_a_quote_or_an_id_says_which_is_missing(tmp_path):
    led, _ = _ledger(tmp_path)
    claim, why = led.record({"kind": "code", "status": "confirmed", "source": "config/app.php:177",
                             "evidence": "MadzipperServiceProvider"})
    assert claim is None and "id" in why and "not in the document" not in why


async def test_a_judge_cannot_read_secret_files(tmp_path):
    from glyph.tools.shell import ShellArgs, ShellTool
    (tmp_path / ".env").write_text("DB_PASSWORD=hunter2\n")
    (tmp_path / ".env.example").write_text("DB_PASSWORD=\n")
    sh = ShellTool()
    sh.cwd = str(tmp_path)
    sh.secrets_closed = True
    for cmd in ("cat .env", "PW=$(grep DB_PASSWORD .env | cut -d= -f2); echo ok",
                f"sed -n 1p {tmp_path}/.env", "cat ~/.ssh/id_ed25519"):
        r = await sh.run(ShellArgs(command=cmd))
        assert r.get("denied") and "hunter2" not in r.get("stdout", ""), cmd
    r = await sh.run(ShellArgs(command="cat .env.example"))
    assert not r.get("denied") and "DB_PASSWORD=" in r["stdout"]
    files = FilesTool()
    files.base_dir = str(tmp_path)
    files.secrets_closed = True
    out = await files.run(files.args_model(action="read", path=str(tmp_path / ".env")))
    assert out["ok"] is False and "hunter2" not in json.dumps(out)


def test_every_judge_is_wired_with_secrets_closed(tmp_path):
    from glyph.tools.shell import ShellTool
    reg = ToolRegistry([FilesTool(), ShellTool()])
    engine = Engine.__new__(Engine)
    engine.process_manager = None
    engine._wire_judge(reg, project_id="p", session_id="s", work_dir=str(tmp_path))
    assert reg.get("shell").secrets_closed is True and reg.get("files").secrets_closed is True


async def test_passes_stop_when_the_budget_is_spent_and_say_what_was_left(tmp_path):
    led, _ = _ledger(tmp_path)
    runs = []

    async def run_pass(brief, checklist, ids):
        runs.append(1)
        led.record({"quote": "config/app.php:108 for Madzipper", "kind": "code",
                    "status": "contradicted", "source": "config/app.php:177", "evidence": "x"})
        return "done"

    await run_document_passes(led, run_pass, budget_chars=100_000, keep_going=lambda: not runs)
    assert len(runs) == 1                                  # no extra pass once the budget is spent
    left = [c for c in led.entries.values() if c.kind == "unchecked"]
    assert left and all("time" in c.evidence for c in left)


def test_the_budget_grows_with_the_checklist_and_is_bounded():
    from glyph.agent.claims import document_budget_s
    assert document_budget_s(10) < document_budget_s(200) <= 3600
    assert document_budget_s(0) >= 600


async def test_the_ledger_is_saved_as_it_grows(db, tmp_path):
    _led, path = _ledger(tmp_path)
    saved = []

    class Peeking(LedgerJudge):
        async def complete(self, messages, tools, **kw):
            if len(self.prompts) == 1:          # the claims were recorded on the first turn
                rows = await db.conn.execute_fetchall("SELECT result FROM delegation")
                saved.extend(r[0] for r in rows)
            return await super().complete(messages, tools, **kw)

    verify, out = await _verifier(db, tmp_path, Peeking())
    await verify([{"role": "user", "content": "Review the plan"}], changed=(path,), kind="document")
    assert any("C2" in (s or "") and "contradicted" in (s or "") for s in saved), saved
