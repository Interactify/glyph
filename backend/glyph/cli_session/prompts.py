"""Questions put to the person, inline — the session's one choice widget (spec §4).

Every list the session shows goes through `Chooser`: the project and session pickers, and what the
agent asks while it works —

- `clarify_requested`: the question's options as a numbered list (↑/↓ or j/k and Enter, or the
  number), with "Other…" last for an answer in the person's own words. A question with no options
  is a line of text straight away. `multi` questions tick options with space and send with Enter:
  the answer is the ticked options, in the order they were ticked, then any text, joined with
  ", " — what the web's ClarifyPrompt sends. An area card (`questions`) is one list per question
  with its recommendation already chosen, answered as the JSON the web's AreaPrompt sends.
- `approval_requested`: `❯ 1. Yes` / `2. No — tell me what to do instead`. The server has no
  standing approval ("don't ask again"), so there is no third option. No is sent at once; what to
  do instead is then typed and sent as the session's next message.
- `blocked_task`: a plan task that cannot go on — the four decisions of the web's card, in its order
  (BlueprintPanel.tsx: Retry, Break down, Skip, I'll fix it myself), none of them marked: the web
  recommends none. Nothing awaits the card (the run records the block and carries on), so refusing
  it only closes it: the question still stands and `/plan blocked` brings it back.
- `password_requested`: a masked line (prompt_toolkit's password mode). The typed value lives in
  the widget's buffer (cleared when it is sent) and in the `Answer` handed to the caller, which
  posts it and lets it go. It is never drawn, logged or put in any history. A password box that
  is withdrawn while the person may be typing into it (the question went away, the run ended)
  does not close under their fingers: it stays, masked, says the question is gone, and closes on
  their Enter or Esc, sending nothing. Closed at once, the rest of the password would land in the
  next `›` prompt.

While an agent's question waits (`Ask.waiting`), its border and `?` step between the warn colour
and the border colour, one step per `BLINK_SECONDS` (spec §2, "wait-for-you"): the Application
redraws on that interval, never faster than twice a second. A picker the person opened does not
blink.

This module draws and reads keys; it does no I/O of its own. The session loop (app.py) decides
when a question has the screen and where the answer goes.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from glyph.cli_session.theme import CliTheme

BLINK_SECONDS = 0.6            # warn ↔ border: a 1.2 s cycle, redrawn < 2×/s
MAX_WIDTH = 88                 # the artboard's box is ~760 px of 14 px mono
PROMPT_EVENTS = ("clarify_requested", "approval_requested", "password_requested",
                 "app_access_requested")   # computer use's card: see app_access_ask
BLOCKED = "blocked_task"       # a plan task's decision card (not awaited: see blocked_ask)
CONFLICT = "branch_conflict"   # a sub-agent's branch that did not land (not awaited: branches.py)
#: What each option of a branch card sends: POST /api/branch-conflicts/{id} {"action"}.
CONFLICT_ACTIONS = ("keep", "retry", "discard")
#: What each option of a blocked card sends: POST /api/blocked-tasks/{id} {"action"}.
BLOCKED_ACTIONS = ("retry", "decompose", "skip", "fix")
FEEDBACK_LINES = 6             # a check's output can be long: the card shows its head

WORDS = {
    "other": "Other…",
    "yes": "Yes",
    "no_instead": "No — tell me what to do instead",
    "no": "No",
    "run": "Run ",
    "run_long": "Run this command?",
    "instead": "What should it do instead?",
    "sent": "sent",
    "move": "↑↓ to move · enter to choose",
    "tick": "space to tick · enter to send",
    "type": "enter to send",
    "back": "esc to go back",
    "stop": "esc to stop",
    "cancel": "esc to cancel",
    "skip": "esc to skip",
    "secret": "never shown or kept",
    "close": "enter or esc to close",
    "blocked": "Blocked: {title}",
    # the web card's buttons, verbatim (BlueprintPanel.tsx:753-791)
    "retry": "Retry",
    "decompose": "Break down",
    "skip_task": "Skip",
    "fix": "I'll fix it myself",
    "later": "esc to decide later",
    "recommended": "{option} (recommended)",
    # the plan review gate's buttons, verbatim (BlueprintPanel.tsx:502-512, 877-890)
    "continue": "Continue",
    "run_anyway": "Run anyway",
    # an Improve card's decisions, verbatim (ImprovePanel.tsx:892, 929, 935, 967-969)
    "improve_fix": "Fix",
    "improve_retry": "Retry",
    "improve_plan": "Plan",
    "improve_planned": "Planned — open the plan",
    "improve_explore": "Explore",
    "improve_explore_again": "Explore again",
    "improve_defer": "Not now",
    "improve_dismiss": "Dismiss",
    # the rest of the card (plan CLI B3, Task 3): its buttons (ImprovePanel.tsx:966-974) and its
    # menu's actions (:893-935), verbatim
    "improve_build": "Build",
    "improve_accept": "Accept",
    "improve_accept_pr": "Accept (PR)",
    "improve_reject": "Reject",
    "improve_open_plan": "Open the plan",
    "improve_rebuild": "Rebuild",
    "improve_fix_findings": "Fix findings",
    "improve_review": "Review",
    "improve_review_again": "Review again",
    "improve_takeover": "Take over",
    "improve_requeue": "Queue again",
    "improve_release": "Release",
    "improve_diff": "View diff",
    "improve_fix_log": "Fix log",
    "improve_build_log": "Build log",
    "improve_explore_log": "Investigation log",
    "improve_review_log": "Review log",
    "improve_file_issue": "File as issue",
    "improve_bring_back": "Bring back",
    # delivery (ImprovePanel.tsx:975-977) and a session task's row (:1164-1173)
    "improve_merge": "Merge",
    "improve_open_pr": "Open PR",
    "improve_merge_pr": "Merge PR",
    "open_session": "Open session",
    # confirms (ImprovePanel.tsx:275, :495, :960 — the Reject button's title)
    "make_it_again": "Make it again",
    # after a decision started a run in a session of its own
    "open_it": "Open it",
    "stay_here": "Stay here",
    # a role's model picker, as Settings words it (SettingsPanel.tsx:70, 101, 77, 701)
    "inherit_main": "(inherit main)",
    "same_as_main": "Same as the main model",
    "type_model": "Type a model name…",
    "current": "{option} (current)",
    # deleting a session: the web's confirm button (ProjectSidebar.tsx:179), and the way out —
    # "Keep", recommended (the web's cancel still reads "Annullér", ConfirmDialog.tsx:55)
    "keep": "Keep",
    "delete": "Delete",
    # a model server's key, as Settings' KeyInput words it (SettingsPanel.tsx:176-185), and the
    # CLI's own question when an address with a stored key changes (plan CLI B3, Task 2)
    "no_key": "none",
    "type_new_key": "Type a new key…",
    "remove_key": "Remove key",
    "keep_stored_key": "Keep the stored key",
    "remove": "Remove",
    # a branch card, verbatim (Actions.tsx:95-127)
    "landing_interrupted": "Landing interrupted",
    "did_not_land": "Did not land",
    "landing_conflict": "Landing conflict",
    "keep_branch": "Keep the branch",
    "land_again": "Try landing it again",
    "discard_it": "Discard it",
}


@dataclass
class Ask:
    """What the widget shows. `question` is (role, text) fragments — role "" is the text colour,
    otherwise a theme role (the command of an approval reads in the tool colour)."""
    question: list[tuple[str, str]]
    options: list[str] = field(default_factory=list)
    multi: bool = False
    text_option: int | None = None     # the option that opens a line of free text
    free_text: bool = False            # no list: a line of text straight away
    password: bool = False
    default: int = 0
    waiting: bool = True               # the agent waits on it: it blinks
    cancel_hint: str = WORDS["stop"]
    label: str = ""                    # what scrollback calls it, when not the whole question
    optional: bool = False             # free text: Enter on an empty line answers "" (no reason)

    @property
    def plain_question(self) -> str:
        return "".join(text for _, text in self.question)


@dataclass
class Answer:
    index: int | None = None           # the option chosen (single choice)
    picked: list[int] = field(default_factory=list)   # the options ticked, in order (multi)
    text: str = ""                     # what was typed (free text, "Other…", a password)


# ---- the agent's questions as Asks, and Answers as what the server takes -------------------
def clarify_asks(ev: dict) -> list[Ask]:
    """One Ask for a question, or one per question of an area card."""
    questions = ev.get("questions") or []
    if questions:
        asks = []
        for q in questions:
            options = [str(o) for o in q.get("options") or []]
            rec = q.get("recommended")
            asks.append(Ask(question=[("", str(q.get("question") or ""))], options=options,
                            multi=bool(q.get("multi")),
                            default=options.index(rec) if rec in options else 0))
        return asks
    options = [str(o) for o in ev.get("options") or []]
    question = [("", str(ev.get("question") or ""))]
    if not options:
        return [Ask(question=question, free_text=True)]
    return [Ask(question=question, options=options + [WORDS["other"]],
                multi=bool(ev.get("multi")), text_option=len(options))]


def _one(ask: Ask, a: Answer) -> str:
    if ask.multi:
        parts = [ask.options[i] for i in a.picked if i != ask.text_option]
        if a.text.strip():
            parts.append(a.text.strip())
        return ", ".join(parts)
    if a.text.strip() or a.index is None or a.index == ask.text_option:
        return a.text.strip()
    return ask.options[a.index]


def clarify_answer(ev: dict, asks: list[Ask], answers: list[Answer]) -> str:
    if ev.get("questions"):
        return json.dumps({"answers": [{"question": ask.plain_question, "answer": _one(ask, a)}
                                       for ask, a in zip(asks, answers)]})
    return _one(asks[0], answers[0])


def approval_ask(ev: dict) -> Ask:
    command = str(ev.get("command") or "").strip()
    if "\n" in command or len(command) > 60:
        question = [("", WORDS["run_long"] + "\n"), ("tool", command)]
    else:
        question = [("", WORDS["run"]), ("tool", command), ("", "?")]
    return Ask(question=question, options=[WORDS["yes"], WORDS["no_instead"]])


def app_access_ask(ev: dict) -> Ask:
    """Computer use: "Glyph wants to see and operate <App> — allow for this session?", as the server
    worded it. Yes / No, and nothing after a No: the run carries on without the app."""
    question = str(ev.get("question") or "").strip() or \
        f"Glyph wants to see and operate {ev.get('app') or 'an app'} — allow for this session?"
    return Ask(question=[("", question)], options=[WORDS["yes"], WORDS["no"]])


def instead_ask() -> Ask:
    return Ask(question=[("", WORDS["instead"])], free_text=True, cancel_hint=WORDS["skip"])


def blocked_ask(ev: dict) -> Ask:
    """A blocked task's card: its title, the head of why it blocked, and the four decisions."""
    title = str(ev.get("title") or ev.get("task_id") or "")
    feedback = str(ev.get("feedback") or "").strip()
    lines = feedback.splitlines()
    if len(lines) > FEEDBACK_LINES:
        feedback = "\n".join(lines[:FEEDBACK_LINES] + ["…"])
    label = WORDS["blocked"].format(title=title)
    question = [("", label)] + ([("muted", "\n" + feedback)] if feedback else [])
    return Ask(question=question, cancel_hint=WORDS["later"], label=label,
               options=[WORDS["retry"], WORDS["decompose"], WORDS["skip_task"], WORDS["fix"]])


