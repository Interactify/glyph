"""`/improve`: the project's Improve board, inline (plan CLI B2, Task 3).

- `/improve` lists the board the way the web's Improve tab groups it (render.improve_lines): one
  group per category, in the web's category order, one numbered line per proposal — status glyph,
  category, title, repository. At most LIMIT lines; what is left out, and what landed or was set
  aside, is counted on the last line, which points to `/improve all`.
- `/improve all` lists every proposal on the board, landed and set aside too.
- `/improve <n>` opens the n-th line of the most recent listing: what the board row carries (the
  description, the evidence, the files it touches), then the decisions the web offers for that
  status. A decision that starts a run says the session it started and offers to open it.

The rules are the web's (frontend/src/components/ImprovePanel.tsx and what it imports):
- the categories and their order: CATEGORIES (ImprovePanel.tsx:19-20, 34-35) — a proposal of any
  other category is not on the board at all;
- a dismissed proposal is never on the board (store/improve.ts:94 drops it on load);
- landed = merged, accepted, or delivered by a finished plan; set aside = deferred
  (lib/landedProposals.ts:8-28). The board hides both unless asked (`splitLanded`), and says how
  many it hid (ImprovePanel.tsx:521-523, 1126-1135);
- the three empty boards and what each says (ImprovePanel.tsx:803-820);
- the decisions a card offers, in its order (`decisions`, below).

Every control the card offers is offered here (plan CLI B3, Task 3): its buttons, then its menu's
actions, then Not now and Dismiss — each with the web's label, under the web's condition
(`decisions`), each sending the web's request and saying the web's words (improve_actions.py). The
menu's two links ("Open the PR", "Issue #n") are printed with the card, not offered; "Gate result"
is printed with it too. An initiative's screenshots stay in the app (the card says how many).

This module is imported with the session's first paint: nothing heavy at module level.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable, Mapping

if TYPE_CHECKING:
    from glyph.cli_session.app import SessionApp

ARGS_HELP = "[n | all | scan | sweep | clear]"
#: What `/improve` takes, word for word — said when it cannot make sense of what it was given.
USAGE = "[n | all | scan [category…] | sweep [category] [part] | clear <category> [part]]"
LIMIT = 30                      # the most one `/improve` lists; `/improve all` lists everything
#: How long a slow read or action may take: the session tasks (git per repository), a run's start,
#: a diff, a push, a PR, a merge — never the client's 15 s default.
LONG_SECONDS = 300.0
#: How long a scan may take: every scanner of every category over every repository.
SCAN_SECONDS = 600.0
#: The categories a Scan runs, and its default: all of them (ImprovePanel.tsx:19, :83).
VERIFIABLE = ("build", "bugfix", "security", "dependencies", "performance")
#: The stock piles a Sweep can declare dealt with (ImprovePanel.tsx:130; improve/sweeps.py).
SWEEPABLE = ("bugfix", "security")
#: ImprovePanel.tsx:19-20 (VERIFIABLE, SUBJECTIVE) and :34-35 (CATEGORIES): the board's groups.
CATEGORIES = ("build", "bugfix", "security", "dependencies", "performance",
              "ui", "ux", "design", "improvement",
              "research", "health", "initiative", "issue", "integration")
LANDED = frozenset({"merged", "accepted"})         # landedProposals.ts:8
SET_ASIDE = frozenset({"deferred"})                # landedProposals.ts:24
FIXABLE = ("proposed", "failed", "needs_manual")   # ImprovePanel.tsx:858 (canFix), :873 (Explore)
PLANNABLE = ("proposed", "failed", "needs_manual", "deferred")   # ImprovePanel.tsx:860 (canPlan)
REVIEWABLE = ("review", "improving")                              # ImprovePanel.tsx:39
DIFFABLE = ("delivered", "failed", "merged", "pr_open", "review", "improving",
            "needs_manual")                                       # ImprovePanel.tsx:877 (canDiff)
REQUEUABLE = ("failed", "needs_manual", "pr_open", "delivered")   # ImprovePanel.tsx:904


# ---- the rules (pure) ----------------------------------------------------------------------------
def _source(p: Mapping) -> Mapping:
    src = p.get("source")
    return src if isinstance(src, Mapping) else {}


def plan_done(p: Mapping) -> bool:
    """A finding whose plan ran to the end (ImprovePanel.tsx:863, landedProposals.ts:13-15)."""
    return p.get("status") == "delivered" and _source(p).get("plan_done") is True


def is_landed(p: Mapping) -> bool:
    return p.get("status") in LANDED or plan_done(p)


def is_set_aside(p: Mapping) -> bool:
    return p.get("status") in SET_ASIDE


@dataclass
class Board:
    groups: list[tuple[str, list[dict]]] = field(default_factory=list)
    landed: int = 0
    deferred: int = 0
    total: int = 0             # every proposal on the board (dismissed ones are not)

    @property
    def rows(self) -> list[dict]:
        return [p for _, items in self.groups for p in items]

    @property
    def all_landed(self) -> bool:
        """splitLanded's allLanded: nothing open, something landed, nothing set aside."""
        return not self.rows and self.landed > 0 and self.deferred == 0


