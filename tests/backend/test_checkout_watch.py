"""A run's agents share one checkout, and a review only reports. Asked of git, said where it is read.

On 2026-10-11 (session 4009c88d) four `review` sub-agents were told "READ-ONLY ... do not change
files" in their task text, and nothing else held them to it. The acme.example reviewer ran
`npm install --save-exact react@18.3.1` (package.json and package-lock.json changed), started
`npm run build` in the background, and put both files back with `git checkout --` two minutes
later. Ten seconds into that, the main run ran `npm run build` in the same folder and drew its
conclusion from a build of the reviewer's experiment. A check of git at the reviewer's END would
have read clean: it had restored the files itself. These tests hold the two things that would have
told: the reviewer is told after the command that changed the checkout (and its report says so),
and the main run is told, on the build's own result, whose half-finished state it measured.
"""
import asyncio
import os
import subprocess

from glyph.agent.checkout_watch import Ledger, Watch


def _git(root, *args):
    subprocess.run(["git", *args], cwd=root, check=True,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _repo(path):
    path.mkdir(parents=True, exist_ok=True)
    _git(path, "init", "-q", "-b", "main")
    _git(path, "config", "user.email", "t@example.com")
    _git(path, "config", "user.name", "T")
    (path / "package.json").write_text('{"react": "^18"}\n')
    (path / "README.md").write_text("site\n")
    _git(path, "add", "package.json", "README.md")
    _git(path, "commit", "-qm", "first")
    return path


def _ok():
    return {"ok": True, "exit_code": 0, "stdout": "", "stderr": ""}


async def _run(watch, cwd, text, effect=None, result=None):
    async def call():
        if effect is not None:
            effect()
        return dict(result or _ok())
    return await watch.around(cwd, text, call)


# ── which repositories a command is about ───────────────────────────────────────────────────

def test_a_command_is_about_the_repository_it_runs_in_or_names(tmp_path):
    site, api = _repo(tmp_path / "site.com"), _repo(tmp_path / "api")
    ledger = Ledger([str(site), str(api)])
    top = lambda p: os.path.realpath(str(p))                                # noqa: E731
    assert ledger.touched("npm run build", str(site)) == [top(site)]
    assert ledger.touched(f"cd {site} && npm run build", str(tmp_path)) == [top(site)]
    assert ledger.touched("cd site.com && npm run build", str(tmp_path)) == [top(site)]
    assert ledger.touched("ls", str(tmp_path)) == []
    # a name that only CONTAINS another part's name is not that part
    assert ledger.touched("cat mysite.com.bak", str(tmp_path)) == []


# ── a review only reports: told at once, and its report says so ─────────────────────────────

async def test_a_review_that_changes_a_tracked_file_is_told_at_once(tmp_path):
    site = _repo(tmp_path / "site.com")
    watch = Watch(Ledger([str(site)]), "d1", "review site.com", report_only=True)
    await watch.start()
    out = await _run(watch, str(site), "npm install --save-exact react@18.3.1",
                     lambda: (site / "package.json").write_text('{"react": "18.3.1"}\n'))
    assert out["ok"] is True                         # informed, not blocked: the command ran
    said = out["changed_checkout"]
    assert "package.json" in said and "site.com" in said
    assert "only reviews" in said
    assert "README.md" not in said


async def test_a_review_that_changes_nothing_hears_nothing(tmp_path):
    site = _repo(tmp_path / "site.com")
    watch = Watch(Ledger([str(site)]), "d1", "review site.com", report_only=True)
    await watch.start()
    out = await _run(watch, str(site), "npm audit")
    assert "changed_checkout" not in out and "shared_checkout" not in out
    assert await watch.close() == ""


async def test_a_change_put_back_before_the_end_is_still_in_the_report(tmp_path):
    """The incident's own shape: change, build, `git checkout --`. An end-only check reads clean."""
    site = _repo(tmp_path / "site.com")
    watch = Watch(Ledger([str(site)]), "d1", "review site.com", report_only=True)
    await watch.start()
    await _run(watch, str(site), "npm install react@18.3.1",
               lambda: (site / "package.json").write_text('{"react": "18.3.1"}\n'))
    back = await _run(watch, str(site), "git checkout -- package.json",
                      lambda: _git(site, "checkout", "--", "package.json"))
    assert "changed_checkout" not in back            # putting it back is not a new change
    line = await watch.close()
    assert "package.json" in line and "site.com" in line
    assert "put back" in line


async def test_a_change_left_at_the_end_is_said_to_be_left(tmp_path):
    site = _repo(tmp_path / "site.com")
    watch = Watch(Ledger([str(site)]), "d1", "review site.com", report_only=True)
    await watch.start()
    await _run(watch, str(site), "echo x > notes.txt",
               lambda: (site / "notes.txt").write_text("x\n"))
    line = await watch.close()
    assert "notes.txt" in line and "still" in line


async def test_dirt_that_was_there_before_the_review_is_not_its_change(tmp_path):
    site = _repo(tmp_path / "site.com")
    (site / "README.md").write_text("edited by the person\n")
    watch = Watch(Ledger([str(site)]), "d1", "review site.com", report_only=True)
    await watch.start()
    out = await _run(watch, str(site), "npm audit")
    assert "changed_checkout" not in out
    assert await watch.close() == ""


async def test_a_watch_that_is_not_report_only_never_runs_git_on_its_own_calls(tmp_path):
    site = _repo(tmp_path / "site.com")
    watch = Watch(Ledger([str(site)]), "main", "the main run")
    await watch.start()
    out = await _run(watch, str(site), "echo x > notes.txt",
                     lambda: (site / "notes.txt").write_text("x\n"))
    assert "changed_checkout" not in out             # the main run may change its own checkout
    assert await watch.close() == ""


# ── another agent's half-finished state is named on the measurement's result ───────────────

async def test_the_incident_main_run_is_told_whose_experiment_its_build_measured(tmp_path):
    root = tmp_path / "acme"
    site, api = _repo(root / "acme.example"), _repo(root / "acme-api")
    ledger = Ledger([str(site), str(api)])
    alive = {"p1": True}
    reviewer = Watch(ledger, "d1", "READ-ONLY code review af acme.example", report_only=True,
                     process_alive=lambda pid: alive.get(pid, False))
    main = Watch(ledger, "main", "the main run")
    await reviewer.start()
    await main.start()
    await _run(reviewer, str(root), f"cd {site} && npm install --save-exact react@18.3.1",
               lambda: (site / "package.json").write_text('{"react": "18.3.1"}\n'))
    await _run(reviewer, str(root), f"cd {site} && npm run build",
               result={"ok": True, "background": True, "process_id": "p1", "pid": 8086})
    out = await _run(main, str(root), f"cd {site} && npm run build 2>&1 | tail -40")
    said = out["shared_checkout"]
    assert "READ-ONLY code review af acme.example" in said
    assert "package.json" in said                    # the state it measured is not the checkout's
    assert "npm run build" in said                   # and a build of the same folder was running
    assert "acme.example" in said
    # the other repository is none of it
    quiet = await _run(main, str(root), f"cd {api} && composer validate")
    assert "shared_checkout" not in quiet


async def test_once_put_back_and_finished_there_is_nothing_left_to_warn_about(tmp_path):
    site = _repo(tmp_path / "site.com")
    ledger = Ledger([str(site)])
    alive = {"p1": True}
    reviewer = Watch(ledger, "d1", "review site.com", report_only=True,
                     process_alive=lambda pid: alive.get(pid, False))
    main = Watch(ledger, "main", "the main run")
    await reviewer.start()
    await _run(reviewer, str(site), "npm install react@18.3.1",
               lambda: (site / "package.json").write_text('{"react": "18.3.1"}\n'))
    await _run(reviewer, str(site), "npm run build",
               result={"ok": True, "background": True, "process_id": "p1", "pid": 1})
    await _run(reviewer, str(site), "git checkout -- package.json",
               lambda: _git(site, "checkout", "--", "package.json"))
    alive["p1"] = False                               # its build exited
    out = await _run(main, str(site), "npm run build")
    assert "shared_checkout" not in out


async def test_a_change_a_finished_review_left_behind_is_still_named(tmp_path):
    site = _repo(tmp_path / "site.com")
    ledger = Ledger([str(site)])
    reviewer = Watch(ledger, "d1", "review site.com", report_only=True)
    main = Watch(ledger, "main", "the main run")
    await reviewer.start()
    await _run(reviewer, str(site), "npm install react@18.3.1",
               lambda: (site / "package.json").write_text('{"react": "18.3.1"}\n'))
    await reviewer.close()
    out = await _run(main, str(site), "npm run build")
    assert "package.json" in out["shared_checkout"]
    assert "review site.com" in out["shared_checkout"]


async def test_two_commands_in_one_folder_at_the_same_time_are_each_told(tmp_path):
    site = _repo(tmp_path / "site.com")
    ledger = Ledger([str(site)])
    a = Watch(ledger, "d1", "review site.com")
    b = Watch(ledger, "main", "the main run")
    a_in, b_done = asyncio.Event(), asyncio.Event()

    async def slow():
        a_in.set()
        await b_done.wait()
        return _ok()

    task = asyncio.create_task(a.around(str(site), "npm run build", slow))
    await a_in.wait()
    out_b = await _run(b, str(site), "npm test")
    b_done.set()
    out_a = await task
    assert "npm run build" in out_b["shared_checkout"]
    assert "npm test" in out_a["shared_checkout"]     # it started while a's build was running


async def test_an_agent_is_never_warned_about_itself(tmp_path):
    site = _repo(tmp_path / "site.com")
    ledger = Ledger([str(site)])
    main = Watch(ledger, "main", "the main run", process_alive=lambda pid: True)
    await _run(main, str(site), "npm run dev",
               result={"ok": True, "background": True, "process_id": "p1", "pid": 1})
    out = await _run(main, str(site), "npm run build")
    assert "shared_checkout" not in out


async def test_a_finished_agents_background_process_no_longer_counts(tmp_path):
    """A dev server a sub-agent left running is the Processes tab's business, not a warning on
    every later command of the run."""
    site = _repo(tmp_path / "site.com")
    ledger = Ledger([str(site)])
    sub = Watch(ledger, "d1", "plain sub-task", process_alive=lambda pid: True)
    main = Watch(ledger, "main", "the main run")
    await _run(sub, str(site), "npm run dev",
               result={"ok": True, "background": True, "process_id": "p1", "pid": 1})
    assert "npm run dev" in (await _run(main, str(site), "npm test"))["shared_checkout"]
    await sub.close()
    assert "shared_checkout" not in await _run(main, str(site), "npm test")


async def test_a_call_that_raises_leaves_nothing_in_flight(tmp_path):
    site = _repo(tmp_path / "site.com")
    ledger = Ledger([str(site)])
    a = Watch(ledger, "d1", "review site.com")
    b = Watch(ledger, "main", "the main run")

    async def boom():
        raise RuntimeError("no")
    try:
        await a.around(str(site), "npm run build", boom)
    except RuntimeError:
        pass
    assert "shared_checkout" not in await _run(b, str(site), "npm test")


# ── the tools go through it ──────────────────────────────────────────────────────────────────

async def test_a_watched_shell_reports_what_its_command_changed(tmp_path):
    from glyph.tools.shell import ShellArgs, ShellTool
    site = _repo(tmp_path / "site.com")
    sh = ShellTool()
    sh.cwd = str(site)
    sh.watch = Watch(Ledger([str(site)]), "d1", "review site.com", report_only=True)
    await sh.watch.start()
    out = await sh.run(ShellArgs(command="echo x > notes.txt"))
    assert out["ok"] is True and "notes.txt" in out["changed_checkout"]


async def test_a_watched_python_reports_what_its_snippet_changed(tmp_path):
    from glyph.builtin.tools import PythonArgs, PythonTool
    site = _repo(tmp_path / "site.com")
    py = PythonTool()
    py.cwd = str(site)
    py.watch = Watch(Ledger([str(site)]), "d1", "review site.com", report_only=True)
    await py.watch.start()
    out = await py.run(PythonArgs(code="open('package.json', 'w').write('{}')"))
    assert out["ok"] is True and "package.json" in out["changed_checkout"]


async def test_an_unwatched_shell_is_as_it_was(tmp_path):
    from glyph.tools.shell import ShellArgs, ShellTool
    site = _repo(tmp_path / "site.com")
    sh = ShellTool()
    sh.cwd = str(site)
    assert sh.watch is None
    out = await sh.run(ShellArgs(command="echo x > notes.txt"))
    assert out["ok"] is True and "changed_checkout" not in out


def test_the_process_manager_says_whether_a_background_process_still_runs():
    from glyph.agent.processes import ProcessManager
    pm = ProcessManager(db=None, broadcast=lambda d: None)
    pm._procs["p1"] = {"proc": None, "pgid": 1}
    assert pm.running("p1") is True
    assert pm.running("p2") is False


def test_the_repositories_a_text_names_leave_out_where_it_runs(tmp_path):
    """A delegate's task says which repository it is about. Session 9d8674e1 started in
    acme-api, so every sub-agent "ran in" the api: only the paths its task names can tell
    a review of the site from a writer in the api."""
    site, api = _repo(tmp_path / "site.com"), _repo(tmp_path / "api")
    ledger = Ledger([str(site), str(api)])
    top = lambda p: os.path.realpath(str(p))                                # noqa: E731
    assert ledger.named(f"Review {site} (read only)", str(api)) == [top(site)]
    assert ledger.named("Review the code", str(api)) == []
    assert ledger.named("Review ../site.com and api", str(tmp_path)) == [top(api)]
    assert ledger.named(f"Compare {api}/routes with {site}", str(tmp_path)) == [top(site), top(api)]
