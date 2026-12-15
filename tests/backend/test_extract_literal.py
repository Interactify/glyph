import json
from glyph.improve.extract_literal import extract_all
from tests.backend.multirepo_fixture import build_multirepo


def test_a_literal_shared_by_exactly_two_parts_is_evidence(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract_all(parts)
    shared = {s.canonical for s in sites}
    assert "render_complete" in shared
    for s in sites:
        assert s.kind == "literal" and s.parsed is False and s.line > 0
    # Verify role distribution: each literal must have exactly one produces and one consumes.
    by_literal = {}
    for s in sites:
        by_literal.setdefault(s.canonical, []).append(s.role)
    for literal, roles in by_literal.items():
        assert sorted(roles) == ["consumes", "produces"], f"literal {literal} has roles {roles}"


def test_a_literal_in_one_part_only_is_not_evidence(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "x.py").write_text("LOCAL = 'only_here_and_long_enough'\n", encoding="utf-8")
    (b / "y.py").write_text("OTHER = 'something_else_entirely'\n", encoding="utf-8")
    assert extract_all({"a": a, "b": b}) == []


def test_a_literal_in_three_parts_is_too_common_to_mean_anything(tmp_path):
    roots = {}
    for name in ("a", "b", "c"):
        d = tmp_path / name
        d.mkdir()
        (d / "x.py").write_text("S = 'widely_shared_token'\n", encoding="utf-8")
        roots[name] = d
    assert extract_all(roots) == []


def test_denylisted_literals_are_filtered_even_if_shared_by_exactly_two_parts(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "x.py").write_text("H = 'content-type'\n", encoding="utf-8")
    (b / "y.py").write_text("H = 'content-type'\n", encoding="utf-8")
    assert extract_all({"a": a, "b": b}) == []


def test_denylisted_literals_are_filtered_case_insensitively(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    # NODE_ENV in mixed case should still be filtered
    (a / "x.py").write_text("E = 'NODE_ENV'\n", encoding="utf-8")
    (b / "y.py").write_text("E = 'NODE_ENV'\n", encoding="utf-8")
    assert extract_all({"a": a, "b": b}) == []

    # Apache-2.0 in mixed case should still be filtered
    (a / "x.py").write_text("L = 'Apache-2.0'\n", encoding="utf-8")
    (b / "y.py").write_text("L = 'Apache-2.0'\n", encoding="utf-8")
    assert extract_all({"a": a, "b": b}) == []


def test_render_complete_still_passes_through_denylist(tmp_path):
    parts = build_multirepo(tmp_path)
    sites = extract_all(parts)
    render_complete_sites = [s for s in sites if s.canonical == "render_complete"]
    assert len(render_complete_sites) == 2
    assert {s.role for s in render_complete_sites} == {"produces", "consumes"}


def test_alphabetical_role_assignment_is_deterministic_regardless_of_insertion_order(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "x.py").write_text("T = 'shared_agreement_token'\n", encoding="utf-8")
    (b / "y.py").write_text("T = 'shared_agreement_token'\n", encoding="utf-8")

    # First insertion order: a, b
    sites_ab = extract_all({"a": a, "b": b})
    # Second insertion order: b, a (reversed)
    sites_ba = extract_all({"b": b, "a": a})

    # Should be identical despite different insertion order
    assert len(sites_ab) == len(sites_ba)
    assert [(s.part, s.role) for s in sorted(sites_ab, key=lambda s: s.part)] == \
           [(s.part, s.role) for s in sorted(sites_ba, key=lambda s: s.part)]
    # Verify alphabetical assignment: "a" produces, "b" consumes
    a_site = [s for s in sites_ab if s.part == "a"][0]
    b_site = [s for s in sites_ab if s.part == "b"][0]
    assert a_site.role == "produces"
    assert b_site.role == "consumes"


def test_a_declared_dependency_name_is_not_a_seam(tmp_path):
    """`framer-motion` and `socket.io-client` matched as cross-repo seams on a real solution — two
    repos both depend on the same package, so the name appears in both, and the only filter this
    backstop had was a length floor of 8 characters.

    The fix reads the answer out of the repositories instead of guessing it: a name each part
    DECLARES as a dependency is a package, not a channel. That is evidence, not a stoplist someone
    has to keep up to date.

    A deliberately narrow rule. `renderQueueChannel` is not in anyone's package.json and survives;
    so does a literal that merely resembles a package name. Only a declared name is excluded."""
    from glyph.improve.extract_literal import extract_all

    for name in ("alpha", "beta"):
        d = tmp_path / name
        (d / "src").mkdir(parents=True)
        (d / "package.json").write_text(json.dumps({
            "dependencies": {"framer-motion": "^11.0.0"},
            "devDependencies": {"socket.io-client": "^4.7.0"}}))
        (d / "src" / "app.js").write_text(
            "import 'framer-motion'\n"
            "import 'socket.io-client'\n"
            "const ch = 'renderQueueChannel'\n")

    found = {s.canonical for s in extract_all({"alpha": tmp_path / "alpha", "beta": tmp_path / "beta"})}
    assert "renderQueueChannel" in found
    assert "framer-motion" not in found
    assert "socket.io-client" not in found