def board(proposals: Iterable[Any], *, show_all: bool = False) -> Board:
    """The board as the web draws it: `splitLanded(proposals, showLanded)` over the proposals the
    store kept (no dismissed ones), then one group per CATEGORIES entry that has items."""
    kept = [dict(p) for p in proposals
            if isinstance(p, Mapping) and p.get("id") and p.get("status") != "dismissed"]
    landed = sum(1 for p in kept if is_landed(p))
    deferred = sum(1 for p in kept if is_set_aside(p))
    visible = kept if show_all else [p for p in kept if not is_landed(p) and not is_set_aside(p)]
    groups = [(cat, [p for p in visible if p.get("category") == cat]) for cat in CATEGORIES]
    return Board(groups=[(c, items) for c, items in groups if items], landed=landed,
                 deferred=deferred, total=len(kept))


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def decisions(p: Mapping, *, github: bool = False) -> list[tuple[str, str]]:
    """(action, label) for every control the web's card offers on this proposal, in the card's
    order: its buttons (ImprovePanel.tsx:966-979) except Not now and Dismiss, then its menu's
    actions (:893-935), then Not now and Dismiss (:983-990). The labels and the conditions are the
    web's, verbatim (:849-892). The web marks none of them recommended, so neither does this.
    `github`: the project is a GitHub repository (the board's GET says so)."""
    from glyph.cli_session.prompts import WORDS

    status = str(p.get("status") or "")
    src = _source(p)
    is_init = p.get("category") == "initiative"
    plan_path = p.get("path") == "plan"
    done = plan_done(p)
    done_session = done and isinstance(src.get("plan_session_id"), str) and src["plan_session_id"]
    rejected = status == "failed"
    fix_session = src.get("fix_session_id") if isinstance(src.get("fix_session_id"), str) else ""
    review = src.get("review") if isinstance(src.get("review"), Mapping) else None
    explore = src.get("explore") if isinstance(src.get("explore"), Mapping) else None
    out: list[tuple[str, str]] = []
    # ---- the card's buttons
    if is_init and status == "proposed":                                    # :966
        out.append(("build", WORDS["improve_build"]))
    if is_init and status in REVIEWABLE:                                    # :967-968
        out.append(("accept", WORDS["improve_accept_pr" if github else "improve_accept"]))
        out.append(("reject", WORDS["improve_reject"]))
    if not is_init and not plan_path and status in FIXABLE:                 # canFix (:858, :969)
        out.append(("fix", WORDS["improve_retry"] if status in ("failed", "needs_manual")
                    else WORDS["improve_fix"]))
    if not is_init and plan_path and status in PLANNABLE:                   # canPlan (:860, :970)
        out.append(("plan", WORDS["improve_plan"]))
    if status == "planned":                                                 # isPlanned (:864, :971)
        out.append(("plan", WORDS["improve_planned"]))
    if done_session:                                                        # :972
        out.append(("open_plan", WORDS["improve_open_plan"]))
    if is_init and rejected:                                                # :973
        out.append(("build", WORDS["improve_rebuild"]))
    if review and review.get("status") == "findings" and review.get("findings"):   # :974
        out.append(("fix_findings", WORDS["improve_fix_findings"]))
    out += delivery(p, github=github)                                       # :975-977
    # ---- the card's menu (Gate result and the two links are printed with the card)
    if not is_init and status in FIXABLE:                                   # canExplore (:896)
        out.append(("explore", WORDS["improve_explore_again"] if explore
                    else WORDS["improve_explore"]))
    if status == "delivered" and not done:                                  # :899
        out.append(("review", WORDS["improve_review_again" if review else "improve_review"]))
    if rejected and not is_init:                                            # :902
        out.append(("takeover", WORDS["improve_takeover"]))
    if status in REQUEUABLE and not is_init and not done:                   # :904
        out.append(("requeue", WORDS["improve_requeue"]))
    if status == "in_progress":                                             # :912
        out.append(("release", WORDS["improve_release"]))
    if not done and status in DIFFABLE:                                     # canDiff (:877, :915)
        out.append(("diff", WORDS["improve_diff"]))
    if fix_session and (rejected or (is_init and (status in REVIEWABLE
                                                  or status == "in_progress"))):   # :917
        out.append(("log", WORDS["improve_build_log" if is_init else "improve_fix_log"]))
    if explore and explore.get("session_id"):                               # :920
        out.append(("explore_log", WORDS["improve_explore_log"]))
    if review and review.get("session_id"):                                 # :922
        out.append(("review_log", WORDS["improve_review_log"]))
    if github and not is_init and not _number(src.get("issue_number")):     # :926-931
        out.append(("issue", WORDS["improve_file_issue"]))
    if status == "deferred":                                                # :934
        out.append(("bring_back", WORDS["improve_bring_back"]))
    # ---- the person's answers: Not now and Dismiss
    if status == "proposed":                                                # Not now (:983)
        out.append(("defer", WORDS["improve_defer"]))
    out.append(("dismiss", WORDS["improve_dismiss"]))                       # Dismiss (:989)
    return out


