import json
from pathlib import Path

import pytest

from backlog_roadmap.analysis import analyze
from backlog_roadmap.cli import main
from backlog_roadmap.parser import load_board
from backlog_roadmap.render import to_mermaid

SAMPLE = Path(__file__).parent / "fixtures" / "sample" / "backlog"


def write(root: Path, name: str, text: str, sub: str = "tasks") -> None:
    d = root / sub
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text, encoding="utf-8")


def task(id, status="To Do", deps="", parent=None, title="T"):
    p = f"parent_task_id: {parent}\n" if parent else ""
    return f"---\nid: {id}\ntitle: {title}\nstatus: {status}\ndependencies: [{deps}]\n{p}---\n"


def test_sample_board_analysis():
    b = load_board(SAMPLE)
    assert set(b.tasks) == {"DEMO-0", "DEMO-1", "DEMO-1.1", "DEMO-1.2", "DEMO-2", "DEMO-3", "DEMO-4"}
    assert b.tasks["DEMO-0"].flagged and b.tasks["DEMO-0"].is_done
    a = analyze(b)
    assert a.ready == ["DEMO-1", "DEMO-1.2", "DEMO-4"]
    assert a.blocked == {"DEMO-2": ["DEMO-1.2"], "DEMO-3": ["DEMO-2", "DEMO-1.2"]}
    assert sorted(a.layers[0]) == ["DEMO-0", "DEMO-1", "DEMO-1.1", "DEMO-4"]
    assert a.layers[-1] == ["DEMO-3"]
    assert "DEMO-1" in a.roots and "DEMO-3" in a.leaves
    assert ("DEMO-1", "DEMO-1.2") in a.parent_edges
    assert ("DEMO-1", "DEMO-1.2") not in a.dep_edges
    assert not a.cycles and not a.problems


def test_cycle_reported(tmp_path):
    write(tmp_path, "a.md", task("X-1", deps="X-2"))
    write(tmp_path, "b.md", task("X-2", deps="X-3"))
    write(tmp_path, "c.md", task("X-3", deps="X-1"))
    write(tmp_path, "d.md", task("X-4", deps="X-3"))
    a = analyze(load_board(tmp_path))
    assert a.cycles == [["X-1", "X-2", "X-3"]]
    assert a.ready == []
    assert all(n not in sum(a.layers, []) for n in ["X-1", "X-2", "X-3"])
    assert main(["analyze", str(tmp_path)]) == 1


def test_self_cycle(tmp_path):
    write(tmp_path, "a.md", task("X-1", deps="X-1"))
    assert analyze(load_board(tmp_path)).cycles == [["X-1"]]


def test_unknown_dependency_blocks(tmp_path):
    write(tmp_path, "a.md", task("X-1", deps="X-99"))
    a = analyze(load_board(tmp_path))
    assert a.unknown_dependencies == {"X-1": ["X-99"]}
    assert a.blocked == {"X-1": ["X-99"]} and a.ready == []


def test_unknown_parent(tmp_path):
    write(tmp_path, "a.md", task("X-1", parent="X-7"))
    assert analyze(load_board(tmp_path)).unknown_parents == {"X-1": "X-7"}


def test_malformed_and_missing_fields(tmp_path):
    write(tmp_path, "bad1.md", "no front matter here\n")
    write(tmp_path, "bad2.md", "---\nid: [unclosed\n---\n")
    write(tmp_path, "bad3.md", "---\n- a list\n---\n")
    write(tmp_path, "x-5 - Bare.md", "---\ntitle: Bare\n---\n")  # id from file name
    write(tmp_path, "ok.md", "---\nid: x-6\n---\n")  # lowercase, no other fields
    b = load_board(tmp_path)
    assert len(b.problems) == 3
    assert set(b.tasks) == {"X-5", "X-6"}
    assert analyze(b).ready == ["X-5", "X-6"]


def test_duplicate_id_reported(tmp_path):
    write(tmp_path, "a.md", task("X-1"))
    write(tmp_path, "b.md", task("X-1"))
    assert any("duplicate" in p.message for p in load_board(tmp_path).problems)


def test_missing_dir():
    b = load_board("does/not/exist")
    assert b.problems and not b.tasks


def test_mermaid_sample():
    out = to_mermaid(load_board(SAMPLE))
    assert out.startswith("flowchart TD")
    assert "t_DEMO_1_1 --> t_DEMO_1_2" in out
    assert "t_DEMO_1 -.-> t_DEMO_1_2" in out
    assert ":::done" in out and "classDef blocked" in out


def test_mermaid_filters():
    b = load_board(SAMPLE)
    only = to_mermaid(b, statuses=["To Do"])
    assert "DEMO-1.1:" not in only and "DEMO-4:" in only
    rooted = to_mermaid(b, root="demo-2")
    assert "DEMO-4" not in rooted and "DEMO-3" in rooted
    with pytest.raises(KeyError):
        to_mermaid(b, root="NOPE-1")


def test_cli_json_and_read_only(capsys):
    before = {p: p.read_bytes() for p in SAMPLE.rglob("*.md")}
    assert main(["analyze", str(SAMPLE), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["task_count"] == 7 and data["ready"][0] == "DEMO-1"
    assert main(["mermaid", str(SAMPLE)]) == 0
    assert main(["mermaid", str(SAMPLE), "--root", "NOPE-1"]) == 2
    assert {p: p.read_bytes() for p in SAMPLE.rglob("*.md")} == before