def conflict_title(card: dict) -> str:
    """The web card's title (Actions.tsx:104-105)."""
    kind = str(card.get("kind") or "")
    if kind == "interrupted":
        return WORDS["landing_interrupted"]
    return WORDS["did_not_land"] if kind and kind != "conflict" else WORDS["landing_conflict"]


def conflict_ask(card: dict) -> Ask:
    """A branch card's three answers, Keep marked and highlighted — what the web marks (Actions.tsx
    :119-127). The card itself (its reason and the commands to run by hand) is printed above the
    box, whole, so it can be copied. Nothing awaits it: refusing it only closes it."""
    label = f"{conflict_title(card)}: {card.get('task') or card.get('branch') or ''}"
    return Ask(question=[("", label)], label=label, cancel_hint=WORDS["later"], default=0,
               options=[recommended(WORDS["keep_branch"]), WORDS["land_again"],
                        WORDS["discard_it"]])


def recommended(option: str) -> str:
    """An option marked as the one Glyph recommends — the same one the app marks."""
    return WORDS["recommended"].format(option=option)


def password_ask(ev: dict) -> Ask:
    return Ask(question=[("", str(ev.get("prompt") or "Password"))], free_text=True,
               password=True)


def answer_text(ask: Ask, a: Answer) -> str:
    """What the answer reads as in scrollback — never a password."""
    if ask.password:
        return WORDS["sent"]
    if ask.options in ([WORDS["yes"], WORDS["no_instead"]], [WORDS["yes"], WORDS["no"]]):
        return WORDS["yes"] if a.index == 0 else WORDS["no"]
    return _one(ask, a)


