"""The model-facing `computer` tool: see and operate ONE native app on the person's Mac.

The model never names a pid, a raw driver tool or a delivery mode. It names an app, and a window,
an element or a pixel from Glyph's own latest look; code resolves each against the driver's answer
and checks it before every action (decisions D2, D3):

- `open` resolves the app by the bundle id the driver reports, refuses the apps Glyph never
  operates (scope.refused_app), checks macOS permissions, and asks the person on a card the first
  time this conversation wants that app. Auto-approve does not answer the card (D7).
- every other action re-reads pid → bundle id (`list_apps`) and window → pid (`list_windows`), so
  a quit-and-reused pid or another app's window id is refused, not acted on. In a browser, a
  window showing Glyph's own page is refused too (scope.check_browser_window).
- actions go in the background (D4). An `unverifiable` effect is reported as sent-not-confirmed:
  never as done, and never as a failure.

It never runs unattended (D6): the engine binds it only for a normal session's top-level run, and
it re-checks who is watching when it is called.
"""
from __future__ import annotations

import asyncio
from typing import Callable, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from glyph import config
from glyph.plugins.computer import driver
from glyph.plugins.computer.client import ActionResult, AppRow, DriverError, Look, WindowRow
from glyph.plugins.computer.control import STOPPED, Controller, Halted, LeaseHeld
from glyph.plugins.computer.scope import (ScopeError, check_browser_window, check_keys, check_menu,
                                          check_point, check_url, check_window, is_browser,
                                          refused_app, resolve_app, same_app)
from glyph.tools.base import Tool

_UNATTENDED = ("Refused: no one is watching this run, and Glyph never operates an app on the "
               "person's Mac without them.")
_UNVERIFIABLE = ("Sent. Cua Driver could not confirm it took effect in the background — look again to "
                 "see what happened before repeating it. Glyph did not switch to the foreground.")
LAUNCH_POLLS = 10
LAUNCH_POLL_S = 0.3
_UNREPORTED = "The driver did not say whether this took effect — look again to check."


class ComputerArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["open", "look", "click", "double_click", "right_click", "type", "key", "scroll",
                    "menu", "done"]
    app: str = ""
    window: Optional[int] = None
    element: Optional[int] = None
    x: Optional[float] = None
    y: Optional[float] = None
    text: str = ""
    key: str = ""
    modifiers: list[str] = Field(default_factory=list)
    direction: Optional[Literal["up", "down", "left", "right"]] = None
    amount: int = 3
    path: list[str] = Field(default_factory=list)
    url: str = ""


def _err(message: str) -> dict:
    return {"ok": False, "error": message}


def _is_expired_capture(text: str | None) -> bool:
    low = (text or "").lower()
    return "capture has expired" in low or "capture_expired" in low or (
        "capture binding failed" in low and "expired" in low
    )


