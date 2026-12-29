"""The behaviours: every rule the loop adds to a conversation, by name.

Each one exists because a model failed a certain way, and until they had names nobody could list
them, see which one spoke, or price them. Here each is an entry — what failure it is for, where in a
run it fires, which model bundles carry it, and when it should NOT be there — and the loop says them
through `speak()`, which tags the text with the name and emits `BehaviourSpoke`.

`text` is what the MODEL is told, so it is what a behaviour costs: the fixed text, or for one with
live parts the template with `{placeholders}` where those parts go. A behaviour that tells the model
nothing (a notice to the person) has `text=""` and costs no prompt tokens. `cost()` prices it from
that text; for a `dynamic` one the fixed part is only a floor, and what it really cost is on each
`BehaviourSpoke` it emitted.

A bundle is the set of behaviours a model tier carries (`carried`); `bundle_for` is the one place a
tier becomes a bundle. The loop asks the bundle, not the model's size, whether a behaviour applies —
every one it says goes through one gate that leaves out what the bundle does not carry — and a
bundle that drops a `required` one is refused.

The engine says things to the model too, between runs: a nudge that sends the work back, the plan
review's problems, the verdict a plan leaf is retried with. Those arrive as the next run's task,
so they fire `before_run` and are said with `tagged_task()`, which tags them the same way.

Guards that answer inside a tool result (`repeat_skip` and the browser caps) are not user turns:
their text stays in the result, untagged, and `spoke()` records that they spoke.

Behaviours that depend only on the run's counters live on a hook (hooks.py) as small objects at the
bottom of this file — `read_loop` and `quiet_stretch` so far. The rest are still said from inside
the loop, where they read its locals.

See docs/harness.md, "Behaviours and plugins" and law 9: guards compensate for a weak model, so
they scale with the model — `bundles` is where that becomes explicit.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import TYPE_CHECKING, Callable, Literal, get_args

from glyph.agent import events as ev
from glyph.agent.plan_guard import COMPONENTS_NUDGE, ENGINE_LANGUAGE_NUDGE, PLAN_NUDGE, SCOPE_NUDGE
from glyph.improve.usertest import COVERAGE_NUDGE

if TYPE_CHECKING:
    from glyph.agent.hooks import TurnState

Hook = Literal["before_run", "before_turn", "after_tool_result", "before_final_answer", "after_run"]
HOOKS: tuple[str, ...] = get_args(Hook)

#: The model tiers. A bundle is the set of behaviours a tier carries (`carried`); the tier in force is
#: `large` for a large-tier model (agent/run_models.large_tier), else `small`.
BUNDLES: tuple[str, ...] = ("small", "large")
_BOTH = frozenset(BUNDLES)


def bundle_for(large: bool) -> str:
    """The bundle in force for a model tier — the one place that decision is made."""
    return "large" if large else "small"


@dataclass(frozen=True)
class Behaviour:
    name: str                 # snake_case, unique
    purpose: str              # one sentence: what failure it exists for
    hook: Hook                # where it belongs (where it fires today)
    bundles: frozenset[str]   # subset of {"small", "large"}
    avoid_when: str           # one sentence: when NOT to have it
    required: bool = False    # safety that no bundle may drop
    test: str = ""            # pytest node id proving it fires
    text: str = ""            # what the model is told (template for live parts); "" = nothing
    dynamic: bool = False     # what it says has live parts: `text` is only the fixed part, a floor
    in_result: bool = False   # its words ride inside a tool result, untagged, not a message of their own


# ── What each behaviour says. Byte-for-byte what the loop said before it had names. ──────────────

HANDED_OFF = (
    "What you just started is queued behind THIS reply: it cannot begin until you stop. Your turn "
    "ends now and no tools are available. In one or two sentences and in the person's language, "
    "tell them what was started and that it begins when this reply ends. It has NOT run yet: say "
    "nothing about what it will contain or produce, and do not call it written, ready or done — "
    "say no more than the tool's `note`.")

READ_LOOP = (
    "You have made the same call several times in a row. Stop, or change approach.")


def no_final_answer_text(cut_off: bool) -> str:
    return ("You did not give a final answer"
            + (" — you ran out of space while thinking" if cut_off else "")
            + ". Give a short, final answer to the user based on the results above.")


CLAIMED_WITHOUT_TOOL = (
    "Your reply reports work as done — changed, fixed, run or verified — but no tool "
    "has run in this task, so nothing was done or checked here. If the task asks for "
    "that work, do it now with your tools and then report what actually happened. If "
    "the work was done earlier in the conversation, say that plainly and do not "
    "present it as done or verified now. Never report work you have not done.")

CUT_OFF = (
    "Your answer was cut off mid-sentence — you ran out of space while writing it. "
    "Continue from where it stopped: make the call you were about to make, or give "
    "your complete answer.")

def verify_rejected_retry_text(feedback: str) -> str:
    return ("Verification REJECTED the work again. You have been granted more attempts. "
            "Concrete findings:\n" + feedback + "\nFix them thoroughly and finish again.")


def verify_findings_text(findings: str) -> str:
    return ("Verification of the document is not finished: these claims need your answer.\n\n"
            + findings)


def verify_rejected_text(feedback: str) -> str:
    return ("Verification REJECTED the work. Concrete findings:\n" + feedback +
            "\nFix them and finish again.")


def plan_continue_text(milestone_id: str, milestone_title: str) -> str:
    return (f"The approved Living Plan still has unfinished milestones and pause between "
            f"milestones is OFF. Do not pause to ask for confirmation — continue immediately with "
            f"milestone `{milestone_id}` ({milestone_title}). If you are genuinely blocked on "
            f"missing credentials or a decision only the user can make, state the exact blocker "
            f"clearly; otherwise start executing `{milestone_id}` now.")


REPEAT_SOFT = (
    "You have run this same call a few times. If that is a re-check after a change, that is "
    "fine; if not, stop, or change approach.")

REPEAT_SKIP = (
    "You have already run exactly this call and got the same result, so it was not run "
    "again. Stop, or change approach.")

CACHED_REPEAT_READ = (
    "You have already run this call; the result is earlier in the conversation. "
    "Do NOT repeat it — use what you have, read OTHER files/sources if needed, "
    "or give your final answer now.")

BROWSER_FAILED_THRICE = (
    "This exact browser call has already failed 3 times, so it was not sent again. Stop, or "
    "change approach.")


def find_miss_cap_text(misses) -> str:
    return (f"{misses} different phrases were not on this page, and it has "
            "not loaded again or changed since. This find was NOT run, so its words are unchecked. "
            "Stop, or change approach.")


def same_input_cap_text(act, times) -> str:
    return (f"You have sent exactly this {act} {times} times since the code last changed, so it "
            "was not sent again. Whatever this input was meant to check has NOT been verified by "
            "it. Stop, or change approach.")


def no_progress_text(fingerprint, n) -> str:
    return (f"You have tried '{fingerprint}' {n} times without success. "
            "Stop, or change approach.")


DELIBERATING = (
    "Several turns in a row have ended with neither a tool call nor an answer. Stop, or "
    "change approach.")

#: Said once, at the moment a run first cuts a tool result down to a headline + recall id — not in
#: every prompt from the start, where it cost tokens on runs that never truncate anything. The
#: `recall` tool is exposed at the same moment (it is outside every core).
RECALL_NOTE = ("To save space, a tool result was just shown truncated — a headline followed by a "
               "recall id — and older ones may be too. If you need the details from such a result, "
               "call `recall(id)` to retrieve the full content.")

#: Asked when a run folds (loop._fold_run): the model's answer replaces the turns between the task
#: and the last few, so it is written as a handoff to itself.
FOLD_PROMPT = (
    "The context window is nearly full, so everything above after the task is about to be replaced "
    "by a note you write now. Write it as a handoff to yourself so the work continues without a gap: "
    "what is done and verified; every file you created or changed and what it is for; the current "
    "state, including what is broken, unverified or half-done; measurements, decisions and facts you "
    "will need again; what you were doing at the very end and the exact next steps. Be specific — "
    "paths, names, numbers, commands. Do not call any tools. Reply with the note only.")


def fold_note_text(steps: int, note: str) -> str:
    return (f"{steps} earlier steps of this run were condensed to fit the context window. Your "
            f"handoff note follows; the steps after it are unchanged. Continue the work from where "
            f"it stands.\n\n{note}")


def leaf_retry_text(feedback: str) -> str:
    return f"PREVIOUS ATTEMPT FAILED — fix this:\n{feedback}"


def coordinator_revision_text(note: str, failed: str = "") -> str:
    """What a plan leaf is told when the coordinator revised its task: that it was revised, and the
    instruction. That an attempt failed is said only when one did (`failed`, its recorded reason) —
    a task revised before it ever ran is not told about an attempt that never happened."""
    head = ("Glyph's coordinator revised this task after its previous attempt failed:\n"
            f"{failed}\n" if failed else "Glyph's coordinator revised this task.\n")
    return f"{head}For this attempt: {note}"


# ── The catalogue ─────────────────────────────────────────────────────────────────────────────────

_LOOP_TESTS = "tests/backend/test_agent_loop.py::"
_FINISH_TESTS = "tests/backend/test_it_finishes_what_you_asked.py::"
_ENDING_TESTS = "tests/backend/test_ending_guards.py::"
_ENGINE_TESTS = "tests/backend/test_behaviours_engine.py::"

_ENTRIES: tuple[Behaviour, ...] = (
    Behaviour(
        name="read_loop", hook="before_turn", bundles=_BOTH, text=READ_LOOP,
        purpose="A model re-issuing the same call in a row (re-listing the root over and over) "
                "spins to max_steps instead of concluding from what it already has.",
        avoid_when="When the repeat is a legitimate re-check after the workspace changed — a "
                   "capable model repeating a call is usually re-verifying a fix, not stuck.",
        test=_LOOP_TESTS + "test_a_repeated_call_is_told_it_is_repeating"),
    Behaviour(
        name="recall_note", hook="before_turn", bundles=_BOTH, text=RECALL_NOTE,
        purpose="A model shown a result cut down to a headline and recall id does not know it can "
                "fetch the rest.",
        avoid_when="When nothing in the run was ever truncated, or no recall tool exists — saying "
                   "it in every prompt from the start cost tokens on runs that never truncate.",
        test="tests/backend/test_tools_on_demand.py::"
             "test_f_the_first_truncated_result_exposes_recall_and_says_how_to_use_it"),
    Behaviour(
        name="compaction", hook="before_turn", bundles=_BOTH,
        purpose="A run whose older tool results fill the window would be rejected by the "
                "provider; they are trimmed to headlines with recall ids and the person is told once.",
        avoid_when="When trimming would take what the model is acting on — the most recent results "
                   "are protected, and a run that still does not fit is split instead.",
        test="tests/backend/test_compact_before_split.py::"
             "test_a_leaf_compacts_before_it_gives_up_and_splits"),
    Behaviour(
        name="fold", hook="before_turn", bundles=_BOTH, required=True, text=FOLD_PROMPT, dynamic=True,
        purpose="Trimming leaves every turn in place, so a long run still grows until the provider "
                "rejects it; the model writes a handoff note that replaces the turns between the "
                "task and the last few, and a rejected prompt is folded and asked again.",
        avoid_when="When the run has fewer turns than it keeps — there is nothing between the task "
                   "and the tail to fold — or a split is armed, which fires first.",
        test="tests/backend/test_fold.py::"
             "test_a_run_that_outgrows_its_window_folds_and_carries_on"),
    Behaviour(
        name="over_budget", hook="before_turn", bundles=_BOTH,
        purpose="A run whose bulk cannot be compacted (the task, call arguments, assistant turns) "
                "grew in silence until the provider refused it.",
        avoid_when="When the context window is unknown — with no limit there is no budget to be "
                   "over, and it is deliberately a notice, never a stop.",
        test="tests/backend/test_context_stop_conditions.py::"
             "test_it_says_so_when_the_prompt_is_over_budget_and_cannot_be_trimmed"),
    Behaviour(
        name="quiet_stretch", hook="before_turn", bundles=_BOTH,
        purpose="A run can make new, successful, useless calls for ever, and every other guard "
                "keys on repetition or failure.",
        avoid_when="For runs whose job is to answer rather than act, and it is never said to the "
                   "model — a long investigation that legitimately reads and reads must not be "
                   "steered, hurried or capped.",
        test=_FINISH_TESTS + "test_a_long_stretch_that_changes_nothing_tells_the_person"),
    Behaviour(
        name="deliberating", hook="before_turn", bundles=_BOTH, text=DELIBERATING,
        purpose="A model that keeps turning without acting — empty turns, or calls that were all "
                "skipped as repeats — heads for the unproductive-turn circuit breaker.",
        avoid_when="Before a streak exists — a single empty turn with no work is surfaced honestly "
                   "rather than pushed, and it is said once per streak.",
        test="tests/backend/test_loop_circuit_breaker.py::test_nudge_injected_at_loop_nudge"),
    Behaviour(
        name="no_final_answer", hook="before_final_answer", bundles=_BOTH, dynamic=True,
        text=no_final_answer_text(False),
        purpose="A reasoning model spends its whole budget on chain-of-thought, or goes quiet after "
                "tool use, and the empty turn would be faked as a finished answer.",
        avoid_when="When the empty turn follows no work, no cut-off and no reasoning — that is "
                   "surfaced honestly as no answer instead of being pushed.",
        test=_LOOP_TESTS + "test_empty_final_after_tools_is_nudged_for_an_answer"),
    Behaviour(
        name="claimed_without_tool", hook="before_final_answer", bundles=_BOTH,
        text=CLAIMED_WITHOUT_TOOL,
        purpose="A reply reports work as changed, fixed or verified in a run where no tool ran, and "
                "the verification gate never sees it because nothing changed on disk.",
        avoid_when="When the run must be read as written (the verifier, plan mode) or the claim "
                   "follows real work in this run — it only fires on a run with zero tool calls.",
        test=_ENDING_TESTS
        + "test_a_claim_of_work_from_a_run_with_no_tool_call_is_pushed_back_and_not_shown"),
    Behaviour(
        name="cut_off", hook="before_final_answer", bundles=_BOTH, text=CUT_OFF,
        purpose="An answer truncated mid-sentence by the output limit would surface as the "
                "finished answer.",
        avoid_when="Only when a truncated reply is acceptable as it stands — a cut-off answer is "
                   "incomplete whether or not a tool ran first.",
        test=_FINISH_TESTS + "test_an_answer_cut_off_mid_sentence_is_continued"),
    Behaviour(
        name="verify_rejected_retry", hook="before_final_answer", bundles=_BOTH, required=True,
        dynamic=True,
        text=verify_rejected_retry_text("{feedback}"),
        purpose="After the person grants more attempts at escalation, the model must be given the "
                "verifier's findings again or the granted rounds fix nothing in particular.",
        avoid_when="Never while a verifier gates the run — it fires only when the person chose "
                   "Retry at escalation, and without it the granted rounds run blind.",
        test=_LOOP_TESTS + "test_verify_escalation_retry_grants_more_attempts"),
    Behaviour(
        name="verify_findings", hook="before_final_answer", bundles=_BOTH, required=True,
        dynamic=True,
        text=verify_findings_text("{findings}"),
        purpose="A document's verifier records every claim; the contradicted and uncheckable ones "
                "must reach the model whatever the verdict, to be fixed or rebutted with evidence — "
                "an approval used to surface the answer while its findings reached only the UI.",
        avoid_when="When the deliverable is not a document (code keeps tests and builds as its "
                   "gates), or when there is no independent verifier.",
        test="tests/backend/test_document_claim_ledger.py::"
             "test_an_approving_verdict_with_findings_still_feeds_them_back"),
    Behaviour(
        name="verify_rejected", hook="before_final_answer", bundles=_BOTH, required=True,
        dynamic=True,
        text=verify_rejected_text("{feedback}"),
        purpose="An artefact-producing run that the independent verifier rejected must fix the "
                "concrete findings before it may surface — self-testing does not bypass it.",
        avoid_when="When there is no independent verifier (sub-agents) — then the run's own "
                   "report is the answer.",
        test=_LOOP_TESTS + "test_verifier_gates_surfacing_and_loops_on_rejection"),
    Behaviour(
        name="plan_continue", hook="before_final_answer", bundles=_BOTH,
        dynamic=True,
        text=plan_continue_text("{milestone_id}", "{milestone_title}"),
        purpose="An approved Living Plan with pause_between_milestones OFF stopped after finishing "
                "one milestone and politely asked whether to start the next instead of continuing.",
        avoid_when="When pause_between_milestones is ON, when all milestones are done, or after "
                   "already nudging once on the same unchanged milestone so a real blocker stops.",
        test="tests/backend/test_living_plan.py::"
             "test_living_plan_auto_continues_across_milestones_when_pause_is_off"),
    Behaviour(
        name="repeat_soft", hook="after_tool_result", bundles=frozenset({"large"}),
        text=REPEAT_SOFT,
        purpose="A capable model repeating a call is usually re-verifying a fix, so the call is "
                "dispatched anyway with one reminder instead of being blocked.",
        avoid_when="On a small model, which gets the hard repeat skip instead — the change-aware "
                   "breaker still hard-stops a genuine world-unchanged runaway either way.",
        test=_LOOP_TESTS + "test_large_model_dispatches_repeat_with_soft_nudge"),
    Behaviour(
        name="repeat_skip", hook="after_tool_result", bundles=frozenset({"small"}), in_result=True,
        text=REPEAT_SKIP,
        purpose="A small model re-sending the exact same call loops without progress, so the call "
                "is not re-run and it is told to choose something else.",
        avoid_when="On a capable model, where a repeated call is usually a re-check after a fix — "
                   "inform, don't block.",
        test=_LOOP_TESTS + "test_large_model_off_still_blocks_repeat"),
    Behaviour(
        name="cached_repeat_read", hook="after_tool_result", bundles=_BOTH, in_result=True,
        text=CACHED_REPEAT_READ,
        purpose="An idempotent read repeated would re-append its whole result, bloating the "
                "context until it overflows the window.",
        avoid_when="For stateful reads such as scroll and screenshot, whose answer changes between "
                   "calls — those are never counted as repeats.",
        test=_LOOP_TESTS + "test_repeated_search_serves_cache_not_a_skip"),
    Behaviour(
        name="browser_failed_thrice", hook="after_tool_result", bundles=_BOTH, in_result=True,
        text=BROWSER_FAILED_THRICE,
        purpose="The page version moves with every successful input, so the same failing browser "
                "call between working key presses escaped the ordinary repeat guard.",
        avoid_when="When the call is different — only the exact call failing a third time is the "
                   "same mistake, and anything else on the page is still sent.",
        test="tests/backend/test_the_browser_reads_a_page_like_a_person.py::"
             "test_a_failing_click_between_working_key_presses_is_stopped"),
    Behaviour(
        name="find_miss_cap", hook="after_tool_result", bundles=_BOTH, in_result=True,
        dynamic=True,
        text=find_miss_cap_text("{misses}"),
        purpose="A model searching one unchanged page for phrase after phrase that is not there "
                "never looks at what the page does say.",
        avoid_when="After the page loaded again, the project changed or new input was sent — the "
                   "misses belong to that page state and a miss never halts the run.",
        test="tests/backend/test_the_browser_is_a_whole_browser.py::"
             "test_many_different_words_missing_on_one_unchanged_page_are_bounded_without_a_stuck_halt"),
    Behaviour(
        name="same_input_cap", hook="after_tool_result", bundles=_BOTH, in_result=True,
        dynamic=True,
        text=same_input_cap_text("{action}", "{times}"),
        purpose="Input that advances the page is never skipped as a repeat, so the same click or "
                "key could be sent for ever while the code is unchanged.",
        avoid_when="After a real change to the code — then the same click is a re-test of the fix "
                   "and the count starts over.",
        test="tests/backend/test_the_browser_reads_a_page_like_a_person.py::"
             "test_the_same_input_without_end_is_stopped"),
    Behaviour(
        name="no_progress", hook="after_tool_result", bundles=_BOTH, dynamic=True,
        text=no_progress_text("{fingerprint}", "{n}"),
        purpose="The model keeps hammering the same failing action (one coarse fingerprint) "
                "without changing strategy.",
        avoid_when="When the failures are different errors after real progress — the count decays "
                   "when the workspace advances, and a probe that answers 'not found' is not counted.",
        test=_LOOP_TESTS + "test_noprogress_nudge_injected_into_messages"),
    # ── Said by the engine between runs: each arrives as the next run's task ──
    Behaviour(
        name="scope_incomplete", hook="before_run", bundles=_BOTH, text=SCOPE_NUDGE,
        purpose="A run that started scoping a project and stopped with dimensions still missing "
                "would leave planning to begin from half a scope.",
        avoid_when="When scoping never started (a run that is not planning) or is already complete, "
                   "and never past its attempt cap or once the person stopped the session.",
        test=_ENGINE_TESTS + "test_an_unfinished_scope_is_sent_back_tagged"),
    Behaviour(
        name="engine_language", hook="before_run", bundles=_BOTH, text=ENGINE_LANGUAGE_NUDGE,
        purpose="A game-engine project whose scripting choice was never recorded gets planned "
                "without knowing which language the person allows.",
        avoid_when="When the project is not on an engine with that choice, or the technology "
                   "dimension already records it.",
        test=_ENGINE_TESTS
        + "test_an_engine_project_without_its_language_choice_is_sent_back_tagged"),
    Behaviour(
        name="usertest_coverage", hook="before_run", bundles=_BOTH, text=COVERAGE_NUDGE,
        purpose="A user test that opened more pages than it interacted with walked the site rather "
                "than testing it, and the instruction alone did not stop that.",
        avoid_when="Outside a user-test session, or when the browser's own record shows it drove "
                   "the pages it opened.",
        test=_ENGINE_TESTS + "test_a_user_test_that_only_looked_is_sent_back_tagged"),
    Behaviour(
        name="plan_missing", hook="before_run", bundles=_BOTH, text=PLAN_NUDGE,
        purpose="A run that scoped everything, or was asked to plan, ended without writing a task "
                "tree and would silently finish with no plan.",
        avoid_when="When a tree already exists or scoping is unfinished, and never in a "
                   "project-build phase whose deliverable is not the tree.",
        test=_ENGINE_TESTS + "test_a_scoped_run_that_wrote_no_tree_is_sent_back_tagged"),
    Behaviour(
        name="components_missing", hook="before_run", bundles=_BOTH, text=COMPONENTS_NUDGE,
        purpose="A project-build run in its components phase ended without writing the component "
                "boundaries that phase exists to produce.",
        avoid_when="In any other phase — ordering a later phase's deliverable here is how the code "
                   "once contradicted the skill it drives.",
        test=_ENGINE_TESTS + "test_a_build_that_wrote_no_components_is_sent_back_tagged"),
    Behaviour(
        name="plan_review_rejected", hook="before_run", bundles=_BOTH, dynamic=True,
        text="{problems}",
        purpose="A task tree the plan review rejected must go back to the planner with the concrete "
                "gaps, or it re-plans blind and the app declares a bad plan ready.",
        avoid_when="When the review passes, or after the three-attempt cap on the same unresolved "
                   "problems — further runs would only repeat the rejected tree.",
        test=_ENGINE_TESTS + "test_a_tree_the_plan_review_rejected_is_sent_back_tagged"),
    Behaviour(
        name="leaf_retry_feedback", hook="before_run", bundles=_BOTH, required=True, dynamic=True,
        text=leaf_retry_text("{feedback}"),
        purpose="A plan task whose attempt was rejected is run again, and without the verdict the "
                "retry repeats the same attempt.",
        avoid_when="Never on a retry — a rejected verdict must reach the model on every tier; a "
                   "first attempt has no verdict to carry.",
        test=_ENGINE_TESTS + "test_a_plan_leaf_is_retried_with_its_failed_verdict_tagged"),
    Behaviour(
        name="coordinator_revision", hook="before_run", bundles=_BOTH, required=True, dynamic=True,
        text=coordinator_revision_text("{note}"),
        purpose="A task the coordinator revised runs again, and without its instruction the next "
                "attempt repeats what the coordinator found wrong.",
        avoid_when="On any attempt but the first after the revise — the instruction is said once, "
                   "then a rejected verdict (leaf_retry_feedback) speaks for later retries.",
        test=_ENGINE_TESTS + "test_a_revised_plan_leaf_hears_the_coordinators_instruction_tagged"),
    Behaviour(
        name="handed_off", hook="after_tool_result", bundles=_BOTH, required=True,
        text=HANDED_OFF,
        purpose="A tool queued this session's next run behind the turn that called it; every step "
                "the turn took after it was spent waiting on itself (23d42a01: three minutes of "
                "`sleep`, then the work built twice).",
        avoid_when="Never — the turn ends in code either way; this only asks for its closing line, "
                   "with no tools on offer.",
        test="tests/backend/test_plan_self_deadlock.py::"
             "test_the_23d42_sequence_ends_the_turn_refuses_the_run_and_queues_one_item"),
    Behaviour(
        name="subagent_report", hook="before_turn", bundles=_BOTH, required=True, dynamic=True,
        text="Sub-agent finished: {task}\nStatus: {status}\n{report}\nStill running: {n}",
        purpose="A delegate returns at once and its sub-agent runs in the background; without its "
                "report the model never learns what the sub-agent found.",
        avoid_when="Never — a background sub-agent's report is the only way its work reaches the "
                   "model; it is said once per sub-agent, at the turn boundary after it ends.",
        test="tests/backend/test_background_loop.py::"
             "test_four_delegates_in_four_replies_run_at_once_and_each_report_is_heard"),
)

CATALOGUE: dict[str, Behaviour] = {}
for _b in _ENTRIES:
    if _b.name in CATALOGUE:
        raise ValueError(f"behaviour {_b.name!r} is catalogued twice")
    CATALOGUE[_b.name] = _b


def _tagged(name: str, text: str) -> str:
    return f"[Glyph · {name}]\n{text}"


_PLACEHOLDER = re.compile(r"\{[a-z_]+\}")


def cost(b: Behaviour) -> int:
    """What behaviour `b` adds to the prompt when it speaks, in the same chars/4 tokens its
    BehaviourSpoke carries: the tagged message `speak()` builds, or the bare words a tool result
    carries, or 0 for a notice. For a dynamic one, the fixed part alone (placeholders cost nothing) —
    a floor; what it really cost is on each BehaviourSpoke."""
    if not b.text:
        return 0
    text = _PLACEHOLDER.sub("", b.text) if b.dynamic else b.text
    return len(text if b.in_result else _tagged(b.name, text)) // 4


def check_bundle(bundle: str) -> None:
    """Raise if `bundle` drops a required behaviour. A required one is safety no bundle may drop
    (a rejected verdict must reach the model on every tier) — so an unknown bundle, which carries
    nothing, is refused too."""
    dropped = [b.name for b in CATALOGUE.values() if b.required and bundle not in b.bundles]
    if dropped:
        raise ValueError(f"bundle {bundle!r} drops required behaviour(s): {', '.join(dropped)}")


def carried(bundle: str) -> frozenset[str]:
    """The names of the behaviours `bundle` carries. Refuses a bundle that drops a required one."""
    check_bundle(bundle)
    return frozenset(b.name for b in CATALOGUE.values() if bundle in b.bundles)


def listing(bundle: str) -> list[dict]:
    """Every catalogued behaviour, what it costs when it speaks, and whether `bundle` carries it."""
    return [{"name": b.name, "purpose": b.purpose, "hook": b.hook, "bundles": sorted(b.bundles),
             "avoid_when": b.avoid_when, "required": b.required, "dynamic": b.dynamic,
             "cost": cost(b), "active": bundle in b.bundles}
            for b in CATALOGUE.values()]


def speak(messages: list[dict], name: str, text: str, emit: Callable) -> None:
    """Say `text` to the model as behaviour `name`: one tagged user message, and an event saying so.

    An unknown name raises KeyError before anything is said — a rule the catalogue does not know
    cannot be listed, priced or turned off, so it may not speak."""
    if name not in CATALOGUE:
        raise KeyError(f"no behaviour named {name!r} in the catalogue")
    content = _tagged(name, text)
    messages.append({"role": "user", "content": content})
    emit(ev.BehaviourSpoke(name=name, tokens=len(content) // 4))


def fold_request() -> dict:
    """The question a fold asks: FOLD_PROMPT, tagged as behaviour `fold`. Sent once and never kept
    in the run's prompt — the answer is — so no event prices it."""
    return {"role": "user", "content": _tagged("fold", FOLD_PROMPT)}


