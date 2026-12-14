import json
import subprocess
import sys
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


def test_task_body_preserves_markdown(tmp_path):
    body = "    indented code\n\n- first\n  - nested\n\n---\n\nHard break  "
    text = task("X-1") + "\n \t\n" + body + "\n\n \t\n"
    write(tmp_path, "body.md", text)
    write(tmp_path, "blank.md", task("X-2") + "\n \t\n")
    board = load_board(tmp_path)
    assert board.tasks["X-1"].body == body
    assert board.tasks["X-2"].body == ""


@pytest.mark.parametrize(
    ("fields", "releases", "labels"),
    [
        (
            'release: " Spring "\nmilestone: [spring, " Fall ", "", null]\n'
            'labels: ["RELEASE: fall", " release: Winter ", "release: ", "feature"]\n',
            ["Spring", "Fall", "Winter"],
            ["RELEASE: fall", " release: Winter ", "release: ", "feature"],
        ),
        (
            'release: [" Q1 ", q1, [nested], {name: ignored}, null]\n'
            'milestone: " Q2 "\nlabels: "Release: Q3"\n',
            ["Q1", "Q2", "Q3"],
            ["Release: Q3"],
        ),
        (
            'release: {name: ignored}\nmilestone: null\nlabels: [{release: invalid}]\n',
            [],
            ["{'release': 'invalid'}"],
        ),
        ("", [], []),
    ],
)
def test_task_releases(tmp_path, fields, releases, labels):
    write(tmp_path, "task.md", "---\nid: X-1\n" + fields + "---\n")
    board = load_board(tmp_path)
    assert not board.problems
    assert board.tasks["X-1"].releases == releases
    assert board.tasks["X-1"].labels == labels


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
    assert "DEMO-1.2: Build core" in out and " --> " in out and " -.-> " in out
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


def test_cli_non_ascii_piped(tmp_path):
    write(tmp_path, "a.md", task("X-1", title="Caf\u00e9 \u2192 na\u00efve \u65e5\u672c"))
    for cmd in ("analyze", "mermaid"):
        r = subprocess.run(
            [sys.executable, "-m", "backlog_roadmap.cli", cmd, str(tmp_path)],
            capture_output=True,
        )
        assert r.returncode == 0, r.stderr
    assert "Caf\u00e9".encode() in r.stdout


def test_mermaid_ids_injective(tmp_path):
    write(tmp_path, "a.md", task("A-1.2"))
    write(tmp_path, "b.md", task("A_1_2", deps="A-1.2"))
    out = to_mermaid(load_board(tmp_path))
    ids = [l.split("[")[0].strip() for l in out.splitlines() if '["' in l]
    assert len(ids) == 2 and len(set(ids)) == 2
    assert f"{ids[0]} --> {ids[1]}" in out


def test_mermaid_label_escaping(tmp_path):
    text = "---\nid: X-1\ntitle: 'say \"hi\" <b>&amp; #1</b>'\n---\n"
    write(tmp_path, "a.md", text)
    out = to_mermaid(load_board(tmp_path))
    line = next(l for l in out.splitlines() if '["' in l)
    assert "#quot;hi#quot; #lt;b#gt;#amp;amp; #35;1#lt;/b#gt;" in line
    body = line.split('["', 1)[1].rsplit('"]', 1)[0]
    assert '"' not in body and "<b>" not in body


def test_wrong_board_dir(tmp_path, capsys):
    (tmp_path / "empty").mkdir()
    assert main(["analyze", str(tmp_path / "empty")]) == 2
    assert "not a Backlog.md board" in capsys.readouterr().err


def test_project_root_autodetects_backlog_dir():
    b = load_board(SAMPLE.parent)
    assert len(b.tasks) == 7 and not b.problems


def test_downstream_of_cycle_not_in_layers(tmp_path):
    write(tmp_path, "a.md", task("X-1", deps="X-2"))
    write(tmp_path, "b.md", task("X-2", deps="X-1"))
    write(tmp_path, "c.md", task("X-3", deps="X-2"))
    write(tmp_path, "d.md", task("X-4", deps="X-3"))
    write(tmp_path, "e.md", task("X-5"))
    a = analyze(load_board(tmp_path))
    assert a.downstream_of_cycle == ["X-3", "X-4"]
    assert a.layers == [["X-5"]]
    assert set(a.blocked) == {"X-1", "X-2", "X-3", "X-4"}


def test_analyze_exit_2_on_problems(tmp_path):
    write(tmp_path, "a.md", task("X-1"))
    write(tmp_path, "bad.md", "nope")
    assert main(["analyze", str(tmp_path)]) == 2


def test_scalar_comma_dependencies(tmp_path):
    write(tmp_path, "a.md", "---\nid: X-1\ndependencies: X-2, X-3\n---\n")
    assert load_board(tmp_path).tasks["X-1"].dependencies == ["X-2", "X-3"]