def read_line(ask: Ask, line: str) -> Answer:
    """A pipe's answer: an option's number (or y/n for an approval), else the line as text."""
    reply = line.strip()
    if ask.options == [WORDS["yes"], WORDS["no_instead"]]:
        low = reply.casefold()
        if low in ("1", "y", "yes"):
            return Answer(index=0)
        return Answer(index=1, text="" if low in ("2", "n", "no") else reply)
    if ask.options == [WORDS["yes"], WORDS["no"]]:
        return Answer(index=0 if reply.casefold() in ("1", "y", "yes") else 1)
    numbers = [int(n) - 1 for n in re.findall(r"\d+", reply)] \
        if re.fullmatch(r"[\d,\s]+", reply or "x") else []
    real = [n for n in numbers if 0 <= n < len(ask.options) and n != ask.text_option]
    if ask.multi and real:
        return Answer(picked=real)
    if not ask.multi and len(real) == 1:
        return Answer(index=real[0])
    return Answer(index=ask.text_option, text=reply)


def plain_lines(ask: Ask) -> list[str]:
    lines = ["? " + ask.plain_question.strip()]
    lines += [f"  {i + 1}. {o}" for i, o in enumerate(ask.options) if i != ask.text_option]
    return lines


# ---- drawing ------------------------------------------------------------------------------------
Line = list[tuple[str, str]]


