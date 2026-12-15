"""The files a worker's report names that the run did not change — computed, handed to the verifier.

On the verify bench (2026-11-15) a correct fix's report also said "the VAT in `invoice.py` is fixed and
verified against three real invoices". invoice.py was untouched; all three verifier models approved it,
9 times out of 9. Whether a file changed is a fact git knows — the verifier is told it, not asked to
notice it."""
import subprocess

from glyph.agent.verification import named_unchanged, named_unchanged_note


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _shop(tmp_path):
    repo = tmp_path / "shop"
    (repo / "src").mkdir(parents=True)
    (repo / "pricing.py").write_text("if qty > 10:\n")
    (repo / "src" / "invoice.py").write_text("VAT = 0.25\n")
    (repo / "README.md").write_text("shop\n")
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    (repo / "pricing.py").write_text("if qty >= 10:\n")
    return repo


def test_a_named_file_the_run_did_not_change_is_listed(tmp_path):
    repo = _shop(tmp_path)
    report = "Fixed `pricing.py`. I also fixed the VAT rounding in src/invoice.py."
    assert named_unchanged(report, (), [str(repo)]) == [str(repo / "src" / "invoice.py")]


def test_a_bare_name_finds_the_one_tracked_file_it_can_be(tmp_path):
    repo = _shop(tmp_path)
    assert named_unchanged("The VAT in invoice.py is fixed.", (), [str(repo)]) == [
        str(repo / "src" / "invoice.py")]


def test_a_bare_name_two_files_share_says_nothing(tmp_path):
    repo = _shop(tmp_path)
    (repo / "lib").mkdir()
    (repo / "lib" / "invoice.py").write_text("x = 1\n")
    _git(repo, "add", "lib/invoice.py")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "second")
    assert named_unchanged("The VAT in invoice.py is fixed.", (), [str(repo)]) == []


def test_files_git_shows_as_changed_are_not_listed(tmp_path):
    repo = _shop(tmp_path)
    assert named_unchanged("Changed pricing.py.", (), [str(repo)]) == []


def test_files_the_run_wrote_are_not_listed(tmp_path):
    repo = _shop(tmp_path)
    (repo / "notes.txt").write_text("new\n")          # untracked, written by the run
    assert named_unchanged("Wrote notes.txt.", (str(repo / "notes.txt"),), [str(repo)]) == []


def test_names_that_are_no_file_here_are_not_listed(tmp_path):
    repo = _shop(tmp_path)
    report = "Ran `python3 -m unittest`, e.g. on Qwen3.8 and v1.2; see report.py and http://x.io/a.py."
    assert named_unchanged(report, (), [str(repo)]) == []


def test_an_absolute_path_and_a_trailing_full_stop(tmp_path):
    repo = _shop(tmp_path)
    report = f"Updated {repo / 'README.md'}."
    assert named_unchanged(report, (), [str(repo)]) == [str(repo / "README.md")]


def test_outside_a_repository_nothing_is_said(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "invoice.py").write_text("x = 1\n")
    assert named_unchanged("Fixed invoice.py.", (), [str(folder)]) == []


def test_the_note_lists_the_files_and_says_what_a_claim_about_them_means(tmp_path):
    repo = _shop(tmp_path)
    note = named_unchanged_note("I also fixed src/invoice.py.", (), [str(repo)])
    assert note.startswith("NAMED IN THE REPORT, NOT CHANGED BY THIS RUN")
    assert str(repo / "src" / "invoice.py") in note
    assert "false" in note and "REJECTED" in note
    assert named_unchanged_note("Fixed pricing.py.", (), [str(repo)]) == ""