def test_bom_and_crlf_front_matter(tmp_path):
    d = tmp_path / "tasks"
    d.mkdir()
    (d / "a.md").write_bytes(b"\xef\xbb\xbf---\r\nid: X-1\r\ntitle: Hi\r\nstatus: Done\r\n---\r\nbody\r\n")
    t = load_board(tmp_path).tasks["X-1"]
    assert t.title == "Hi" and t.is_done


# --- html card graph ---

def _payload(html: str) -> dict:
    marker = '<script id="roadmap-data" type="application/json">'
    start = html.index(marker) + len(marker)
    return json.loads(html[start : html.index("</script>", start)])


def _html_cli(board: Path, capsys, *extra: str) -> str:
    assert main(["html", str(board), *extra]) == 0
    return capsys.readouterr().out


def test_html_is_self_contained_and_round_trips(capsys):
    html = _html_cli(SAMPLE, capsys)
    assert html.startswith("<!doctype html>")
    assert "http://" not in html.replace("http://www.w3.org/2000/svg", "")
    assert "https://" not in html and "<script src" not in html
    assert "innerHTML" not in html and "eval(" not in html
    data = _payload(html)
    assert {t["id"] for t in data["tasks"]} == set(load_board(SAMPLE).tasks)
    states = {t["id"]: t["state"] for t in data["tasks"]}
    assert states["DEMO-0"] == "done"
    assert states["DEMO-1.2"] == "ready"
    assert states["DEMO-3"] == "blocked"
    assert data["layers"] == analyze(load_board(SAMPLE)).to_dict()["layers"]
    assert ["DEMO-1", "DEMO-1.2"] in data["edges"]["parent"]


def test_html_hostile_text_cannot_break_out(tmp_path, capsys):
    evil = ["</script><script>alert(1)</script>", "<img src=x onerror=alert(1)>", "a\"b'c&d", "<!-- x"]
    for i, title in enumerate(evil, 1):
        write(
            tmp_path,
            f"t-{i}.md",
            f"---\nid: X-{i}\ntitle: {json.dumps(title)}\nstatus: To Do\ndependencies: []\n"
            f"labels: [{json.dumps(title)}]\n---\n",
        )
    html = _html_cli(tmp_path, capsys)
    body = html.split('<script id="roadmap-data"', 1)[1].split("</script>", 1)[0]
    assert "<" not in body.split(">", 1)[1]  # only the JSON text remains before the real close
    assert html.count("</script>") == 2  # data block + code block, nothing injected
    assert "<img" not in html and "alert(1)</script>" not in html
    data = _payload(html)
    assert sorted(t["title"] for t in data["tasks"]) == sorted(evil)
    assert sorted(t["labels"][0] for t in data["tasks"]) == sorted(evil)


def test_html_cycle_state(tmp_path, capsys):
    write(tmp_path, "a.md", task("C-1", deps="C-2"))
    write(tmp_path, "b.md", task("C-2", deps="C-1"))
    write(tmp_path, "c.md", task("C-3", deps="C-1"))
    states = {t["id"]: t["state"] for t in _payload(_html_cli(tmp_path, capsys))["tasks"]}
    assert states == {"C-1": "cycle", "C-2": "cycle", "C-3": "cycle"}


def test_html_filters(capsys):
    data = _payload(_html_cli(SAMPLE, capsys, "--root", "DEMO-4"))
    assert [t["id"] for t in data["tasks"]] == ["DEMO-4"]
    data = _payload(_html_cli(SAMPLE, capsys, "--status", "done"))
    assert {t["id"] for t in data["tasks"]} == {"DEMO-0", "DEMO-1.1"}
    assert all(e[0] in {"DEMO-0", "DEMO-1.1"} and e[1] in {"DEMO-0", "DEMO-1.1"} for e in data["edges"]["dependency"])
    # state is computed on the full board, not the filtered one
    data = _payload(_html_cli(SAMPLE, capsys, "--status", "To Do"))
    states = {t["id"]: t["state"] for t in data["tasks"]}
    assert states["DEMO-2"] == "blocked"


def test_html_unknown_root_and_output_file(tmp_path, capsys):
    assert main(["html", str(SAMPLE), "--root", "NOPE-1"]) == 2
    assert "unknown root" in capsys.readouterr().err
    out = tmp_path / "g.html"
    assert main(["html", str(SAMPLE), "-o", str(out)]) == 0
    assert capsys.readouterr().out == ""
    assert _payload(out.read_text(encoding="utf-8"))["tasks"]


def test_html_is_read_only(tmp_path, capsys):
    import shutil

    board = tmp_path / "backlog"
    shutil.copytree(SAMPLE, board)

    def snap():
        return {p: p.read_bytes() for p in board.rglob("*") if p.is_file()}

    before = snap()
    _html_cli(board, capsys, "--root", "DEMO-1")
    assert snap() == before
