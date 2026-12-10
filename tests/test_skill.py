import re
from pathlib import Path

import yaml

from backlog_roadmap.cli import _build

SKILL_DIR = Path(__file__).parent.parent / "skills" / "roadmap-planning"
MAX_DESCRIPTION = 1024  # Agent Skills limit
MAX_NAME = 64


def _load() -> tuple[dict, str]:
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"---\n(.*?)\n---\n(.*)", text, re.DOTALL)
    assert m, "SKILL.md must start with YAML front matter"
    return yaml.safe_load(m.group(1)), m.group(2)


def test_front_matter_fields():
    meta, body = _load()
    assert set(meta) >= {"name", "description"}
    assert body.strip()


def test_name_matches_folder():
    meta, _ = _load()
    assert meta["name"] == SKILL_DIR.name
    assert len(meta["name"]) <= MAX_NAME
    assert re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", meta["name"])


def test_description_length():
    meta, _ = _load()
    assert 0 < len(meta["description"]) <= MAX_DESCRIPTION


def test_mentioned_commands_exist():
    _, body = _load()
    parser = _build()
    sub = next(a for a in parser._actions if a.dest == "cmd")
    commands = set(sub.choices)
    mentioned = set(re.findall(r"backlog-roadmap (\w[\w-]*)", body))
    mentioned.discard("on")  # prose such as "backlog-roadmap on PATH"
    assert mentioned, "skill should mention CLI commands"
    assert mentioned <= commands, mentioned - commands


def test_mentioned_flags_exist():
    _, body = _load()
    parser = _build()
    sub = next(a for a in parser._actions if a.dest == "cmd")
    known = {o for p in sub.choices.values() for a in p._actions for o in a.option_strings}
    flags = set(re.findall(r"`(?:backlog-roadmap [^`]*?)?(--[a-z-]+)", body))
    flags |= set(re.findall(r"(?<=\s)(--[a-z][a-z-]+)", body))
    assert flags <= known, flags - known