def delivery(p: Mapping, *, github: bool = False) -> list[tuple[str, str]]:
    """The card's delivery buttons, in their slots (ImprovePanel.tsx:975-977): a verified fix is
    merged locally, or — on a GitHub project — opened as a PR, and an open PR merged."""
    from glyph.cli_session.prompts import WORDS

    status = str(p.get("status") or "")
    can_merge = p.get("category") != "initiative" and not plan_done(p) \
        and status == "delivered"                                           # canMerge (:878)
    out: list[tuple[str, str]] = []
    if can_merge and not github:
        out.append(("merge", WORDS["improve_merge"]))
    if can_merge and github:
        out.append(("pr", WORDS["improve_open_pr"]))
    if status == "pr_open" and github:
        out.append(("merge_pr", WORDS["improve_merge_pr"]))
    return out


@dataclass
class BoardRead:
    """The whole `GET …/improve/proposals` answer (server.get_improve): the proposals, whether the
    project is a GitHub repository, the autopilot's state and its activity feed."""
    proposals: list[dict]
    github: bool = False
    autopilot: dict = field(default_factory=dict)
    log: list = field(default_factory=list)


# ---- the command ---------------------------------------------------------------------------------
async def run(app: "SessionApp", arg: str) -> None:
    arg = arg.strip()
    if not arg:
        await show(app, show_all=False)
    elif arg == "all":
        await show(app, show_all=True)
    elif arg.isdigit():
        await open_one(app, int(arg))
    elif arg.split()[0] in ("scan", "sweep", "clear"):
        from glyph.cli_session import improve_actions

        word, _, rest = arg.partition(" ")
        await getattr(improve_actions, f"board_{word}")(app, rest.split())
    else:
        app._error(app.SAY["improve_usage"].format(usage=USAGE))


