"""What Glyph writes where everyone reads it — GitHub and git history — is English, checked in code.

No test here runs `gh`, and no test runs a real `git commit`: `gh` and `git` are shadowed on PATH by
stubs that refuse (memory red-first-guard-tests-run-the-attack) and the shell tests assert the
refusal, which comes before anything runs.
"""
from __future__ import annotations

import os

import pytest

from glyph.tools.english_check import (ENGLISH_REFUSAL, commit_messages, english_refusal,
                                       english_subject)


@pytest.fixture(scope="module")
def _net_shims(tmp_path_factory):
    shims = tmp_path_factory.mktemp("english-shims")
    for name in ("gh", "git"):
        stub = shims / name
        stub.write_text(f"#!/bin/sh\necho 'test net: {name} is blocked here' >&2\nexit 97\n")
        stub.chmod(0o755)
    return str(shims)


@pytest.fixture(autouse=True)
def _never_real_git(monkeypatch, _net_shims):
    monkeypatch.setenv("PATH", f"{_net_shims}{os.pathsep}{os.environ.get('PATH', '')}")


ENGLISH = [
    "The login form crashes when the password field is empty. Steps: open `/login`, leave the "
    "password blank, press Submit. Expected an inline error; got a 500 from `auth.py:42`.",
    "Working on this now. The root cause is that `parse_date()` assumes UTC, so dates near "
    "midnight shift a day in CET — see https://example.com/tz and src/dates/parse.ts.",
    "Add retry logic to fetch client, handle 429 responses, log backoff durations and update the docs",
    "Implement pagination for issues endpoint, cap page size at 100, return next cursor header, "
    "cover edge cases",
    "Bump dependencies, regenerate lockfile, remove deprecated config keys, tidy imports across "
    "backend modules",
    "```python\ndef hent_brugere(forbindelse):\n    return forbindelse.hent('brugere')\n```\n"
    "This function fails when the connection is closed before the query runs.",
    "The reporter wrote:\n> Siden crasher hver gang jeg trykker på knappen og jeg kan ikke logge ind\n"
    "This reproduces on beta with an empty session cookie.",
    "Fix null check in parser when input is empty; add regression test.\n\n"
    "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>",
]

FOREIGN = [
    # Danish
    "Login-formularen crasher når adgangskodefeltet er tomt. Trin: åbn siden, lad feltet være tomt "
    "og tryk på knappen. Forventet en fejlbesked, men fik en 500.",
    "Lukket — rettet i PR #147. Fejlen skyldtes at datoen blev tolket som UTC, så datoer nær midnat "
    "blev forskudt en dag.",
    "Rettet fejlen i parseren så tomme input ikke længere giver en undtagelse og tilføjet en test for det",
    # German
    "Das Anmeldeformular stürzt ab, wenn das Passwortfeld leer ist. Schritte: Seite öffnen, Feld "
    "leer lassen und absenden. Erwartet wurde eine Fehlermeldung.",
    "Retry-Logik zum Fetch-Client hinzufügen, 429-Antworten behandeln, Backoff-Dauer protokollieren "
    "und Doku aktualisieren",
    # Spanish
    "El formulario de inicio de sesión falla cuando el campo de contraseña está vacío. Pasos: abrir "
    "la página, dejar el campo vacío y enviar.",
    # Swedish
    "Inloggningsformuläret kraschar när lösenordsfältet är tomt. Steg: öppna sidan, lämna fältet "
    "tomt och tryck på knappen.",
    # Dutch, with code that must not rescue it
    "Het inlogformulier crasht als het wachtwoordveld leeg is, zie `auth.py` en "
    "https://example.com. Stappen: open de pagina, laat het veld leeg en druk op verzenden.",
]

SHORT = ["Rettet i beta.", "Tak, jeg kigger på det i morgen.", "Fertig, danke!",
         "Arreglado en la rama beta.", "LGTM", "", "Lukket — rettet i PR #147"]


@pytest.mark.parametrize("text", ENGLISH)
def test_english_passes(text):
    assert english_refusal(text) is None


@pytest.mark.parametrize("text", FOREIGN)
def test_other_languages_are_refused(text):
    said = english_refusal(text)
    assert said is not None and said.startswith(ENGLISH_REFUSAL)


@pytest.mark.parametrize("text", SHORT)
def test_short_text_passes(text):
    assert english_refusal(text) is None


def test_the_refusal_is_the_sentence_the_person_asked_for():
    assert ENGLISH_REFUSAL == "Write this in English — GitHub is read by everyone."


