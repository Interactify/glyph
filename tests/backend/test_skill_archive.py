from datetime import datetime, timezone

from glyph.knowledge.models import Skill
from glyph.knowledge.store import KnowledgeStore


def _store(tmp_path):
    return KnowledgeStore(str(tmp_path / "g"), str(tmp_path / "p"))


def test_save_skill_writes_origin_created_last_used(tmp_path):
    s = _store(tmp_path)
    s.save_skill(Skill(name="Brew", description="d", body="b", tier="project", origin="agent"),
                 now="2026-06-01T10:00:00Z")
    got = next(x for x in s.list_skills() if x.name == "Brew")
    assert got.origin == "agent"
    assert got.created == "2026-06-01T10:00:00Z"
    assert got.last_used == "2026-06-01T10:00:00Z"


def test_resave_preserves_created_but_bumps_last_used(tmp_path):
    s = _store(tmp_path)
    s.save_skill(Skill(name="Brew", description="d", body="b", tier="project", origin="agent"),
                 now="2026-06-01T10:00:00Z")
    s.save_skill(Skill(name="Brew", description="d2", body="b2", tier="project", origin="agent"),
                 now="2026-06-09T10:00:00Z")
    got = next(x for x in s.list_skills() if x.name == "Brew")
    assert got.created == "2026-06-01T10:00:00Z"
    assert got.last_used == "2026-06-09T10:00:00Z"


def test_skill_without_origin_reads_as_user(tmp_path):
    d = tmp_path / "p" / "skills" / "manual"
    d.mkdir(parents=True)
    (d / "SKILL.md").write_text("---\nname: Manual\ndescription: x\n---\n\nbody\n", encoding="utf-8")
    s = _store(tmp_path)
    got = next(x for x in s.list_skills() if x.name == "Manual")
    assert got.origin == "user"


def test_builtin_skills_have_builtin_origin():
    from glyph.builtin import builtin_skills
    assert builtin_skills() and all(s.origin == "builtin" for s in builtin_skills())


def _agent_skill(s, name, tier="project", now="2026-06-01T10:00:00Z"):
    s.save_skill(Skill(name=name, description="d", body="b", tier=tier, origin="agent"), now=now)


def test_touch_skill_bumps_last_used_only(tmp_path):
    s = _store(tmp_path)
    _agent_skill(s, "Brew", now="2026-06-01T10:00:00Z")
    assert s.touch_skill("Brew", "project", now="2026-06-10T10:00:00Z") is True
    got = next(x for x in s.list_skills() if x.name == "Brew")
    assert got.last_used == "2026-06-10T10:00:00Z"
    assert got.created == "2026-06-01T10:00:00Z"
    assert got.body == "b"
    assert s.touch_skill("Nope", "project") is False


def test_archive_and_restore_move_the_skill(tmp_path):
    s = _store(tmp_path)
    _agent_skill(s, "Brew")
    assert s.archive_skill("Brew", "project") is True
    assert all(x.name != "Brew" for x in s.list_skills())
    assert any(x.name == "Brew" for x in s.list_archived_skills())
    assert s.restore_skill("Brew", "project", now="2026-06-20T10:00:00Z") is True
    active = next(x for x in s.list_skills() if x.name == "Brew")
    assert active.last_used == "2026-06-20T10:00:00Z"
    assert all(x.name != "Brew" for x in s.list_archived_skills())


def test_archive_skill_is_noop_for_builtin(tmp_path):
    s = _store(tmp_path)
    assert s.archive_skill("Software development", "builtin") is False


def test_archive_stale_only_archives_old_agent_skills(tmp_path):
    s = _store(tmp_path)
    _agent_skill(s, "Old", now="2026-06-01T00:00:00Z")
    _agent_skill(s, "Fresh", now="2026-06-13T00:00:00Z")
    s.save_skill(Skill(name="Mine", description="d", body="b", tier="project", origin="user"),
                 now="2026-06-01T00:00:00Z")
    now = datetime(2026, 6, 14, tzinfo=timezone.utc)
    archived = s.archive_stale(7, now=now)
    assert archived == ["Old"]
    names = {x.name for x in s.list_skills()}
    assert "Fresh" in names and "Mine" in names and "Old" not in names