def complete(app: Any, arg: str) -> list[tuple[str, str]]:
    """`all`, the numbers of the last listing with each row's title, then `scan`, `sweep`, `clear`;
    after those, the categories they take."""
    word, space, rest = arg.partition(" ")
    if space:
        if " " in rest:
            return []
        if word == "scan":
            return [(c, "") for c in VERIFIABLE]
        if word in ("sweep", "clear"):
            return [(c, "") for c in SWEEPABLE]
        return []
    project = getattr(app, "project", None) or {}
    # only the listing of the project open now: its numbers are what the command takes
    listed = (getattr(app, "_improve_rows", None) or []) if \
        getattr(app, "_improve_rows_project", None) == project.get("id") else []
    return [("all", "every proposal, landed and set aside too")] + [
        (str(i), _task_title(p) if p.get("_kind") == "task" else str(p.get("title") or p["id"]))
        for i, p in enumerate(listed, 1)] + ([
            ("scan", "find proposals — the verifiable categories"),
            ("sweep", "declare a bugfix or security pile dealt with"),
            ("clear", "take a sweep marker away")]
            if word and not word.isdigit() else [])   # the numbers first; a letter finds the rest


def _base(app: "SessionApp") -> str:
    return f"/api/projects/{app.project['id']}/improve/proposals"


async def read_board(app: "SessionApp") -> BoardRead:
    data = await app.api.get(_base(app))
    data = data if isinstance(data, dict) else {}
    app._improve_github = data.get("github") is True      # completion offers merge or pr by it
    rows = data.get("proposals")
    autopilot = data.get("autopilot") if isinstance(data.get("autopilot"), dict) else {}
    log = data.get("autopilot_log") if isinstance(data.get("autopilot_log"), list) else []
    return BoardRead([p for p in rows or [] if isinstance(p, dict) and p.get("id")],
                     github=data.get("github") is True, autopilot=autopilot, log=log)


async def _fetch(app: "SessionApp") -> list[dict]:
    return (await read_board(app)).proposals


@dataclass
class TasksRead:
    """`GET …/improve/session-tasks` (server.project_session_tasks): work asked for in a chat
    session, committed and not delivered — and how many sessions were examined for it."""
    tasks: list[dict] = field(default_factory=list)
    examined: int = 0
    total: int = 0
    truncated: bool = False


async def read_session_tasks(app: "SessionApp") -> TasksRead:
    """The session tasks (git runs per repository: the long timeout). An older server without the
    route has none."""
    import httpx

    try:
        data = await app.api.get(f"/api/projects/{app.project['id']}/improve/session-tasks",
                                 timeout=LONG_SECONDS)
    except httpx.HTTPStatusError:
        return TasksRead()
    data = data if isinstance(data, dict) else {}
    tasks = [t for t in data.get("tasks") or [] if isinstance(t, dict) and t.get("session_id")]
    return TasksRead(tasks, examined=int(data.get("examined") or 0),
                     total=int(data.get("total_sessions") or 0),
                     truncated=data.get("truncated") is True)


async def read_markers(app: "SessionApp") -> list[dict]:
    """The sweep markers (`GET …/improve/sweep`): which stock piles are declared dealt with, and as
    of which commit. An older server without the route has none."""
    import httpx

    try:
        data = await app.api.get(f"/api/projects/{app.project['id']}/improve/sweep")
    except httpx.HTTPStatusError:
        return []
    rows = data.get("markers") if isinstance(data, dict) else None
    return [m for m in rows or [] if isinstance(m, dict) and m.get("category")]