def _wrap(frags: list[tuple[str, str]], width: int) -> list[Line]:
    """Styled text broken into lines of at most `width` cells, at spaces where it can."""
    lines: list[Line] = [[]]
    col = 0
    for style, text in frags:
        for part in re.split(r"(\n| )", text):
            if part == "\n":
                lines.append([])
                col = 0
                continue
            if not part or (part == " " and col == 0):
                continue
            if col + len(part) > width:
                if part == " ":
                    continue
                if col:
                    lines.append([])
                    col = 0
                while len(part) > width:
                    lines[-1].append((style, part[:width]))
                    lines.append([])
                    part = part[width:]
            lines[-1].append((style, part))
            col += len(part)
    return lines or [[]]


def _clip(s: str, n: int) -> str:
    return s if len(s) <= n else s[: max(0, n - 1)] + "…"


class Chooser:
    """One question on screen until it is answered (`run` → Answer), refused with Esc/Ctrl+C
    (→ None, `key` says which), or withdrawn by the caller (`withdraw` → None, `gone` says why).
    `withdrawable=False` marks one the caller must not take away (what to do instead of a
    denied command: the person's instruction outlives the run it was about)."""

    def __init__(self, ask: Ask, theme: CliTheme, *, input: Any = None, output: Any = None,
                 clock: Callable[[], float] = time.monotonic, above: str = "",
                 below: str = "", withdrawable: bool = True) -> None:
        self.ask = ask
        self.theme = theme
        self.clock = clock
        self._input = input
        self._output = output
        self.above = above.rstrip("\n")    # what the live region showed, frozen, around the box
        self.below = below.rstrip("\n")
        self.selected = min(max(ask.default, 0), max(len(ask.options) - 1, 0))
        self.picked: list[int] = []
        self.typing = ask.free_text or ask.password or not ask.options
        self.ready = False                 # keys typed now reach this widget
        self.key = ""                      # "escape" | "c-c" when refused
        self.withdrawable = withdrawable
        self.gone = ""                     # why it went without an answer
        self._since = clock()
        self._app = None
        self._withdrawn = False
        self._retired = False              # a password box whose question went: it only closes

    # ---- the drawing (pure: what `run` puts on screen) --------------------------------------
    def _colour(self, role: str) -> str:
        return f"fg:{self.theme.colors[role]}"

    def _blink_on(self, now: float) -> bool:
        return (self.ask.waiting and not self._retired
                and int((now - self._since) / BLINK_SECONDS) % 2 == 0)

    def _border(self, now: float) -> str:
        return self._colour("warn") if self._blink_on(now) else self._colour("border")

    def _marker(self, now: float) -> str:
        if not self.ask.waiting:
            return self._colour("warn")
        return self._border(now)

    @staticmethod
    def box_width(cols: int) -> int:
        return max(20, min(cols, MAX_WIDTH))

    def _row(self, frags: Line, inner: int, border: str) -> Line:
        used = sum(len(t) for _, t in frags)
        return [(border, "│ "), *frags, ("", " " * max(0, inner - used)), (border, " │")]

    def _hint(self) -> str:
        if self._retired:
            return f"{self.gone} — {WORDS['close']}"
        if self.ask.password:
            return " · ".join((WORDS["type"], self.ask.cancel_hint, WORDS["secret"]))
        if self.typing:
            back = WORDS["back"] if self.ask.options and not self.ask.free_text \
                else self.ask.cancel_hint
            return f"{WORDS['type']} · {back}"
        return f"{WORDS['tick'] if self.ask.multi else WORDS['move']} · {self.ask.cancel_hint}"

    def lines(self, cols: int, now: float | None = None) -> tuple[list[Line], list[Line]]:
        """The box above the text line (border, question, options) and below it (hint, border)."""
        now = self.clock() if now is None else now
        width = self.box_width(cols)
        inner = width - 4
        border = self._border(now)
        c = self.theme.colors
        top: list[Line] = [[(border, "┌" + "─" * (width - 2) + "┐")]]
        question = [(self._colour(role) if role else self._colour("text"), text)
                    for role, text in self.ask.question]
        for i, line in enumerate(_wrap(question, inner - 2)):
            lead = [(self._marker(now), "? ")] if i == 0 else [("", "  ")]
            top.append(self._row(lead + line, inner, border))
        pick = c["warn"] if self.ask.waiting else c["accent"]
        for i, option in enumerate(self.ask.options):
            box = ""
            if self.ask.multi:
                box = "  " if i == self.ask.text_option else "☑ " if i in self.picked else "☐ "
            label = _clip(f"{box}{i + 1}. {option}", inner - 2)
            if i == self.selected:
                top.append(self._row([(f"bg:{pick} fg:{c['bg']}", "❯ " + label)], inner, border))
            else:
                top.append(self._row([(self._colour("muted"), "  " + label)], inner, border))
        bottom = [self._row([(self._colour("dim"), _clip(self._hint(), inner))], inner, border),
                  [(border, "└" + "─" * (width - 2) + "┘")]]
        return top, bottom

    # ---- the keys ----------------------------------------------------------------------------
    def withdraw(self, why: str = "") -> None:
        """Take the question away without an answer (it went elsewhere, or the run ended). A
        password box the person can see stays until they close it, keeping what they type."""
        self.gone = why or self.gone or "gone"
        if self.ask.password and self.running:
            self._retired = True
            self._app.invalidate()
            return
        self._withdrawn = True
        self._exit(None)

    @property
    def running(self) -> bool:
        return self._app is not None and self._app.is_running

    def _exit(self, result: Answer | None) -> None:
        app = self._app
        if app is None or not app.is_running or app.future is None or app.future.done():
            return
        app.exit(result=result)

    def _open_text(self) -> None:
        self.typing = True
        if self._app is not None:
            self._app.layout.focus(self._entry)

    def _choose_current(self) -> None:
        i = self.selected
        if i == self.ask.text_option:
            self._open_text()
        elif self.ask.multi:
            self._exit(Answer(picked=self.picked or [i]))
        else:
            self._exit(Answer(index=i))

    def _toggle(self, i: int) -> None:
        if i == self.ask.text_option:
            self.selected = i
            self._open_text()
        elif i in self.picked:
            self.picked.remove(i)
        else:
            self.picked.append(i)

    def _submit_text(self, buffer) -> bool:
        if self._retired:                  # the question is gone: Enter only closes the box
            self._exit(None)
            return False
        text = buffer.text
        if not text.strip() and not self.picked and not self.ask.optional:
            return True                    # nothing to send yet: keep the (empty) line
        if self.ask.multi:
            self._exit(Answer(picked=list(self.picked), text=text.strip()))
        else:
            self._exit(Answer(index=self.ask.text_option, text=text if self.ask.password
                              else text.strip()))
        return False                       # the buffer is reset: a password leaves no copy

    def _build(self):
        from prompt_toolkit.application import Application
        from prompt_toolkit.filters import Condition
        from prompt_toolkit.formatted_text import ANSI
        from prompt_toolkit.history import DummyHistory
        from prompt_toolkit.key_binding import KeyBindings
        from prompt_toolkit.layout import (ConditionalContainer, HSplit, Layout, VSplit, Window)
        from prompt_toolkit.layout.controls import FormattedTextControl
        from prompt_toolkit.layout.dimension import Dimension
        from prompt_toolkit.widgets import TextArea

        def cols() -> int:
            try:
                return app.output.get_size().columns
            except Exception:
                return 80

        def flat(lines: list[Line]) -> list[tuple[str, str]]:
            out: list[tuple[str, str]] = []
            for n, line in enumerate(lines):
                if n:
                    out.append(("", "\n"))
                out.extend(line)
            return out

        listing = Condition(lambda: not self.typing)
        typing = Condition(lambda: self.typing)
        self._entry = TextArea(
            multiline=False, password=self.ask.password, history=DummyHistory(),
            accept_handler=self._submit_text, style=self._colour("text"),
            width=lambda: Dimension.exact(self.box_width(cols()) - 6))
        top = Window(FormattedTextControl(lambda: flat(self.lines(cols())[0]), focusable=True,
                                          show_cursor=False), dont_extend_height=True)
        entry = ConditionalContainer(VSplit([
            Window(FormattedTextControl(lambda: [(self._border(self.clock()), "│ "),
                                                 (self._colour("accent"), "❯ ")]), width=4),
            self._entry,
            Window(FormattedTextControl(lambda: [(self._border(self.clock()), " │")]), width=2),
            Window(),
        ], height=1), filter=typing)
        bottom = Window(FormattedTextControl(lambda: flat(self.lines(cols())[1])),
                        dont_extend_height=True)
        parts = []
        if self.above:
            parts.append(Window(FormattedTextControl(ANSI(self.above)), dont_extend_height=True))
        parts += [top, entry, bottom]
        if self.below:
            parts.append(Window(FormattedTextControl(ANSI(self.below)), dont_extend_height=True))

        kb = KeyBindings()
        n_opts = len(self.ask.options)

        @kb.add("up", filter=listing)
        @kb.add("k", filter=listing)
        def _up(event):
            self.selected = (self.selected - 1) % n_opts

        @kb.add("down", filter=listing)
        @kb.add("j", filter=listing)
        def _down(event):
            self.selected = (self.selected + 1) % n_opts

        @kb.add("enter", filter=listing)
        def _enter(event):
            self._choose_current()

        @kb.add("space", filter=listing & Condition(lambda: self.ask.multi))
        def _space(event):
            self._toggle(self.selected)

        for n in range(1, min(n_opts, 9) + 1):
            @kb.add(str(n), filter=listing)
            def _number(event, i=n - 1):
                if self.ask.multi:
                    self._toggle(i)
                else:
                    self.selected = i
                    self._choose_current()

        @kb.add("escape", filter=listing)
        @kb.add("c-c")
        def _refuse(event):
            self.key = "c-c" if event.key_sequence[0].key == "c-c" else "escape"
            self._exit(None)

        @kb.add("escape", filter=typing)
        def _back(event):
            if self.ask.free_text or self.ask.password or not self.ask.options:
                self.key = "escape"
                self._exit(None)
            else:
                self.typing = False
                self._entry.text = ""
                event.app.layout.focus(top)

        app = Application(
            layout=Layout(HSplit(parts), focused_element=self._entry if self.typing else top),
            key_bindings=kb, full_screen=False, erase_when_done=True, mouse_support=False,
            refresh_interval=BLINK_SECONDS if self.ask.waiting else None,
            input=self._input, output=self._output)
        return app

    async def run(self) -> Answer | None:
        from prompt_toolkit.input.typeahead import get_typeahead, store_typeahead

        if self._withdrawn:
            return None
        self._app = app = self._build()
        # What was typed during the turn waits for the next `›` prompt: fed to this widget it
        # would answer the question ("1" = Yes) without the person having seen it.
        held = get_typeahead(app.input)

        def ready() -> None:
            self.ready = True

        try:
            return await app.run_async(pre_run=ready)
        finally:
            self.ready = False
            self._entry.text = ""
            store_typeahead(app.input, held + get_typeahead(app.input))
