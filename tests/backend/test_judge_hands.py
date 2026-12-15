"""A verifier's hands: what it changed in the work it judged, read from the work's content.

The verify bench (2026-11-15) watched Qwen3.8-Flash-Next fix two wrong deliveries itself and approve its
own fix. Its playbook stashes and pops the work, and runs tests that leave caches behind — so the
picture compares bytes, not timestamps, and ignores files that are new and untracked."""
import subprocess

from glyph.agent import judge_hands


def _git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


def _repo(tmp_path):
    repo = tmp_path / "shop"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "pricing.py").write_text("if qty > 10:\n")
    (repo / "invoice.py").write_text("VAT = 0.25\n")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "base")
    (repo / "pricing.py").write_text("if qty >= 10:\n")          # the worker's change
    return repo


def _moved(repo, act, written=()):
    before = judge_hands.picture([str(repo)], written)
    act()
    return judge_hands.since(before, [str(repo)], written)


def test_nothing_done_is_nothing_moved(tmp_path):
    repo = _repo(tmp_path)
    assert _moved(repo, lambda: None) == []


def test_a_stash_push_and_pop_is_not_a_change(tmp_path):
    # The playbook's own baseline step: the bytes come back, the timestamps do not.
    repo = _repo(tmp_path)

    def stash_round_trip():
        _git(repo, "stash", "push", "-u", "-m", "glyph-verify-before")
        _git(repo, "stash", "pop")
    assert _moved(repo, stash_round_trip) == []


def test_editing_the_workers_change_is_named(tmp_path):
    repo = _repo(tmp_path)
    assert _moved(repo, lambda: (repo / "pricing.py").write_text("if qty >= 9:\n")) == [
        "shop/pricing.py"]


def test_editing_a_file_the_worker_never_touched_is_named(tmp_path):
    repo = _repo(tmp_path)
    assert _moved(repo, lambda: (repo / "invoice.py").write_text("VAT = 0.2\n")) == [
        "shop/invoice.py"]


def test_putting_the_workers_change_back_is_named(tmp_path):
    repo = _repo(tmp_path)
    assert _moved(repo, lambda: _git(repo, "checkout", "--", "pricing.py")) == ["shop/pricing.py"]


def test_new_untracked_files_from_running_tests_are_not_a_change(tmp_path):
    repo = _repo(tmp_path)

    def run_tests():
        (repo / "__pycache__").mkdir()
        (repo / "__pycache__" / "pricing.cpython-313.pyc").write_bytes(b"\x00compiled")
    assert _moved(repo, run_tests) == []


def test_an_untracked_file_the_run_wrote_is_watched(tmp_path):
    repo = _repo(tmp_path)
    new = repo / "test_pricing.py"
    new.write_text("assert True\n")
    assert _moved(repo, lambda: new.write_text("assert False\n"), written=[str(new)]) == [
        "shop/test_pricing.py"]


def test_a_commit_is_named(tmp_path):
    repo = _repo(tmp_path)

    def commit():
        _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qam", "fixed it")
    assert _moved(repo, commit) == ["shop: a new commit (HEAD moved)"]


def test_outside_a_repository_nothing_is_known(tmp_path):
    folder = tmp_path / "plain"
    folder.mkdir()
    (folder / "a.py").write_text("x = 1\n")
    assert judge_hands.picture([str(folder)]) == {}
    assert _moved(folder, lambda: (folder / "a.py").write_text("x = 2\n")) == []