async def _read_listing(app: "SessionApp") -> tuple[BoardRead, TasksRead, list[dict]]:
    """The board, the session tasks and the sweep markers, read at once (one round trip), under a
    spinner: the tasks are read off git."""
    import asyncio

    async with app._busy(app.SAY["reading_board"]):
        board_read, tasks, markers = await asyncio.gather(
            read_board(app), read_session_tasks(app), read_markers(app))
    return board_read, tasks, markers


def _task_title(t: Mapping) -> str:
    return str(t.get("title") or "") or "(untitled session)"             # ImprovePanel.tsx:1166


def _hidden(b: Board, more: int) -> str:
    """What the listing left out, the way the web's toggle counts it (ImprovePanel.tsx:522)."""
    bits = [f"{more} more" if more else "",
            f"{b.landed} landed" if b.landed else "",
            f"{b.deferred} not now" if b.deferred else ""]
    return " · ".join(x for x in bits if x)


async def show(app: "SessionApp", *, show_all: bool) -> None:
    from glyph.cli_session.render import improve_lines, session_task_lines, swept_line

    read, tasks, markers = await _read_listing(app)
    if markers:                                   # the web's Swept row (ImprovePanel.tsx:718-730)
        app.renderer.say([swept_line(markers, app.renderer.theme, say=app.SAY)], "improve")
    b = board(read.proposals, show_all=show_all)
    say = app.SAY
    # "Your tasks — asked for in a session" is drawn above the board (ImprovePanel.tsx:788-806),
    # numbered first; the proposals are numbered after them.
    task_rows = [{**t, "_kind": "task"} for t in tasks.tasks]
    app._improve_rows = list(task_rows)
    app._improve_rows_project = app.project["id"]
    listed = b.rows if show_all else b.rows[:LIMIT]
    width = len(str(len(task_rows) + len(listed)))
    if task_rows:
        app.renderer.say(session_task_lines(task_rows, tasks, app.renderer.theme, width=width),
                         "improve")
    if not b.total:
        app._note(say["no_proposals"])                                     # :803-806
        return
    if not show_all and b.all_landed:                                      # :807-812
        app._note(say["all_landed"])
        return
    if not show_all and not b.rows and b.deferred:                         # :813-820
        app._note(say["all_set_aside"].format(n=b.deferred))
        return
    shown = {p["id"] for p in listed}
    groups = [(cat, len(items), [p for p in items if p["id"] in shown])
              for cat, items in b.groups]
    hidden = "" if show_all else _hidden(b, len(b.rows) - len(listed))
    footer = say["improve_hidden"].format(hidden=hidden) if hidden else ""
    app._improve_rows = task_rows + listed
    app.renderer.say(improve_lines(groups, footer, app.renderer.theme, first=len(task_rows) + 1,
                                   width=width), "improve")


async def open_task(app: "SessionApp", picked: Mapping) -> None:
    """A session task, re-read (it may have been delivered since), and the web row's two
    controls: Open PR (none once a PR exists — its address is printed) and Open session."""
    from glyph.cli_session import improve_actions
    from glyph.cli_session.prompts import WORDS
    from glyph.cli_session.render import session_task_detail

    say = app.SAY
    async with app._busy(say["reading_board"]):
        tasks = await read_session_tasks(app)
    t = next((x for x in tasks.tasks if x["session_id"] == picked["session_id"]), None)
    if t is None:
        app._note(say["task_gone"].format(title=_task_title(picked)))
        return
    app.renderer.say(session_task_detail(t, app.renderer.theme), "improve")
    pr = t.get("pr") if isinstance(t.get("pr"), Mapping) else {}
    offered = [("session", WORDS["open_session"])] if pr.get("exists") else \
        [("deliver", WORDS["improve_open_pr"]), ("session", WORDS["open_session"])]
    i = await app._choose(say["decide"], [label for _, label in offered])
    if i is None:
        return
    if offered[i][0] == "deliver":
        await improve_actions.deliver_task(app, t)
    else:
        await app._open_session(str(t["session_id"]))