class ComputerTool(Tool):
    name = "computer"
    description = (
        "See and operate ONE native app on the person's Mac, in the background (the mouse does "
        "not move). Only apps the person approves: the first `open` of an app asks them. "
        "open(app) → look → click(element) / type(element,text) / key / scroll / menu(path) → look "
        "again to check what happened. Use element numbers from the latest look; x,y only for what "
        "the elements lack, in pixels of the latest picture. `done` when finished. In a browser "
        "(Safari, Chrome, …), open(app, url) opens a web address in it — do that instead of "
        "typing in the address bar."
    )
    args_model = ComputerArgs
    #: The first `open` of an app waits on the person's card, which has no timeout by design. Each
    #: driver call is bounded by COMPUTER_CALL_TIMEOUT on the dedicated manager (D12).
    waits_for_human = True

    def __init__(self, controller: Controller) -> None:
        self._ctl = controller
        self._sid: Optional[str] = None
        self._emit: Optional[Callable] = None
        self._approvals = None
        self._attended: Callable[[], bool] = lambda: False
        self._refuse: Callable[[str], bool] = lambda what: False
        self._vision: Callable[[], bool] = lambda: False
        self._current: Optional[AppRow] = None
        self._looks: dict[tuple[int, int], Look] = {}

    def bind_run(self, *, session_id: str, kind: str, emit: Callable, approvals,
                 attended: Callable[[], bool], refuse_unattended: Callable[[str], bool],
                 vision: Callable[[], bool]) -> None:
        """Set by the engine for the main run of a session (never a sub-agent's registry)."""
        self._sid = session_id
        self._kind = kind
        self._emit = emit
        self._approvals = approvals
        self._attended = attended
        self._refuse = refuse_unattended
        self._vision = vision
        self._ctl.bind(session_id, emit)

    async def run(self, args: ComputerArgs) -> dict:
        if self._sid is None or self._emit is None:
            return _err("The computer tool is not available in this run (only a conversation's own "
                        "run, with the person there, may operate an app).")
        if not self._attended():
            self._refuse(f"{args.action} {args.app}".strip())
            return _err(_UNATTENDED)
        try:
            if args.action == "open":
                return await self._open(args)
            if args.action == "done":
                name = self._current.name if self._current else "the app"
                await self._ctl.done(self._sid)
                return {"ok": True, "did": f"stopped operating {name}",
                        "note": "The person's permission for this app stays for this conversation."}
            return await self._act(args)
        except Halted:
            return _err(STOPPED)
        except (ScopeError, LeaseHeld) as e:
            return _err(str(e))
        except driver.RealDriverForbidden as e:
            return _err(f"Cua Driver is off limits here: {e}")
        except DriverError as e:
            return _err(f"Cua Driver: {e}")

    # ---- open ------------------------------------------------------------------------------
    async def _open(self, args: ComputerArgs) -> dict:
        sid, ctl = self._sid, self._ctl
        why = ctl.lease_blocks(sid)
        if why:
            return _err(why)
        if not args.app.strip():
            return _err("name the app to open, e.g. computer(action='open', app='Calculator')")
        url = None
        if args.url.strip():
            try:
                url = check_url(args.url, glyph_port=config.SERVER_PORT)
            except ScopeError as e:
                return _err(str(e))

        async def resolve():
            client = await ctl.client(sid)
            row = resolve_app(await client.list_apps(), args.app)
            refused = refused_app(row.bundle_id, driver_bundle=ctl.driver_bundle())
            if refused:
                raise ScopeError(f"Glyph does not operate {row.name}: {refused}.")
            if url and not is_browser(row.bundle_id):
                raise ScopeError(f"{row.name} is not a web browser: a url opens only in one")
            perms = await client.permissions()
            missing = [n for n, v in (("Accessibility", perms.accessibility),
                                      ("Screen Recording", perms.screen_recording)) if v is False]
            if missing:
                raise ScopeError(f"Cua Driver does not have the macOS {' and '.join(missing)} "
                                 f"permission. Grant it as Settings → Computer use shows, then try again.")
            return client, row

        client, row = await ctl.run(sid, resolve)
        if not ctl.granted(sid, row.bundle_id):
            allowed = await ctl.ask(sid, row, emit=self._emit, approvals=self._approvals)
            if not allowed:
                return _err(f"The person did not allow Glyph to operate {row.name}.")
            why = ctl.lease_blocks(sid)
            if why:
                return _err(why)

        focus = {"kept": None}

        async def go():
            ctl.take_lease(sid, row)
            live = row
            if row.running and row.pid is not None:
                if url:
                    focus["kept"] = (await client.launch(row.bundle_id, url=url)).focus_kept
            else:
                launched = await client.launch(row.bundle_id, url=url)
                focus["kept"] = launched.focus_kept
                # D2: the pid the launch answered is believed only once the app list says that pid
                # IS this bundle — a moment after a launch the list may not show it yet.
                live = None
                for _ in range(LAUNCH_POLLS):
                    live = next((a for a in await client.list_apps()
                                 if same_app(a.bundle_id, row.bundle_id) and a.running
                                 and a.pid is not None
                                 and (launched.pid is None or a.pid == launched.pid)), None)
                    if live is not None:
                        break
                    await asyncio.sleep(LAUNCH_POLL_S)
                if live is None:
                    raise DriverError(f"{row.name} did not start")
                ctl.take_lease(sid, live)
            return live, await client.list_windows(live.pid)

        live, windows = await ctl.run(sid, go)
        self._current = live
        out = {"ok": True, "app": live.name, "bundle_id": live.bundle_id,
               "windows": [{"window": w.window_id, "title": w.title} for w in windows],
               "next": "look at it before acting"}
        if url:
            out["opened"] = url
        if focus["kept"] is False:
            # What the driver reported, said as it is: the background launch did not hold.
            out["note"] = f"{live.name} took the focus when it started, despite the background launch."
        return out

    # ---- every other action ----------------------------------------------------------------
    def _shape(self, args: ComputerArgs) -> Optional[str]:
        """What is wrong with the arguments themselves, before anything is asked of the driver."""
        a = args.action
        if a in ("click", "double_click", "right_click"):
            has_el = args.element is not None
            has_pt = args.x is not None or args.y is not None
            if has_el == has_pt:
                return "give exactly one target: an element number from the latest look, or x and y"
            if has_pt and (args.x is None or args.y is None):
                return "a point needs both x and y"
        elif a == "type":
            if args.element is None:
                return ("type needs `element`: the number of a text field from the latest look, so "
                        "the text cannot land in whatever has focus")
            if not args.text:
                return "type needs `text`"
            if len(args.text) > config.COMPUTER_TYPE_MAX_CHARS:
                return (f"at most {config.COMPUTER_TYPE_MAX_CHARS} characters per type action — "
                        "split it into several")
        elif a == "key":
            check_keys(args.key, args.modifiers)
        elif a == "scroll":
            if args.direction is None:
                return "scroll needs `direction`: up, down, left or right"
        elif a == "menu":
            check_menu(args.path)
        return None

    async def _act(self, args: ComputerArgs) -> dict:
        sid, ctl = self._sid, self._ctl
        problem = self._shape(args)
        if problem:
            return _err(problem)
        if self._current is None and not args.app.strip():
            return _err("open the app first: computer(action='open', app='<App>')")

        async def work():
            client = await ctl.client(sid)
            apps = await client.list_apps()
            cur = self._current
            if args.app.strip() and not (cur and (same_app(args.app.strip(), cur.bundle_id)
                                                  or args.app.strip().casefold() == cur.name.casefold())):
                row = resolve_app(apps, args.app)
                if not ctl.granted(sid, row.bundle_id):
                    raise ScopeError(f"open {row.name} first — the person has not allowed Glyph to "
                                     "operate it in this conversation")
                cur = row
            # pid → bundle id again (D2): a pid the app quit and another app reused is not the app.
            if cur.pid is None or not any(a.pid == cur.pid and a.running and same_app(a.bundle_id, cur.bundle_id)
                                          for a in apps):
                self._current = None
                raise ScopeError(f"{cur.name} is no longer running — open it again")
            if not ctl.granted(sid, cur.bundle_id):
                raise ScopeError(f"open {cur.name} first — the person has not allowed it")
            ctl.take_lease(sid, cur)
            self._current = cur
            windows = await client.list_windows(cur.pid)
            win = self._window(windows, cur, args.window)
            if is_browser(cur.bundle_id):
                check_browser_window(win)
            return await self._do(client, cur, win, args)

        return await ctl.run(sid, work)

    @staticmethod
    def _window(windows: list[WindowRow], app: AppRow, wanted: Optional[int]) -> WindowRow:
        if wanted is not None:
            return check_window(windows, app.pid, wanted)
        mine = [w for w in windows if w.pid == app.pid]
        if not mine:
            raise ScopeError(f"{app.name} has no open window")
        # The frontmost of the app's windows on screen: the highest integer z_index (the driver's
        # own rule — a null z_index means "unknown", never "behind"), else the first on screen.
        shown = [w for w in mine if w.on_screen] or mine
        ranked = [w for w in shown if w.z_index is not None]
        return max(ranked, key=lambda w: w.z_index) if ranked else shown[0]

    async def _do(self, client, app: AppRow, win: WindowRow, args: ComputerArgs) -> dict:
        pid, wid = app.pid, win.window_id
        a = args.action
        if a == "look":
            look = await client.window_state(pid, wid, screenshot=True)
            self._looks[(pid, wid)] = look
            elements = look.elements_md or ""
            cap = config.COMPUTER_TREE_CHARS
            if len(elements) > cap:
                elements = elements[:cap] + "\n… (cut)"
            out = {"ok": True, "app": app.name, "window": wid, "title": win.title,
                   "size": list(look.image_size) if look.image_size else None,
                   "elements": elements}
            if look.image_b64:
                # The person always sees it; the model only with vision on (images/tool.py's rule).
                out["screenshot_b64" if self._vision() else "preview_b64"] = look.image_b64
            return out

        look = self._looks.get((pid, wid))
        if a in ("click", "double_click", "right_click"):
            if look is None:
                raise ScopeError("look at the window first: element numbers and x,y come from the "
                                 "latest look")
            if args.element is not None:
                r = await client.click(pid, wid, element=args.element, snapshot_id=look.snapshot_id,
                                       kind=a)
                target = f"element {args.element}"
            else:
                check_point(args.x, args.y, look.image_size)
                r = await client.click(pid, wid, x=args.x, y=args.y, snapshot_id=look.snapshot_id,
                                       capture_id=look.capture_id, kind=a)
                # Slow local reasoning models routinely spend >60s thinking after `look`, causing
                # Cua Driver's capture TTL to expire before the point click arrives. Re-capture once
                # and retry automatically when the window's pixel geometry is unchanged; if the
                # window resized, refuse safely so stale coordinates never click the wrong target.
                if not r.ok and _is_expired_capture(r.text):
                    fresh = await client.window_state(pid, wid, screenshot=True)
                    self._looks[(pid, wid)] = fresh
                    if fresh.image_size and fresh.image_size == look.image_size and fresh.capture_id:
                        r = await client.click(pid, wid, x=args.x, y=args.y,
                                               snapshot_id=fresh.snapshot_id,
                                               capture_id=fresh.capture_id, kind=a)
                    else:
                        return _err("capture expired and the window size changed — call look again "
                                    "before clicking")
                target = f"point ({args.x:g}, {args.y:g})"
            verb = {"click": "click", "double_click": "double-click", "right_click": "right-click"}[a]
            return self._result(verb, target, app, r)
        if a == "type":
            if look is None:
                raise ScopeError("look at the window first: the element number comes from the latest look")
            r = await client.type_text(pid, wid, args.element, args.text, look.snapshot_id)
            return self._result("type", f"{len(args.text)} characters into element {args.element}", app, r)
        if a == "key":
            key, mods = check_keys(args.key, args.modifiers)
            r = await client.press_key(pid, wid, key, mods)
            return self._result("press", "+".join([*mods, key]), app, r)
        if a == "scroll":
            amount = max(1, min(int(args.amount), config.COMPUTER_SCROLL_MAX))
            if args.element is not None and look is None:
                raise ScopeError("look at the window first: the element number comes from the latest look")
            r = await client.scroll(pid, wid, args.direction, amount, element=args.element,
                                    snapshot_id=look.snapshot_id if look else None)
            return self._result("scroll", f"{args.direction} {amount}", app, r)
        if a == "menu":
            path = check_menu(args.path)
            r = await client.invoke_menu(pid, wid, path)
            return self._result("choose", " → ".join(path), app, r)
        raise ScopeError(f"unknown action {a!r}")

    @staticmethod
    def _result(verb: str, target: str, app: AppRow, r: ActionResult) -> dict:
        """What the driver reported, never more (a line that replaces a transcript must not lie)."""
        out: dict = {"ok": r.ok, "did": f"{verb} {target} in {app.name}", "effect": r.effect}
        if r.effect == "unverifiable":
            # Sent, not failed: the driver delivered it and could not confirm the effect. Read as an
            # error, every landed click in acceptance run 2 sent the model flailing between clicks
            # and keys; "unconfirmed — look" is what is actually known.
            out["ok"] = True
            out["verified"] = False
            out["note"] = _UNVERIFIABLE
        elif not r.ok:
            out["error"] = r.text or "the driver reported a failure"
        elif not r.effect:
            out["note"] = _UNREPORTED
        return out
