"""Packaged web assets, hash-based CSP, and presentation contracts."""

from __future__ import annotations

import ast
import base64
import hashlib
import json
import re
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import get_type_hints

import pytest

from backlog_roadmap import presentation, server
from backlog_roadmap.analysis import analyze
from backlog_roadmap.cli import main
from backlog_roadmap.html import fill, load_asset, render_html_page, to_html
from backlog_roadmap.parser import load_board
from backlog_roadmap.presentation import (
    SCHEMA_VERSION,
    BoardPayload,
    BoardSummary,
    TaskPayload,
    build_board_payload,
)
from backlog_roadmap.server import render_index_html

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = Path(__file__).parent / "fixtures" / "sample" / "backlog"
LIVE = {"eventsUrl": "/events?board=demo", "board": "demo", "digest": "abc"}


def _sha(block: str) -> str:
    return "'sha256-" + base64.b64encode(hashlib.sha256(block.encode()).digest()).decode() + "'"


def _blocks(page: str) -> tuple[str, str | None]:
    style = re.search(r"<style>(.*?)</style>", page, re.S).group(1)
    m = re.search(r"<script>(.*?)</script>", page, re.S)
    return style, m.group(1) if m else None


def _meta_csp(page: str) -> str:
    return re.search(r'http-equiv="Content-Security-Policy" content="([^"]*)"', page).group(1)


def _payload(page: str) -> dict:
    marker = '<script id="roadmap-data" type="application/json">'
    start = page.index(marker) + len(marker)
    return json.loads(page[start : page.index("</script>", start)])


# --- hash-based CSP ---


@pytest.mark.parametrize("live", [False, True])
def test_csp_hashes_match_inline_blocks(live):
    page = render_html_page(
        load_board(SAMPLE), live_reload=LIVE if live else None, title="Demo", index_url="/"
    )
    assert _meta_csp(page.html) == page.csp
    style, script = _blocks(page.html)
    assert f"style-src {_sha(style)}" in page.csp
    assert f"script-src {_sha(script)}" in page.csp
    assert "unsafe-inline" not in page.csp and "unsafe-eval" not in page.csp
    assert page.csp.startswith("default-src 'none'")
    assert ("connect-src 'self'" in page.csp) is live
    assert ("EventSource" in page.html) is live


def test_csp_hash_changes_with_content():
    board = load_board(SAMPLE)
    static = render_html_page(board)
    live = render_html_page(board, live_reload=LIVE)
    assert static.csp != live.csp  # live adds transport JS and CSS


def test_index_csp_hashes_style_only():
    page = render_index_html([])
    assert "<script" not in page
    style, script = _blocks(page)
    assert script is None
    csp = _meta_csp(page)
    assert csp == f"default-src 'none'; style-src {_sha(style)}"


def test_json_data_block_is_not_executable_and_escapes_lt(tmp_path, capsys):
    (tmp_path / "tasks").mkdir()
    (tmp_path / "tasks" / "t-1 - x.md").write_text(
        "---\nid: T-1\ntitle: '</script><img src=x onerror=alert(1)>'\nstatus: To Do\n---\n"
        "\n</script><script>hostile body</script>\n",
        encoding="utf-8",
    )
    assert main(["html", str(tmp_path)]) == 0
    page = capsys.readouterr().out
    assert 'type="application/json"' in page
    assert page.count("</script>") == 2
    assert "<img" not in page
    data_block = page.split('type="application/json">', 1)[1].split("</script>", 1)[0]
    assert "<" not in data_block
    data = _payload(page)
    assert data["body_mode"] == "inline"
    assert data["tasks"][0]["title"] == "</script><img src=x onerror=alert(1)>"
    assert data["tasks"][0]["body"] == "</script><script>hostile body</script>"

    assert main(["html", str(tmp_path), "--no-body"]) == 0
    page = capsys.readouterr().out
    assert "hostile body" not in page
    data = _payload(page)
    assert data["body_mode"] == "none"
    assert "body" not in data["tasks"][0]


def test_static_cli_output_has_hash_csp(capsys):
    assert main(["html", str(SAMPLE)]) == 0
    page = capsys.readouterr().out
    assert "connect-src" not in _meta_csp(page)
    assert _meta_csp(page) == _meta_csp(to_html(load_board(SAMPLE)))


# --- assets and template slots ---