async def open_one(app: "SessionApp", n: int) -> None:
    """The n-th line of the last listing, re-read from the board (its status may have moved on
    since), shown in full, and the decisions the web offers for it now."""
    from glyph.cli_session import prompts
    from glyph.cli_session.render import proposal_lines

    listed = app._improve_rows if app._improve_rows_project == app.project["id"] else []
    if not listed:
        app._error(app.SAY["improve_first"])
        return
    if not 1 <= n <= len(listed):
        app._error(app.SAY["no_proposal"].format(n=n, k=len(listed)))
        return
    picked = listed[n - 1]
    if picked.get("_kind") == "task":
        await open_task(app, picked)
        return
    read = await read_board(app)
    p = next((r for r in read.proposals if r["id"] == picked["id"]), None)
    if p is None or p.get("status") == "dismissed":
        app._note(app.SAY["off_the_board"].format(title=picked.get("title") or picked["id"]))
        return
    app.renderer.say(proposal_lines(p, app.renderer.theme, github=read.github), "improve")
    offered = decisions(p, github=read.github)
    if offered[0][0] == "dismiss":
        # Dismiss is the only decision here: it must not be the one Enter lands on — two Enters
        # (the highlighted default, then an empty reason) would throw the proposal away. Keep, as
        # `/delete` keeps, is the way out and the one recommended.
        offered = [("keep", prompts.recommended(prompts.WORDS["keep"]))] + offered
    i = await app._choose(app.SAY["decide"], [label for _, label in offered])
    if i is None or offered[i][0] == "keep":
        return
    action = offered[i][0]
    if action in ("fix", "plan", "explore", "dismiss", "defer"):
        await decide(app, p, action)
    else:
        from glyph.cli_session import improve_actions

        await improve_actions.run(app, p, read, action, offered[i][1])


async def decide(app: "SessionApp", p: dict, action: str) -> None:
    title = str(p.get("title") or p["id"])
    path = f"{_base(app)}/{p['id']}/{action}"
    say = app.SAY
    if action == "dismiss":
        # "Why? (optional)" — Enter dismisses with or without a reason, Esc cancels
        # (ImprovePanel.tsx:92-96, 982-993); no reason posts no body (api.ts dismissProposal).
        reason = await app._ask_text(say["why"])
        if reason is None:
            return
        reason = reason.strip()
        answer = await app.api.post(path, {"reason": reason} if reason else None)
        if _refused(answer):
            app._error(say["failed"].format(what="Dismissing", error=_refused(answer)))
            return
        app._note(say["dismissed"].format(title=title))
        return
    if action == "defer":
        answer = await app.api.post(path)
        if _refused(answer) or not isinstance(answer, dict):
            app._error(say["failed"].format(what="Setting it aside",
                                            error=_refused(answer) or "no answer"))
            return
        app._note(say["set_aside"].format(title=title))
        return
    # fix / plan / explore: each starts a session of its own (dispatch_fix_run / _plan_run /
    # _explore_run), which the web opens (ImprovePanel.tsx:199-243).
    answer = await app.api.post(path)
    answer = answer if isinstance(answer, dict) else {}
    sid = answer.get("session_id")
    if not answer.get("ok") or not sid:
        what = {"fix": "Fixing", "plan": "Planning", "explore": "Exploring"}[action]
        error = str(answer.get("error") or "no session came back")
        if answer.get("status") == "needs_manual":     # a judgement, not a failure (:205-206)
            app._note(say["needs_manual"].format(error=error))
        else:
            app._error(say["failed"].format(what=what, error=error))
        return
    started = "plan_already" if answer.get("already") else action
    await app._offer_session(say[f"started_{started}"], str(sid))


def _refused(answer: Any) -> str:
    if isinstance(answer, dict) and answer.get("ok") is False:
        return str(answer.get("error") or "refused")
    return ""