# --- engine-made subjects: English by construction -------------------------------------------

@pytest.mark.parametrize("text,english", [
    ("Add login page with form validation", True),
    ("Fix the date parser", True),
    ("T3 Build API", True),                              # too short to judge: kept
    # English noun-phrase titles carry no function word; they must not lose their subject
    ("Unbounded query in orders controller", True),
    ("Create database schema migrations", True),
    ("Style landing page hero section", True),
    ("Tilføj login-side med formular og validering", False),
    ("Anmeldeseite mit Formular und Prüfung hinzufügen", False),
])
def test_engine_subjects_fall_back_to_english(text, english):
    got = english_subject(text, "Sub-agent work")
    assert (got == text) is english and (english or got == "Sub-agent work")


# --- commit messages in a shell command ------------------------------------------------------

DANISH_MSG = ("Rettet fejlen i parseren så tomme input ikke længere giver en undtagelse og "
              "tilføjet en test for det")


@pytest.mark.parametrize("command,expected", [
    ('git commit -m "Fix parser"', ["Fix parser"]),
    ('git commit -m "Subject" -m "Body para"', ["Subject\n\nBody para"]),
    ("git commit -am 'Fix parser'", ["Fix parser"]),
    ('git commit --message="Fix parser"', ["Fix parser"]),
    ('git commit -mFix', ["Fix"]),
    ('cd app && git add -A && git commit -m "Fix parser"', ["Fix parser"]),
    ("git -C sub commit -m 'Fix parser'", ["Fix parser"]),
    ("sh -c 'git commit -m \"Fix parser\"'", ["Fix parser"]),
    ("env GIT_AUTHOR_NAME=x git commit -m 'Fix parser'", ["Fix parser"]),
    ("git commit -F - <<'EOF'\nFix parser\n\nLonger body.\nEOF", ["Fix parser\n\nLonger body."]),
    ('git commit -m "$(cat <<\'EOF\'\nFix parser\n\nBody.\nEOF\n)"', ["Fix parser\n\nBody."]),
    ("cat > msg.txt <<'EOF'\nFix parser from heredoc\nEOF\ngit commit -F msg.txt",
     ["Fix parser from heredoc"]),
    ('echo "git commit -m nope"', []),
    ("git log --oneline -3", []),
    ("git commit --amend --no-edit", []),
    ('grep -r "commit -m" .', []),
])
def test_commit_messages_are_found_where_git_reads_them(command, expected, tmp_path):
    assert commit_messages(command, str(tmp_path)) == expected


def test_commit_message_from_a_file(tmp_path):
    (tmp_path / "MSG").write_text(DANISH_MSG)
    assert commit_messages("git commit -F MSG", str(tmp_path)) == [DANISH_MSG]
    assert commit_messages("git commit --file=MSG", str(tmp_path)) == [DANISH_MSG]
    # an unreadable file is never passed unread (controller ruling): it comes back marked
    from glyph.tools.english_check import is_unreadable
    [got] = commit_messages("git commit -F missing.txt", str(tmp_path))
    assert is_unreadable(got)


async def _shell_run(command, cwd):
    from glyph.tools.shell import ShellArgs, ShellTool
    sh = ShellTool()
    sh.cwd = str(cwd)
    return await sh.run(ShellArgs(command=command))


@pytest.mark.parametrize("command", [
    f'git commit -m "{DANISH_MSG}"',
    f'git commit -m "Rettet parser" -m "{DANISH_MSG}"',
    "git commit -F MSG",
    f"git commit -F - <<'EOF'\n{DANISH_MSG}\nEOF",
])
async def test_the_shell_refuses_a_commit_message_not_in_english(command, tmp_path):
    (tmp_path / "MSG").write_text(DANISH_MSG)
    res = await _shell_run(command, tmp_path)
    assert res["ok"] is False and res.get("denied") is True
    assert ENGLISH_REFUSAL in res["stderr"]


async def test_the_shell_lets_an_english_commit_through(tmp_path):
    res = await _shell_run('git commit -m "Fix the parser so empty input no longer raises, and '
                           'add a regression test for it"', tmp_path)
    assert ENGLISH_REFUSAL not in (res.get("stderr") or "")
    assert not res.get("denied")


# --- everything the github tool writes -------------------------------------------------------