def test_assets_are_packaged_resources():
    for parts in (
        ("board.html",),
        ("index.html",),
        ("styles", "board.css"),
        ("styles", "live.css"),
        ("styles", "index.css"),
        ("scripts", "board.js"),
        ("scripts", "live.js"),
        ("scripts", "typedefs.js"),
    ):
        assert load_asset(*parts).strip(), parts


def test_web_assets_never_use_unsafe_dom_apis():
    for path in (ROOT / "src" / "backlog_roadmap" / "web").rglob("*"):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            assert "innerHTML" not in text and "eval(" not in text, path
            assert "http://" not in text.replace("http://www.w3.org/2000/svg", ""), path


def test_fill_requires_exact_slots_and_is_single_pass():
    assert fill("a {{x}} b", x="{{x}}") == "a {{x}} b"
    with pytest.raises(ValueError):
        fill("a {{x}}", x="1", y="2")
    with pytest.raises(ValueError):
        fill("{{x}} {{y}}", x="1")


def test_live_transport_only_in_served_pages():
    board = load_board(SAMPLE)
    assert "roadmapLive" not in render_html_page(board).html.replace(
        'if (typeof roadmapLive === "function") roadmapLive(data, render);', ""
    )
    assert "new EventSource" in render_html_page(board, live_reload=LIVE).html


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js is required for the live script test")
def test_live_scripts_refresh_board_and_index_in_place():
    subprocess.run(
        ["node", str(ROOT / "tests" / "live_web_test.cjs"),
         str(ROOT / "src" / "backlog_roadmap" / "web" / "scripts")],
        check=True,
        timeout=15,
    )


# --- presentation contracts ---


def test_payload_contract_keys_and_version():
    board = load_board(SAMPLE)
    data = build_board_payload(board, analyze(board))
    assert data["schema_version"] == SCHEMA_VERSION == 1
    assert set(data) == set(get_type_hints(BoardPayload)) - {"live_reload"}
    assert set(data["summary"]) == set(get_type_hints(BoardSummary))
    assert set(data["tasks"][0]) == set(get_type_hints(TaskPayload))
    assert data["summary"]["total"] == len(data["tasks"])


def test_typedefs_mirror_card_graph_fields():
    js = load_asset("scripts", "typedefs.js")
    # Task detail consumers will add these fields to the browser contract.
    detail_fields = {
        BoardPayload: {"body_mode"},
        TaskPayload: {"body", "releases", "parent_id", "dependencies", "dependents"},
    }
    for cls in (BoardPayload, BoardSummary, TaskPayload):
        for field in set(get_type_hints(cls)) - detail_fields.get(cls, set()):
            assert re.search(rf"\b{field}\b", js), (cls.__name__, field)


def test_summary_counts_cover_full_board_not_filter():
    board = load_board(SAMPLE)
    res = analyze(board)
    full = presentation.summary_counts(board, res)
    assert full["total"] == len(board.tasks)
    filtered = build_board_payload(board, res, ["done"])
    assert filtered["summary"]["total"] < full["total"]
    # a hidden unfinished dependency still blocks a visible task
    todo = build_board_payload(board, res, ["To Do"])
    states = {t["id"]: t["state"] for t in todo["tasks"]}
    assert states["DEMO-2"] == "blocked"


def test_task_relationships_cover_full_board_under_filters(tmp_path):
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    fixtures = {
        "T-1": "status: In Progress\n",
        "T-2": "status: To Do\nparent_task_id: T-1\ndependencies: [T-1, UNKNOWN-1]\n"
        "release: [Spring, Fall]\n",
        "T-3": "status: In Progress\ndependencies: [T-2]\n",
    }
    for tid, fields in fixtures.items():
        (tasks / f"{tid}.md").write_text(f"---\nid: {tid}\n{fields}---\n", encoding="utf-8")
    board = load_board(tmp_path)
    res = analyze(board)
    data = build_board_payload(board, res, ["To Do"])
    assert data["edges"] == {"dependency": [], "parent": []}
    [visible] = data["tasks"]
    assert visible["id"] == "T-2"
    assert visible["state"] == "blocked"
    assert visible["blocked_by"] == ["T-1", "UNKNOWN-1"]
    assert visible["parent_id"] == "T-1"
    assert visible["dependencies"] == ["T-1", "UNKNOWN-1"]
    assert visible["dependents"] == ["T-3"]
    assert visible["releases"] == ["Spring", "Fall"]


