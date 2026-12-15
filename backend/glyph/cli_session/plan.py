"""`/plan`: the session's task tree, inline (plan CLI B2, Task 2).

- `/plan` lists the tree the way the web's plan rail does (render.plan_lines): `PLAN · d/n`, a fill
  bar, one numbered line per task, depth first. The numbers are what `/plan reset <n>` and
  `/plan split <n>` take: the lines of the most recent listing, so a number means the task the
  person saw even when the tree has changed since.
- `/plan run` asks the server to run the plan. When the plan-review gate refuses, its problems are
  shown and the person has the web's two buttons (BlueprintPanel.tsx:877-890), neither marked
  recommended: Continue (the build goes on planning — the same message the web's Continue sends)
  or Run anyway (the override). Esc does neither.
- `/plan review` prints the gate's review.
- `/plan blocked` asks the session's open blocked-task cards again, re-read from the server's list
  of pending prompts (`GET /api/sessions/{id}/pending`, the list B1 re-reads questions from).
- `/plan reset [n]` puts one task back in line; `/plan split [n]` breaks one down. Without a number
  they offer the tasks the web offers the button on.

The rules are the web's, never recounted differently:
- d/n is planProgress (frontend/src/lib/planProgress.ts:14-17): done over the LEAVES. A container
  is done when its children are; counting it too moved the counter twice for the same work.
- the order is flattenTree (frontend/src/lib/blueprintTree.ts:39-56): roots in the order served,
  each followed by its children in order; a node whose parent is missing comes last, at depth 0.
- a task's status is its own (BlueprintPanel.tsx:672 draws `node.status`): the server rolls a
  parent up to done when its children are (BlueprintStore.set_status / reconcile_done). One guard
  on top: a container never READS done while a task under it is not — that is the stale-writeback
  defect (a container written `done` over todo children), and showing it would be a lie.
- a plan does not read settled when the web says it is not (planProgress.ts:92-105 `projectPhase`,
  BlueprintPanel.tsx:941-945): with a decision waiting, a milestone that does not hold, or — every
  task done — a milestone nobody has judged or a deliverable the census found missing, the listing's
  count and bar are drawn in the warn colour and the web's own footer (`blockedFooter`,
  planProgress.ts:53-73) is printed under it. `running` is left out: a command runs at the idle
  prompt, where no run of this session is going (one that starts takes the screen).
- Reset is offered on a task that is blocked, done or in progress (BlueprintPanel.tsx:804-806; the
  server refuses one that is running right now, and says so). Break down on a task with no subtasks
  that is todo or blocked (BlueprintPanel.tsx:631).

This module is imported with the session's first paint: nothing heavy at module level.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Any, Iterable, Mapping

from glyph.cli_session.header import plan_progress, strip_credentials

if TYPE_CHECKING:
    from glyph.cli_session.app import SessionApp

#: `/plan`'s words after the name: (word, what it does) — the completion menu's values.
SUBCOMMANDS = (
    ("run", "run the plan"),
    ("review", "the plan review's verdict"),
    ("blocked", "decide the blocked tasks"),
    ("reset", "put a task back in line"),
    ("split", "break a task down"),
)
ARGS_HELP = "[run | review | blocked | reset [n] | split [n]]"
RUN_TEXT = "Execute the plan."        # what the web's Run plan sends (api.ts runPlan)
#: What the web's Continue sends: handleContinueBuild (BlueprintPanel.tsx:395-404) →
#: api.enqueueTask(sessionId, 'Continue the project build.', '', false, 'grundig', true,
#: 'project-build') — the body api.ts builds from those arguments.
CONTINUE_BODY = {"text": "Continue the project build.", "reasoning_effort": "",
                 "deep_research": False, "depth": "grundig", "verify": True,
                 "force_skill": "project-build", "attachments": []}
DECOMPOSE_SECONDS = 600.0             # a split is a model call inside the POST: no 15 s cut-off
STATUS_WORDS = {"in_progress": "in progress"}


# ---- the rules (pure) ----------------------------------------------------------------------------
def progress(nodes: Iterable[Mapping]) -> tuple[int, int]:
    """(done, total) — planProgress.ts:14-17, via header.plan_progress (the status line's too)."""
    return plan_progress(list(nodes))


def _children(node: Mapping) -> list[str]:
    return [str(c) for c in node.get("children") or []]


def failed_milestones(nodes: list[Mapping]) -> list[Mapping]:
    """planProgress.ts:28-37 `failedMilestones`: a milestone (done, or held up by its stuck fix
    task) whose own check said no — read off its record, never off the status the rollup set."""
    stuck = {n.get("fix_for") for n in nodes if n.get("fix_for") and n.get("status") == "blocked"}
    return [n for n in nodes if _children(n)
            and (n.get("status") == "done" or n.get("id") in stuck) and not n.get("unjudged")
            and any(isinstance(r, Mapping) and r.get("container") and r.get("passed") is False
                    for r in n.get("check_results") or [])]


def unjudged_milestones(nodes: list[Mapping]) -> list[Mapping]:
    """planProgress.ts:45-47 `unjudgedMilestones`: finished, and nobody has judged it."""
    return [n for n in nodes if _children(n) and n.get("status") == "done" and n.get("unjudged")]


def _census_failed(plan: Mapping | None) -> bool:
    census = (plan or {}).get("census")
    return isinstance(census, Mapping) and census.get("ok") is False


def plan_holds(nodes: list[Mapping], waiting: int = 0, plan: Mapping | None = None) -> bool:
    """False where the web's phase is `blocked` (planProgress.ts:92-105, less `running`)."""
    if waiting > 0 or failed_milestones(nodes):
        return False
    if nodes and all(n.get("status") in ("done", "cancelled") for n in nodes):
        return not (unjudged_milestones(nodes) or _census_failed(plan))
    return True


def blocked_footer(nodes: list[Mapping], waiting: int, plan: Mapping | None = None) -> str:
    """planProgress.ts:53-73 `blockedFooter`, word for word."""
    def names(ns: list[Mapping]) -> str:
        return ", ".join(f"'{n.get('title')}'" for n in ns)

    failed, not_judged = failed_milestones(nodes), unjudged_milestones(nodes)
    all_done = bool(nodes) and all(n.get("status") in ("done", "cancelled") for n in nodes)
    every = "Every task is finished" if any(n.get("status") == "cancelled" for n in nodes) else "Every task is done"
    parts: list[str] = []
    if waiting > 0:
        parts.append("Waiting for your decision")
    if failed:
        parts.append(f"{every}, but {names(failed)} does not hold"
                     if all_done and waiting == 0 else f"{names(failed)} does not hold")
    if not_judged:
        parts.append(f"{names(not_judged)} has not been judged yet")
    if all_done and _census_failed(plan):
        census = plan["census"]
        by = census.get("promised_by") if isinstance(census.get("promised_by"), Mapping) else {}
        missing = [(f"{m} (promised by {', '.join(repr(str(t)) for t in by.get(m) or [])})"
                    if by.get(m) else str(m)) for m in (census.get("missing") or [])[:4]]
        parts.append("The plan finished without its deliverable"
                     + (f" — missing {', '.join(missing)}" if missing else ""))
    return " — ".join(parts) or "Waiting for your decision"


def rows(nodes: Iterable[Mapping]) -> list[tuple[dict, int, str]]:
    """(node, depth, status shown) for every node, depth first — flattenTree
    (blueprintTree.ts:39-56), with the container guard (see the module's docstring)."""
    nodes = [dict(n) for n in nodes if isinstance(n, Mapping) and n.get("id")]
    by_id = {n["id"]: n for n in nodes}
    out: list[tuple[dict, int]] = []
    seen: set[str] = set()

    def walk(n: dict, depth: int) -> None:
        if n["id"] in seen:
            return
        seen.add(n["id"])
        out.append((n, depth))
        for cid in _children(n):
            child = by_id.get(cid)
            if child is not None:
                walk(child, depth + 1)

    for n in nodes:
        if not n.get("parent"):
            walk(n, 0)
    for n in nodes:                  # orphans: the parent they name is not in the tree
        if n["id"] not in seen:
            walk(n, 0)
    return [(n, depth, _shown(n, by_id)) for n, depth in out]


def _unfinished_below(node: Mapping, by_id: Mapping[str, Mapping], seen: set[str]) -> bool:
    for cid in _children(node):
        child = by_id.get(cid)
        if child is None or cid in seen:
            continue
        seen.add(cid)
        if _children(child):
            if _unfinished_below(child, by_id, seen):
                return True
        elif child.get("status") not in ("done", "cancelled"):
            return True
    return False


def _shown(node: Mapping, by_id: Mapping[str, Mapping]) -> str:
    status = str(node.get("status") or "todo")
    if status == "done" and _children(node) and _unfinished_below(node, by_id, {node["id"]}):
        return "todo"
    return status


def can_reset(node: Mapping, status: str) -> bool:
    return status in ("blocked", "done", "in_progress", "cancelled")


def can_split(node: Mapping, status: str) -> bool:
    return not _children(node) and status in ("todo", "blocked")


def option_label(node: Mapping, status: str) -> str:
    return f"{node.get('title') or node['id']} · {STATUS_WORDS.get(status, status)}"


# ---- the command ---------------------------------------------------------------------------------
async def run(app: "SessionApp", arg: str) -> None:
    word, _, rest = arg.partition(" ")
    word, rest = word.strip(), rest.strip()
    if not word:
        await show(app)
    elif word == "run" and not rest:
        await run_plan(app)
    elif word == "review" and not rest:
        await review(app)
    elif word == "blocked" and not rest:
        await app._blocked_command()
    elif word in ("reset", "split"):
        await pick_and_act(app, word, rest)
    else:
        app._error(app.SAY["plan_usage"].format(usage=ARGS_HELP))


def complete(app: Any, arg: str) -> list[tuple[str, str]]:
    """The subcommand, then — for reset and split — the numbers of the last listing."""
    words = arg.split(" ")
    if len(words) == 1:
        return list(SUBCOMMANDS)
    if len(words) == 2 and words[0] in ("reset", "split"):
        # only the listing of the session open now: its numbers are what the command takes
        listed = (getattr(app, "_plan_rows", None) or []) if \
            getattr(app, "_plan_rows_session", None) == getattr(app, "session_id", None) else []
        return [(str(i), str(n.get("title") or n["id"])) for i, (n, _, _) in enumerate(listed, 1)]
    return []


async def _tree(app: "SessionApp") -> tuple[list[dict], dict] | None:
    """The session's tree and its plan record (`GET …/blueprint` serves both: server.get_blueprint),
    or None (said) when there is no plan."""
    if not app.session_id:
        app._note(app.SAY["no_plan"])
        return None
    data = await app.api.get(f"/api/sessions/{app.session_id}/blueprint")
    nodes = [n for n in (data or {}).get("nodes") or [] if isinstance(n, dict) and n.get("id")] \
        if isinstance(data, dict) else []
    if not nodes:
        app._note(app.SAY["no_plan"])
        return None
    record = data.get("plan") if isinstance(data.get("plan"), dict) else {}
    app.renderer.set_plan(*progress(nodes), holds=plan_holds(nodes, 0, record))
    return nodes, record


async def _nodes(app: "SessionApp") -> list[dict] | None:
    tree = await _tree(app)
    return tree[0] if tree is not None else None


async def _waiting(app: "SessionApp", sid: str) -> int:
    """The session's prompts waiting on the person — the web's `pending` (BlueprintPanel.tsx:285),
    read from the list B1 re-reads questions from. A failed read counts none."""
    try:
        data = await app.api.get(f"/api/sessions/{sid}/pending")
    except Exception:
        return 0
    rows = (data or {}).get("pending") if isinstance(data, dict) else None
    return sum(1 for p in rows or [] if isinstance(p, dict) and (p.get("session_id") or sid) == sid)


async def show(app: "SessionApp") -> None:
    import asyncio

    from rich.text import Text

    from glyph.cli_session.render import plan_lines

    if not app.session_id:
        app._note(app.SAY["no_plan"])
        return
    tree, waiting = await asyncio.gather(_tree(app), _waiting(app, app.session_id))
    if tree is None:
        return
    nodes, record = tree
    listed = rows(nodes)
    app._plan_rows = listed
    app._plan_rows_session = app.session_id
    holds = plan_holds(nodes, waiting, record)
    lines = plan_lines(listed, *progress(nodes), app.renderer.theme, holds=holds)
    if not holds:
        lines.append(Text("! " + blocked_footer(nodes, waiting, record),
                          style=app.renderer.theme.style("warn")))
    app.renderer.say(lines, "plan")


def _problem_lines(app: "SessionApp", problems: list) -> list:
    """The review's problems as the web lists them (BlueprintPanel.tsx:867-875): ✕ an error, ⚠ a
    warning."""
    from rich.text import Text

    out = []
    for pr in problems:
        if not isinstance(pr, dict):
            continue
        error = pr.get("severity") == "error"
        out.append(Text(("✕ " if error else "⚠ ")
                        + strip_credentials(str(pr.get("message") or pr.get("code"))),
                        style=app.renderer.theme.style("error" if error else "warn")))
    return out


async def review(app: "SessionApp") -> None:
    from rich.text import Text

    if not app.session_id:
        app._note(app.SAY["no_plan"])
        return
    data = await app.api.get(f"/api/sessions/{app.session_id}/plan-review")
    if not isinstance(data, dict) or data.get("ok") is False:
        app._error(app.SAY["failed"].format(what="The plan review",
                                            error=(data or {}).get("error") or "no review"))
        return
    if not data.get("nodes"):
        app._note(app.SAY["no_plan"])
        return
    problems = (data.get("review") or {}).get("problems") or []
    if not problems:
        app.renderer.say([Text(app.SAY["review_clean"], style=app.renderer.theme.style("ok"))],
                         "info")
        return
    app.renderer.say(_problem_lines(app, problems), "info")


async def run_plan(app: "SessionApp", *, override: bool = False) -> None:
    """engine.request_plan_run through POST /run-plan: {ok}, {ok, already_queued}, or
    {ok: false, blocked: true, review} when the review gate refuses."""
    from glyph.cli_session import prompts

    if not app.session_id:
        app._note(app.SAY["no_plan"])
        return
    answer = await app.api.post(f"/api/sessions/{app.session_id}/run-plan",
                                {"text": RUN_TEXT, "override": override})
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("blocked") and answer.get("review"):
        app.renderer.say(_problem_lines(app, answer["review"].get("problems") or []), "info")
        # The web's order; neither is marked. Continue is the web's primary button and Run anyway
        # "the explicit human waiver — never the default", so Continue is the one highlighted.
        options = [prompts.WORDS["continue"], prompts.WORDS["run_anyway"]]
        i = await app._choose(app.SAY["run_anyway"], options, default=0)
        if i == 0:
            await continue_build(app)
        elif i == 1:
            await run_plan(app, override=True)
        return
    if answer.get("ok") is False:
        app._error(app.SAY["failed"].format(what="Running the plan",
                                            error=answer.get("error") or "refused"))
    elif answer.get("already_queued"):
        app._note(app.SAY["plan_queued"])
    else:
        app._note(app.SAY["plan_started"])


async def continue_build(app: "SessionApp") -> None:
    """The gate's Continue: the build goes on (the engine picks the phase from disk), through the
    session's task route as the web sends it. The run's events take the screen like any run."""
    answer = await app.api.post(f"/api/sessions/{app.session_id}/tasks", CONTINUE_BODY)
    answer = answer if isinstance(answer, dict) else {}
    if answer.get("ok") is False:
        app._error(app.SAY["failed"].format(what="Continuing the build",
                                            error=answer.get("error") or "refused"))
    elif answer.get("answered_during_run") is True:
        app._note(app.SAY["to_plan"])
    else:
        app._note(app.SAY["continuing"])


async def pick_and_act(app: "SessionApp", what: str, ref: str) -> None:
    """`/plan reset [n]` / `/plan split [n]`: the n-th line of the last listing, or — with no
    number — a choice of the tasks the web offers the button on."""
    allowed = can_reset if what == "reset" else can_split
    if ref:
        listed = app._plan_rows if app._plan_rows_session == app.session_id else []
        if not ref.isdigit():
            app._error(app.SAY["plan_usage"].format(usage=ARGS_HELP))
            return
        if not listed:
            app._error(app.SAY["list_first"])
            return
        n = int(ref)
        if not 1 <= n <= len(listed):
            app._error(app.SAY["no_task"].format(n=n, k=len(listed)))
            return
        node, _, status = listed[n - 1]
        if not allowed(node, status):
            app._error(app.SAY[f"cannot_{what}"].format(
                title=node.get("title") or node["id"], status=STATUS_WORDS.get(status, status)))
            return
    else:
        nodes = await _nodes(app)
        if nodes is None:
            return
        offer = [(node, status) for node, _, status in rows(nodes) if allowed(node, status)]
        if not offer:
            app._note(app.SAY[f"nothing_to_{what}"])
            return
        i = await app._choose(app.SAY[f"pick_{what}"], [option_label(n, s) for n, s in offer])
        if i is None:
            return
        node = offer[i][0]
    if what == "reset":
        await _reset(app, node)
    else:
        await app._split(node)


async def _reset(app: "SessionApp", node: dict) -> None:
    """POST …/tasks/{node}/reset (server.reset_task): the task becomes todo, and any card about it
    is withdrawn."""
    title = node.get("title") or node["id"]
    answer = await app.api.post(f"/api/sessions/{app.session_id}/tasks/{node['id']}/reset")
    if isinstance(answer, dict) and answer.get("ok") is False:
        app._error(app.SAY["failed"].format(what=f"Resetting {title}",
                                            error=answer.get("error") or "refused"))
        return
    app._note(app.SAY["reset_done"].format(title=title))