class _RecordingManager:
    """Answers every write as done and records it — a fake GitHub; nothing is sent anywhere."""

    def __init__(self):
        self.writes = []

    def __getattr__(self, name):
        async def call(*a, **k):
            self.writes.append(name)
            if name in ("issue_state",):
                return {"ok": True, "state": "CLOSED" if "close" in " ".join(self.writes) else "OPEN"}
            if name == "pr_merged_around":
                return None
            return {"ok": True}
        return call


async def _approve(*_a):
    return True


LONG_DANISH = ("Jeg har kigget på fejlen, og den skyldes at datoen tolkes som UTC, så datoer nær "
               "midnat bliver forskudt en dag. Jeg retter det i parseren.")
LONG_ENGLISH = ("I looked into this: the date is parsed as UTC, so dates near midnight shift by a "
                "day. I will fix it in the parser and add a regression test.")


@pytest.mark.parametrize("action,fields", [
    ("comment_issue", {"number": 3, "body": "{text}"}),
    ("comment_pr", {"number": 3, "body": "{text}"}),
    ("create_issue", {"title": "Dates shift", "body": "{text}"}),
    ("open_pr", {"title": "Fix dates", "body": "{text}"}),
    ("review_pr", {"number": 3, "event": "comment", "body": "{text}"}),
    ("close_issue", {"number": 3, "comment": "{text}"}),
    ("reopen_issue", {"number": 3, "comment": "{text}"}),
])
async def test_every_github_write_is_english(action, fields):
    from glyph.tools.github import GithubArgs, GithubTool
    for text, ok in ((LONG_DANISH, False), (LONG_ENGLISH, True)):
        t = GithubTool()
        t.manager = _RecordingManager()
        t.approver = _approve
        args = {k: (v.format(text=text) if isinstance(v, str) else v) for k, v in fields.items()}
        res = await t.run(GithubArgs(action=action, slug="o__r", **args))
        wrote = [w for w in t.manager.writes if w not in ("issue_state", "pr_state",
                                                          "pr_merged_around")]
        if ok:
            assert res.get("ok") is True, (action, res)
            assert wrote, action
        else:
            assert res["ok"] is False and res["error"].startswith(ENGLISH_REFUSAL), (action, res)
            assert wrote == [], (action, wrote)


def test_the_github_tool_description_says_english():
    from glyph.tools.github import GithubTool
    assert "English" in GithubTool().description


# --- Glyph's own commits ----------------------------------------------------------------------

DANISH_TITLE = "Tilføj login-side med formular og validering"


async def test_a_task_commit_is_english_whatever_the_task_title():
    from glyph.agent.dev_env import commit_task
    ran = []

    async def run(cmd):
        ran.append(cmd)
        return 0, ""
    await commit_task("/tmp/nowhere", "T3", DANISH_TITLE, run_command=run)
    await commit_task("/tmp/nowhere", "T4", "Add the login page with validation", run_command=run)
    commits = [c for c in ran if " commit " in c]
    assert DANISH_TITLE not in commits[0] and '-m "T3 ' in commits[0]
    assert english_refusal(commits[0]) is None and "login-side" not in commits[0]
    assert '-m "T4 Add the login page with validation"' in commits[1]


async def test_a_sub_agents_leftover_commit_is_english(monkeypatch, tmp_path):
    from glyph.agent import worktrees
    seen = []

    async def fake_git(*args, cwd, stdin=None, detach=False):
        if "status" in args:
            return 0, " M a.txt\n", ""
        if args[:2] == ("diff", "--cached"):
            return 1, "", ""                       # something is staged
        if args[:2] == ("config", "user.email"):
            return 0, "me@example.com\n", ""
        if "commit" in args:
            seen.append(args[args.index("-m") + 1])
        return 0, "", ""
    monkeypatch.setattr(worktrees, "_git", fake_git)
    assert await worktrees._commit_leftovers(str(tmp_path), DANISH_TITLE, "Glyph-Subagent: x")
    assert await worktrees._commit_leftovers(str(tmp_path), "Add the login form", "Glyph-Subagent: y")
    assert seen[0].startswith("Sub-agent work") and DANISH_TITLE not in seen[0]
    assert seen[1].startswith("Add the login form")


def test_the_autopilot_merge_subject_is_english():
    from glyph.improve.merge import autopilot_merge_subject
    assert autopilot_merge_subject({"title": DANISH_TITLE}, "improve/fix-1") == \
        "Autopilot: fix (improve/fix-1)"
    assert autopilot_merge_subject({"title": "Guard the empty cart"}, "improve/fix-2") == \
        "Autopilot: Guard the empty cart (improve/fix-2)"