def test_payload_reuses_given_analysis(monkeypatch):
    board = load_board(SAMPLE)
    res = analyze(board)

    def boom(_):
        raise AssertionError("analysis recomputed")

    monkeypatch.setattr("backlog_roadmap.html.analyze", boom)
    page = render_html_page(board, analysis=res)
    assert _payload(page.html)["schema_version"] == SCHEMA_VERSION


def test_store_html_reuses_cached_analysis(monkeypatch):
    store = server.BoardStore(explicit_boards={"demo": SAMPLE})
    store.get_snapshot("demo")

    def boom(_):
        raise AssertionError("analysis recomputed")

    monkeypatch.setattr("backlog_roadmap.html.analyze", boom)
    assert store.get_html("demo") is not None


def test_payloads_exclude_local_paths(tmp_path, capsys):
    tasks = tmp_path / "tasks"
    tasks.mkdir()
    (tasks / "a-1 - ok.md").write_text("---\nid: A-1\ntitle: ok\nstatus: To Do\n---\n", encoding="utf-8")
    (tasks / "a-2 - dup.md").write_text("---\nid: A-1\ntitle: dup\nstatus: To Do\n---\n", encoding="utf-8")
    (tasks / "bad - broken.md").write_text("---\nid: [unterminated\n---\n", encoding="utf-8")
    board = load_board(tmp_path)
    res = analyze(board)
    assert res.problems  # the diagnostics still exist and keep their cause
    data = build_board_payload(board, res)
    assert data["problems"]
    blob = json.dumps(data)
    assert str(tmp_path) not in blob and str(tmp_path).replace("\\", "\\\\") not in blob
    assert all(set(p) == {"file", "message"} and "/" not in p["file"] and "\\" not in p["file"] for p in data["problems"])
    assert any("duplicate id A-1" in p["message"] for p in data["problems"])


# --- no private helper coupling ---


def test_server_imports_no_private_names_from_html():
    tree = ast.parse((ROOT / "src" / "backlog_roadmap" / "server.py").read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in ("html", "presentation") and node.level == 1:
            assert not any(a.name.startswith("_") for a in node.names), node.names
    assert not hasattr(sys.modules["backlog_roadmap.html"], "_state")


# --- wheel packaging and offline render ---


@pytest.mark.skipif(shutil.which("uv") is None, reason="uv is required to build the wheel")
def test_wheel_contains_web_assets_and_renders_offline(tmp_path):
    out = tmp_path / "dist"
    build = subprocess.run(
        ["uv", "build", "--wheel", "--out-dir", str(out), str(ROOT)],
        capture_output=True,
        text=True,
    )
    if build.returncode != 0:
        pytest.skip(f"wheel build unavailable: {build.stderr.strip()[-300:]}")
    wheel = next(out.glob("*.whl"))
    with zipfile.ZipFile(wheel) as zf:
        names = set(zf.namelist())
        extracted = tmp_path / "site"
        zf.extractall(extracted)
    for rel in (
        "board.html",
        "index.html",
        "styles/board.css",
        "styles/live.css",
        "styles/index.css",
        "scripts/board.js",
        "scripts/live.js",
        "scripts/typedefs.js",
    ):
        assert f"backlog_roadmap/web/{rel}" in names, rel
    assert "backlog_roadmap/presentation.py" in names

    # Run the extracted wheel (not the source tree) from a clean cwd.
    work = tmp_path / "cwd"
    work.mkdir()
    env = {"PYTHONPATH": str(extracted), "PATH": "", "SYSTEMROOT": __import__("os").environ.get("SYSTEMROOT", "")}
    page_file = work / "out.html"
    res = subprocess.run(
        [sys.executable, "-I", "-c",
         "import sys; sys.path.insert(0, sys.argv[1]); import backlog_roadmap, pathlib;"
         "assert str(pathlib.Path(backlog_roadmap.__file__).resolve()).startswith(sys.argv[1]);"
         "from backlog_roadmap.cli import main; sys.exit(main(['html', sys.argv[2], '-o', sys.argv[3]]))",
         str(extracted.resolve()), str(SAMPLE), str(page_file)],
        capture_output=True,
        text=True,
        cwd=work,
        env=env,
    )
    assert res.returncode == 0, res.stderr
    page = page_file.read_text(encoding="utf-8")
    assert "https://" not in page and "<script src" not in page and "<link" not in page
    style, script = _blocks(page)
    assert _meta_csp(page) == (
        f"default-src 'none'; style-src {_sha(style)}; script-src {_sha(script)}"
    )