def fold_said(steps: int, note: str, emit: Callable) -> list[dict]:
    """What a fold leaves in place of the turns it condensed: behaviour `fold`'s one tagged user
    message, and an event saying so. `speak()` appends to the end; this message REPLACES a stretch
    of the run (loop._fold_run puts it there), so it is built here, as `tagged_task` is for a run
    that has not started."""
    content = _tagged("fold", fold_note_text(steps, note))
    spoke("fold", emit, len(content) // 4)
    return [{"role": "user", "content": content}]


def tagged_task(name: str, text: str, emit: Callable) -> str:
    """The next run's task, said as behaviour `name`: `text` tagged with the name, and an event
    saying so. For what the engine tells the model between runs — it arrives as a task, not as a
    message appended to a conversation, so `speak()` cannot say it.

    An unknown name raises KeyError before anything is said, as with `speak()`."""
    if name not in CATALOGUE:
        raise KeyError(f"no behaviour named {name!r} in the catalogue")
    content = _tagged(name, text)
    emit(ev.BehaviourSpoke(name=name, tokens=len(content) // 4))
    return content


def spoke(name: str, emit: Callable, tokens: int = 0) -> None:
    """Record that behaviour `name` acted without adding a message of its own: a notice to the
    person (tokens 0), or a guard whose words ride inside a tool result (their price in tokens)."""
    if name not in CATALOGUE:
        raise KeyError(f"no behaviour named {name!r} in the catalogue")
    emit(ev.BehaviourSpoke(name=name, tokens=tokens))


# ── Behaviours that live on a hook (see hooks.py) ─────────────────────────────────────────────────
#
# Each is a small object: its once-per-run latch is its own state, never a loop local, and
# `hooks.default_hooks()` builds fresh ones for every run so a latch cannot leak into the next.
# Called as `fn(state, messages, emit)` with the loop's read-only TurnState.

READ_LOOP_AT = 3      # same call repeated this many times in a row → the model is told so
QUIET_STRETCH = 40    # real tool turns with no change on disk before the notice — generous: it must
                      # not read as a telling-off of a run legitimately reading a large codebase


class ReadLoop:
    """Stuck repeating the SAME call (e.g. re-listing the root over and over) → tell the model what
    it is doing, before it spins to max_steps. It states the fact; what to do about it is the
    model's. Once per run."""

    def __init__(self) -> None:
        self.nudged = False

    def __call__(self, state: "TurnState", messages: list[dict], emit: Callable) -> None:
        if state.consecutive >= READ_LOOP_AT and not self.nudged:
            self.nudged = True
            speak(messages, "read_loop", READ_LOOP, emit)


class QuietStretch:
    """A long stretch of real work that has changed nothing on disk. A Notice to the PERSON and
    nothing is said to the model: there is no volume at which work becomes too much, so the run is
    not steered, hurried or capped — but a run can make new, successful, useless calls for ever,
    and every guard that stops one keys on repetition or failure. Once per run, so a long
    investigation that legitimately reads and reads is not nagged; never in a run whose job is to
    answer rather than act."""

    def __init__(self) -> None:
        self.warned = False

    def __call__(self, state: "TurnState", messages: list[dict], emit: Callable) -> None:
        quiet = state.real_turns - state.quiet_since
        if state.push_when_asking and not self.warned and quiet >= QUIET_STRETCH:
            self.warned = True
            emit(ev.Notice(message=(
                f"🔎 {quiet} steps in a row without changing anything on disk. "
                f"That is normal for reading, measuring or browsing — but if it looks like it is "
                f"going in circles, you can stop it.")))
            spoke("quiet_stretch", emit)
