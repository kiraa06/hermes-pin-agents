"""Pure-logic tests for pin-agents (no Hermes install needed)."""
import importlib.util
import sys
from pathlib import Path

_spec = importlib.util.spec_from_file_location("pin_agents_core", Path(__file__).parents[1] / "pin_agents_core.py")
core = importlib.util.module_from_spec(_spec)
sys.modules["pin_agents_core"] = core
_spec.loader.exec_module(core)


def test_slugify_basic():
    assert core.slugify("MIS Verse") == "mis-verse"
    assert core.slugify("Devops Help Agent") == "devops-help-agent"
    assert core.slugify("  ") == "pin-agent"
    assert core.slugify("Ünïcode / stuff!!") == "unicode-stuff"


def test_slugify_reserved():
    assert core.slugify("default") == "default-agent"
    assert core.slugify("Hermes") == "hermes-agent"


def test_plan_create_and_retire():
    reg = {"agents": {
        "a": {"session_id": "a", "profile": "alpha", "title": "Alpha", "status": "ready"},
        "r": {"session_id": "r", "profile": "old", "title": "Old", "status": "retired"},
    }}
    pinned = [{"id": "b", "title": "Beta"}, {"id": "r", "title": "Old"}]
    create, retire = core.plan(reg, pinned)
    assert {s["id"] for s in create} == {"b", "r"}  # retired chat pinned again gets a new agent
    assert [e["profile"] for e in retire] == ["alpha"]


def test_plan_noop():
    reg = {"agents": {"a": {"session_id": "a", "profile": "alpha", "title": "Alpha", "status": "ready"}}}
    assert core.plan(reg, [{"id": "a", "title": "Alpha"}]) == ([], [])


def test_soul_block_replaces_itself(tmp_path, monkeypatch):
    monkeypatch.setattr(core, "profile_dir", lambda name: tmp_path)
    (tmp_path / "SOUL.md").write_text("base persona\n")
    core.write_soul_block("x", core.soul_block("One", "sid1", tmp_path / "pin-agent"))
    core.write_soul_block("x", core.soul_block("Two", "sid2", tmp_path / "pin-agent"))
    text = (tmp_path / "SOUL.md").read_text()
    assert text.count(core.SOUL_MARK_BEGIN) == 1
    assert '"Two"' in text and '"One"' not in text
    assert text.startswith("base persona")
