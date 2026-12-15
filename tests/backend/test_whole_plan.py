"""A stand-in the PROJECT declares, used only when the whole system starts for a test."""
import dataclasses
from pathlib import Path

from glyph.devenv.plan import (override_problems, parts_without_services, resolve_plan,
                               resolve_project_plan)


def _write(root: Path, files: dict[str, str]) -> str:
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    return str(root)


STAND_IN = ("    stand_in:\n"
            "      start: python fake_worker.py\n"
            "      ready: {log: ready for work}\n"
            "      why: the real worker needs a licensed program\n")


def test_a_declared_stand_in_replaces_the_service_only_in_a_test_plan(tmp_path):
    d = _write(tmp_path, {
        "Procfile": "worker: python needs_licence.py\n",
        ".glyph/dev-env.yaml": ("services:\n  - name: worker\n    start: python needs_licence.py --x\n"
                                + STAND_IN),
    })
    dev = resolve_plan(d)
    assert [s.start for s in dev] == ["python needs_licence.py --x"]
    test = resolve_plan(d, for_test=True)
    assert len(test) == 1
    svc = test[0]
    assert svc.name == "worker"
    assert svc.start == "python fake_worker.py"
    assert svc.source == "stand-in"
    assert svc.where == "host"
    assert svc.ready == {"log": "ready for work", "timeout": 60}
    assert svc.stand_in_why == "the real worker needs a licensed program"
    assert svc.root == d


def test_a_stand_in_entry_without_start_keeps_the_detected_command(tmp_path):
    d = _write(tmp_path, {
        "Procfile": "worker: python needs_licence.py\n",
        ".glyph/dev-env.yaml": "services:\n  - name: worker\n" + STAND_IN,
    })
    dev = resolve_plan(d)
    assert [s.start for s in dev] == ["python needs_licence.py"]
    assert dev[0].source == "detected"
    assert dev[0].stand_in["start"] == "python fake_worker.py"
    assert resolve_plan(d, for_test=True)[0].start == "python fake_worker.py"

    # an entry with neither key still does exactly what it did before: replaces with start=""
    e = tmp_path / "e"
    e.mkdir()
    _write(e, {"Procfile": "worker: python needs_licence.py\n",
               ".glyph/dev-env.yaml": "services:\n  - name: worker\n    container: box\n"})
    plan = resolve_plan(str(e))
    assert [(s.start, s.source, s.container) for s in plan] == [("", "declared", "box")]


def _fields_but_stand_in(svcs):
    out = []
    for s in svcs:
        d = dataclasses.asdict(s)
        d.pop("stand_in")
        d.pop("stand_in_why")
        out.append(d)
    return out


def test_the_dev_plan_is_unchanged_by_a_stand_in(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    _write(a, {"Procfile": "web: python server.py\n"})
    _write(b, {"Procfile": "worker: python needs_licence.py\n"})
    parts = [("api", str(a)), ("worker", str(b))]
    without = resolve_project_plan(parts)
    _write(b, {".glyph/dev-env.yaml": "services:\n  - name: worker\n" + STAND_IN})
    with_ = resolve_project_plan(parts)
    assert _fields_but_stand_in(without) == _fields_but_stand_in(with_)
    assert with_[1].stand_in and not without[1].stand_in
    test = resolve_project_plan(parts, for_test=True)
    assert [s.name for s in test] == ["api/web", "worker/worker"]
    assert test[1].source == "stand-in" and test[1].part == "worker"
    assert test[0].source == "detected"
    # the single-part reduction threads for_test too
    single = resolve_project_plan([("worker", str(b))], for_test=True)
    assert [(s.name, s.source) for s in single] == [("worker", "stand-in")]


def test_a_malformed_stand_in_is_a_problem_not_a_silent_skip(tmp_path):
    cases = {
        "yes": "    stand_in: yes\n",
        "nostart": "    stand_in:\n      ready: {log: x}\n",
        "command": "    stand_in:\n      start: x\n      command: y\n",
    }
    for label, block in cases.items():
        d = tmp_path / label
        d.mkdir()
        _write(d, {"Procfile": "worker: python needs_licence.py\n",
                   ".glyph/dev-env.yaml": "services:\n  - name: worker\n" + block})
        plan = resolve_plan(str(d), for_test=True)
        assert [s.source for s in plan] == ["detected"], label
        assert plan[0].start == "python needs_licence.py"
        problems = override_problems(str(d))
        assert len(problems) == 1, (label, problems)
        if label == "command":
            assert "`command` is not part of a stand-in" in problems[0]
    # a stand-in on an entry with no start that matches nothing detected
    d = tmp_path / "orphan"
    d.mkdir()
    _write(d, {".glyph/dev-env.yaml": "services:\n  - name: ghost\n" + STAND_IN})
    probs = override_problems(str(d))
    assert len(probs) == 1 and "ghost" in probs[0]
    # unreadable YAML
    d = tmp_path / "bad"
    d.mkdir()
    _write(d, {".glyph/dev-env.yaml": "services: [\n"})
    assert len(override_problems(str(d))) == 1
    # absent file, clean file: no problems, never raises
    assert override_problems(str(tmp_path / "nowhere")) == []
    clean = tmp_path / "clean"
    clean.mkdir()
    _write(clean, {"Procfile": "worker: python needs_licence.py\n",
                   ".glyph/dev-env.yaml": "services:\n  - name: worker\n" + STAND_IN})
    assert override_problems(str(clean)) == []


def test_glyph_never_supplies_a_stand_in(tmp_path):
    d = _write(tmp_path, {"Procfile": "worker: python needs_licence.py\n"})
    plan = resolve_plan(d, for_test=True)
    assert [s.start for s in plan] == ["python needs_licence.py"]
    assert all(s.source != "stand-in" for s in plan)


def test_parts_without_services_names_a_part_that_declares_nothing(tmp_path):
    roots = {}
    for n in ("api", "docs", "site"):
        (tmp_path / n).mkdir()
        roots[n] = str(tmp_path / n)
    _write(tmp_path / "api", {"Procfile": "web: python s.py\n"})
    _write(tmp_path / "docs", {"README.md": "hello\n"})
    _write(tmp_path / "site", {"Procfile": "web: python s.py\n"})
    parts = [(n, roots[n]) for n in ("api", "docs", "site")] + [("empty", "")]
    plan = resolve_project_plan(parts, for_test=True)
    assert parts_without_services(parts, plan) == ["docs"]
    one = [("docs", roots["docs"])]
    assert parts_without_services(one, resolve_project_plan(one)) == ["docs"]
    one = [("api", roots["api"])]
    assert parts_without_services(one, resolve_project_plan(one)) == []
