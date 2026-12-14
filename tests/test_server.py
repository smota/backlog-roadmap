from __future__ import annotations

import http.client
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

import pytest

from backlog_roadmap.analysis import analyze
from backlog_roadmap.cli import _build, main
from backlog_roadmap.html import csp_hash, to_html
from backlog_roadmap.parser import load_board
from backlog_roadmap.server import (
    BoardStore,
    RoadmapHTTPServer,
    build_store_from_args,
    create_server,
    discover_boards,
    normalize_base_path,
    parse_board_spec,
    validate_board_key,
)
from backlog_roadmap.serving import store as store_mod

SAMPLE = Path(__file__).parent / "fixtures" / "sample" / "backlog"


def _write_task(
    board_root: Path,
    filename: str,
    task_id: str,
    *,
    title: str = "Task",
    status: str = "To Do",
    deps: list[str] | None = None,
    sub: str = "tasks",
) -> Path:
    folder = board_root / sub
    folder.mkdir(parents=True, exist_ok=True)
    dep_str = ", ".join(deps or [])
    content = (
        f"---\n"
        f"id: {task_id}\n"
        f"title: {json.dumps(title)}\n"
        f"status: {status}\n"
        f"dependencies: [{dep_str}]\n"
        f"---\n"
    )
    path = folder / filename
    path.write_text(content, encoding="utf-8")
    return path


def _extract_payload(page: str) -> dict:
    marker = '<script id="roadmap-data" type="application/json">'
    start = page.index(marker) + len(marker)
    return json.loads(page[start : page.index("</script>", start)])


@contextmanager
def _running_server(srv: RoadmapHTTPServer) -> Iterator[tuple[str, int, RoadmapHTTPServer]]:
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    thread.start()
    host, port = srv.server_address[:2]
    try:
        yield host, port, srv
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=5)


def _request(
    host: str,
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection(host, port, timeout=5)
    try:
        conn.request(method, path, body=body)
        resp = conn.getresponse()
        headers = {k.lower(): v for k, v in resp.getheaders()}
        data = resp.read()
        return resp.status, headers, data
    finally:
        conn.close()


def _read_sse_events(
    resp: http.client.HTTPResponse, count: int, timeout: float = 5.0
) -> list[tuple[str | None, str]]:
    """Read `count` SSE messages (or comment lines starting with ':') from an open response."""
    events: list[tuple[str | None, str]] = []
    deadline = time.monotonic() + timeout
    event_name: str | None = None
    data_lines: list[str] = []

    if resp.fp is not None and hasattr(resp.fp, "raw"):
        sock = getattr(resp.fp.raw, "_sock", None)
        if sock is not None:
            sock.settimeout(timeout)

    while len(events) < count and time.monotonic() < deadline:
        raw = resp.fp.readline()
        if not raw:
            break
        line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
        if line == "":
            if event_name is not None or data_lines:
                events.append((event_name, "\n".join(data_lines)))
                event_name = None
                data_lines = []
            continue
        if line.startswith(":"):
            events.append(("comment", line[1:].strip()))
            continue
        if line.startswith("event:"):
            event_name = line[len("event:") :].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:") :].strip())
    return events


# --- CLI & configuration validation ---


def test_validate_board_key_and_base_path():
    assert validate_board_key("alpha") == "alpha"
    assert validate_board_key("proj-1_ok") == "proj-1_ok"
    for bad in ("", "Alpha", "-bad", "_bad", "../etc", "a/b", "a.b", "a b"):
        with pytest.raises(ValueError):
            validate_board_key(bad)

    assert normalize_base_path(None) == ""
    assert normalize_base_path("") == ""
    assert normalize_base_path("/") == ""
    assert normalize_base_path("roadmaps") == "/roadmaps"
    assert normalize_base_path("/roadmaps/") == "/roadmaps"
    assert normalize_base_path("/a/b/") == "/a/b"
    for bad in ("/../x", "/a/../b", "/a?b", "/a#b", "/a\\b", "/a b", "/a//b"):
        with pytest.raises(ValueError):
            normalize_base_path(bad)


def test_cli_serve_arg_validation(tmp_path, capsys):
    # Neither --board, --boards-dir, nor positional board_dir
    assert main(["serve"]) == 2
    assert "at least one" in capsys.readouterr().err

    # Malformed --board
    assert main(["serve", "--board", "no-equals"]) == 2
    assert "KEY=PATH" in capsys.readouterr().err

    # Invalid key
    assert main(["serve", "--board", f"BAD={SAMPLE}"]) == 2
    assert "invalid board key" in capsys.readouterr().err

    assert main(["serve", "--board", f"../escape={SAMPLE}"]) == 2
    assert "invalid board key" in capsys.readouterr().err

    # Missing directory
    assert main(["serve", "--board", f"demo={tmp_path / 'missing'}"]) == 2
    assert "not found" in capsys.readouterr().err

    assert main(["serve", "--boards-dir", str(tmp_path / "missing")]) == 2
    assert "not found" in capsys.readouterr().err

    # Poll interval below 0.1 or non-finite
    assert main(["serve", "--board", f"demo={SAMPLE}", "--poll-interval", "0.05"]) == 2
    assert "poll-interval" in capsys.readouterr().err

    assert main(["serve", "--board", f"demo={SAMPLE}", "--poll-interval", "nan"]) == 2
    assert "poll-interval" in capsys.readouterr().err

    # Port out of range
    assert main(["serve", "--board", f"demo={SAMPLE}", "--port", "-1"]) == 2
    assert "port" in capsys.readouterr().err

    assert main(["serve", "--board", f"demo={SAMPLE}", "--port", "70000"]) == 2
    assert "port" in capsys.readouterr().err

    # Invalid base path
    assert main(["serve", "--board", f"demo={SAMPLE}", "--base-path", "/../bad"]) == 2
    assert "invalid base path" in capsys.readouterr().err


def test_build_store_positional_and_overrides(tmp_path):
    boards_dir = tmp_path / "all"
    # 1) backlog/config.yml only
    cfg_board = boards_dir / "alpha" / "backlog"
    cfg_board.mkdir(parents=True)
    (cfg_board / "config.yml").write_text("project_name: Alpha Project\n", encoding="utf-8")

    # 2) backlog/tasks/
    _write_task(boards_dir / "beta" / "backlog", "b-1.md", "B-1", title="Beta task")

    # 3) direct tasks/
    _write_task(boards_dir / "gamma", "g-1.md", "G-1", title="Gamma task")

    # Ignored: not a board
    (boards_dir / "notes").mkdir(parents=True)
    (boards_dir / "notes" / "readme.md").write_text("hi\n", encoding="utf-8")

    # Ignored: invalid key name
    _write_task(boards_dir / "Bad Key", "x-1.md", "X-1")

    discovered = discover_boards(boards_dir)
    assert list(discovered.keys()) == ["alpha", "beta", "gamma"]

    # Explicit --board adds a board and overrides an auto-discovered board
    override_dir = tmp_path / "beta-override"
    _write_task(override_dir, "o-1.md", "O-1", title="Overridden beta")
    extra_dir = tmp_path / "delta-src"
    _write_task(extra_dir, "d-1.md", "D-1", title="Delta task")

    args = _build().parse_args(
        [
            "serve",
            "--boards-dir",
            str(boards_dir),
            "--board",
            f"beta={override_dir}",
            "--board",
            f"delta={extra_dir}",
            "--port",
            "0",
        ]
    )
    store, host, port, poll = build_store_from_args(args)
    assert host == "127.0.0.1"
    assert port == 0
    assert poll == 1.5
    paths = store.get_board_paths()
    assert list(paths.keys()) == ["alpha", "beta", "delta", "gamma"]
    assert paths["beta"] == override_dir.resolve()
    assert paths["delta"] == extra_dir.resolve()

    # Positional convenience mode
    pos_args = _build().parse_args(["serve", str(SAMPLE), "--port", "0"])
    pos_store, _, _, _ = build_store_from_args(pos_args)
    assert "sample" in pos_store.get_board_paths()


# --- HTTP API, HTML, CSP, base-path, errors ---


@pytest.mark.parametrize(("flags", "mode"), [([], "lazy"), (["--no-body"], "none")])
def test_serve_cli_body_mode(tmp_path, flags, mode):
    path = _write_task(tmp_path, "t-1.md", "T-1")
    with path.open("a", encoding="utf-8") as file:
        file.write("\nPrivate task description\n")
    args = _build().parse_args(["serve", "--board", f"demo={tmp_path}", "--port", "0", *flags])
    store, host, port, interval = build_store_from_args(args)
    srv = RoadmapHTTPServer((host, port), store, poll_interval=interval, quiet=True)
    with _running_server(srv) as (host, port, _):
        status, _, body = _request(host, port, "GET", "/boards/demo")
        assert status == 200
        assert b"Private task description" not in body
        data = _extract_payload(body.decode("utf-8"))
        assert data["body_mode"] == mode
        assert "body" not in data["tasks"][0]


def test_http_endpoints_and_filters(tmp_path):
    boards_dir = tmp_path / "boards"
    demo_dir = boards_dir / "demo" / "backlog"
    shutil.copytree(SAMPLE, demo_dir)
    (demo_dir / "config.yml").write_text("project_name: Demo Roadmap\n", encoding="utf-8")

    srv = create_server(boards_dir=boards_dir, port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        # /healthz (GET and HEAD)
        status, headers, body = _request(host, port, "GET", "/healthz")
        assert status == 200
        assert body == b"ok\n"
        assert headers["content-type"].startswith("text/plain")
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cache-control"] == "no-store"

        status, headers, body = _request(host, port, "HEAD", "/healthz")
        assert status == 200
        assert body == b""
        assert headers["content-length"] == "3"
        assert headers["x-content-type-options"] == "nosniff"

        # /api/boards
        status, headers, body = _request(host, port, "GET", "/api/boards")
        assert status == 200
        assert headers["content-type"].startswith("application/json")
        boards_resp = json.loads(body)
        assert len(boards_resp["boards"]) == 1
        b = boards_resp["boards"][0]
        assert b["key"] == "demo"
        assert b["name"] == "Demo Roadmap"
        assert b["counts"] == {"total": 7, "done": 2, "ready": 3, "blocked": 2, "cycle": 0}
        assert len(b["digest"]) == 64
        assert b["updatedAt"].endswith("Z")
        assert b["htmlUrl"] == "/boards/demo"
        assert b["analysisUrl"] == "/api/boards/demo/analysis"

        # /api/boards/<key>/analysis (unfiltered matches analyze --json)
        status, _, body = _request(host, port, "GET", "/api/boards/demo/analysis")
        assert status == 200
        analysis_resp = json.loads(body)
        expected = analyze(load_board(demo_dir)).to_dict()
        for k, v in expected.items():
            assert analysis_resp[k] == v
        assert analysis_resp["key"] == "demo"
        assert analysis_resp["digest"] == b["digest"]
        assert analysis_resp["updatedAt"] == b["updatedAt"]

        # /api/boards/<key>/analysis with repeatable ?status= and ?root=
        status, _, body = _request(
            host, port, "GET", "/api/boards/demo/analysis?status=To+Do&status=Done"
        )
        assert status == 200
        filtered = json.loads(body)
        assert filtered["task_count"] == 6
        assert "DEMO-1" not in filtered["ready"]  # DEMO-1 is In Progress
        assert "DEMO-1.2" in filtered["ready"]

        status, _, body = _request(host, port, "GET", "/api/boards/demo/analysis?root=DEMO-4")
        assert status == 200
        rooted = json.loads(body)
        assert rooted["task_count"] == 1
        assert rooted["ready"] == ["DEMO-4"]

        # Unknown root returns 400
        status, headers, body = _request(host, port, "GET", "/api/boards/demo/analysis?root=NOPE-1")
        assert status == 400
        assert headers["x-content-type-options"] == "nosniff"
        assert "unknown root" in json.loads(body)["error"]

        # /boards/<key> HTML, CSP, live-reload config, filters
        status, headers, body = _request(host, port, "GET", "/boards/demo?status=To+Do")
        assert status == 200
        assert headers["content-type"].startswith("text/html")
        live_csp = headers["content-security-policy"]
        assert "connect-src 'self'" in live_csp and "unsafe-inline" not in live_csp
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["cache-control"] == "no-store"
        page = body.decode("utf-8")
        assert f'content="{live_csp}"' in page
        assert "EventSource" in page
        assert "innerHTML" not in page and "eval(" not in page
        assert page.count("</script>") == 2
        payload = _extract_payload(page)
        assert payload["live_reload"] == {
            "eventsUrl": "/events?board=demo",
            "board": "demo",
            "digest": b["digest"],
        }
        states = {t["id"]: t["state"] for t in payload["tasks"]}
        assert states["DEMO-2"] == "blocked"
        assert "DEMO-1" not in states

        # / index page
        status, headers, body = _request(host, port, "GET", "/")
        assert status == 200
        index_csp = headers["content-security-policy"]
        assert "unsafe-inline" not in index_csp and "connect-src 'self'" in index_csp
        index_html = body.decode("utf-8")
        script = index_html.split("<script>", 1)[1].split("</script>", 1)[0]
        assert f"script-src {csp_hash(script)}" in index_csp
        assert f'content="{index_csp}"' in index_html
        assert 'href="/boards/demo"' in index_html
        assert 'href="/api/boards/demo/analysis"' in index_html
        assert "Demo Roadmap" in index_html


def test_module_entrypoint_help():
    for argv in (["--help"], ["serve", "--help"]):
        res = subprocess.run(
            [sys.executable, "-m", "backlog_roadmap", *argv],
            capture_output=True,
            text=True,
            check=False,
        )
        assert res.returncode == 0, res.stderr
        assert "backlog-roadmap" in res.stdout


def test_base_path_prefixing_and_stripped_proxy(tmp_path):
    board_dir = tmp_path / "proj"
    _write_task(board_dir, "t-1.md", "T-1", title="First")

    srv = create_server(boards={"proj": board_dir}, base_path="/roadmaps/", port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        # Mismatched prefixes, unknown paths, invalid keys, and traversal still return 404
        for bad in (
            "/roadmaps-other/healthz",
            "/roadmaps/unknown",
            "/unknown",
            "/roadmaps/boards/BAD",
            "/boards/BAD",
            "/roadmaps/boards/../healthz",
            "/boards/../healthz",
        ):
            status, headers, _ = _request(host, port, "GET", bad)
            assert status == 404, bad
            assert headers["x-content-type-options"] == "nosniff"

        # Index works both prefixed (/roadmaps, /roadmaps/) and stripped (/)
        for idx in ("/roadmaps", "/roadmaps/", "/"):
            status, _, body = _request(host, port, "GET", idx)
            assert status == 200, idx
            text = body.decode("utf-8")
            assert 'href="/roadmaps/boards/proj"' in text
            assert 'href="/roadmaps/api/boards/proj/analysis"' in text

        # Healthcheck works both prefixed and stripped
        for path in ("/roadmaps/healthz", "/healthz"):
            status, _, body = _request(host, port, "GET", path)
            assert status == 200 and body == b"ok\n", path

        # /api/boards works both prefixed and stripped, and URLs keep base-path
        for path in ("/roadmaps/api/boards", "/api/boards"):
            status, _, body = _request(host, port, "GET", path)
            assert status == 200, path
            item = json.loads(body)["boards"][0]
            assert item["htmlUrl"] == "/roadmaps/boards/proj"
            assert item["analysisUrl"] == "/roadmaps/api/boards/proj/analysis"

        # /api/boards/<key>/analysis works both prefixed and stripped
        for path in ("/roadmaps/api/boards/proj/analysis", "/api/boards/proj/analysis"):
            status, _, body = _request(host, port, "GET", path)
            assert status == 200, path
            assert json.loads(body)["key"] == "proj"

        # /boards/<key> works both prefixed and stripped, and links keep base-path
        for path in ("/roadmaps/boards/proj", "/boards/proj"):
            status, _, body = _request(host, port, "GET", path)
            assert status == 200, path
            page = body.decode("utf-8")
            assert 'href="/roadmaps/"' in page
            payload = _extract_payload(page)
            assert payload["live_reload"]["eventsUrl"] == "/roadmaps/events?board=proj"

        # /events works both prefixed and stripped
        for path in ("/roadmaps/events?board=proj", "/events?board=proj"):
            status, headers, body = _request(host, port, "HEAD", path)
            assert status == 200, path
            assert headers["content-type"].startswith("text/event-stream")
            assert body == b""


def test_errors_traversal_and_method_not_allowed(tmp_path):
    board_dir = tmp_path / "proj"
    _write_task(board_dir, "t-1.md", "T-1")

    srv = create_server(boards={"proj": board_dir}, port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        # 404 on unknown and invalid keys / path traversal probes
        for bad_path in (
            "/boards/unknown",
            "/boards/UPPER",
            "/boards/..",
            "/boards/../healthz",
            "/boards/%2e%2e",
            "/boards/proj%2f..%2fetc",
            "/boards/proj\\etc",
            "/api/boards/unknown/analysis",
            "/api/boards/BAD/analysis",
            "/events?board=unknown",
            "/events?board=BAD",
            "/boards//proj",
            "/does-not-exist",
        ):
            status, headers, _ = _request(host, port, "GET", bad_path)
            assert status == 404, bad_path
            assert headers["x-content-type-options"] == "nosniff"
            assert headers["cache-control"] == "no-store"

        # 405 Method Not Allowed on write/other/custom methods
        for method in ("POST", "PUT", "DELETE", "PATCH", "OPTIONS", "PROPFIND"):
            status, headers, _ = _request(host, port, method, "/api/boards")
            assert status == 405, method
            assert headers["allow"] == "GET, HEAD"
            assert headers["x-content-type-options"] == "nosniff"
            assert headers["cache-control"] == "no-store"

        # 400 Bad Request on unknown ?root= for HTML endpoint too
        status, headers, body = _request(host, port, "GET", "/boards/proj?root=NOPE-1")
        assert status == 400
        assert headers["x-content-type-options"] == "nosniff"
        assert "unknown root" in json.loads(body)["error"]

        # HEAD works across read endpoints
        for path in ("/", "/api/boards", "/api/boards/proj/analysis", "/boards/proj"):
            status, headers, body = _request(host, port, "HEAD", path)
            assert status == 200, path
            assert body == b""
            assert headers["x-content-type-options"] == "nosniff"
            assert headers["cache-control"] == "no-store"


def test_hostile_config_name_and_task_text_escaped(tmp_path):
    board_dir = tmp_path / "evil" / "backlog"
    board_dir.mkdir(parents=True)
    (board_dir / "config.yml").write_text(
        'project_name: "</title><script>alert(1)</script>"\n',
        encoding="utf-8",
    )
    _write_task(board_dir, "t-1.md", "T-1", title="</script><img src=x onerror=alert(1)>")

    srv = create_server(boards={"evil": tmp_path / "evil"}, port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        status, _, body = _request(host, port, "GET", "/")
        assert status == 200
        index_html = body.decode("utf-8")
        assert "<script>alert(1)</script>" not in index_html
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in index_html

        status, _, body = _request(host, port, "GET", "/boards/evil")
        assert status == 200
        page = body.decode("utf-8")
        assert "<script>alert(1)</script>" not in page
        assert "<img" not in page
        assert page.count("</script>") == 2


# --- Caching & live reload (mtime invalidation + SSE) ---


def test_mtime_cache_hit_and_invalidation(tmp_path, monkeypatch):
    board_dir = tmp_path / "live"
    t1 = _write_task(board_dir, "t-1.md", "T-1", status="To Do")
    _write_task(board_dir, "t-2.md", "T-2", status="To Do", deps=["T-1"])

    parse_calls = 0
    real_load = store_mod.load_board

    def counting_load(path):
        nonlocal parse_calls
        parse_calls += 1
        return real_load(path)

    monkeypatch.setattr(store_mod, "load_board", counting_load)

    srv = create_server(boards={"live": board_dir}, port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        # First request parses once
        status, _, body1 = _request(host, port, "GET", "/api/boards/live/analysis")
        assert status == 200
        data1 = json.loads(body1)
        assert data1["ready"] == ["T-1"]
        assert data1["blocked"] == {"T-2": ["T-1"]}
        assert parse_calls == 1

        # Repeated requests to analysis and HTML hit the cache without re-parsing
        status, _, body2 = _request(host, port, "GET", "/api/boards/live/analysis")
        assert status == 200
        assert json.loads(body2)["digest"] == data1["digest"]
        status, _, _ = _request(host, port, "GET", "/boards/live")
        assert status == 200
        status, _, body = _request(host, port, "GET", "/api/boards/live/tasks/T-1")
        assert status == 200
        assert json.loads(body)["digest"] == data1["digest"]
        assert json.loads(body)["body"] == ""
        assert parse_calls == 1

        # Modify T-1 to Done -> digest changes -> next request re-parses automatically
        t1.write_text(
            "---\nid: T-1\ntitle: \"Task updated\"\nstatus: Done\ndependencies: []\n---\nBody updated\n",
            encoding="utf-8",
        )
        # Bump mtime explicitly so fast filesystems always observe a new mtime_ns
        st = t1.stat()
        os.utime(t1, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))

        status, _, body3 = _request(host, port, "GET", "/api/boards/live/analysis")
        assert status == 200
        data3 = json.loads(body3)
        assert parse_calls == 2
        assert data3["digest"] != data1["digest"]
        assert data3["ready"] == ["T-2"]
        assert data3["blocked"] == {}
        status, _, body = _request(host, port, "GET", "/api/boards/live/tasks/T-1")
        assert status == 200
        assert json.loads(body) == {"id": "T-1", "body": "Body updated", "digest": data3["digest"]}
        assert parse_calls == 2


def test_sse_events_ready_changed_and_keepalive(tmp_path):
    board_dir = tmp_path / "sseboard"
    task_file = _write_task(board_dir, "t-1.md", "T-1", status="To Do")

    srv = create_server(
        boards={"sseboard": board_dir},
        port=0,
        poll_interval=0.1,
        keepalive_interval=0.25,
        quiet=True,
    )
    with _running_server(srv) as (host, port, _):
        # HEAD /events closes cleanly without streaming
        status, headers, body = _request(host, port, "HEAD", "/events?board=sseboard")
        assert status == 200
        assert headers["content-type"].startswith("text/event-stream")
        assert body == b""

        # GET /events?board=sseboard streams ready, then changed on file edit
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("GET", "/events?board=sseboard")
            resp = conn.getresponse()
            assert resp.status == 200
            assert resp.getheader("Content-Type").startswith("text/event-stream")
            assert resp.getheader("X-Content-Type-Options") == "nosniff"
            assert resp.getheader("Cache-Control") == "no-store"

            first = _read_sse_events(resp, 1, timeout=3.0)
            assert len(first) == 1
            ev_name, ev_data = first[0]
            assert ev_name == "ready"
            ready_obj = json.loads(ev_data)
            assert ready_obj["board"] == "sseboard"
            initial_digest = ready_obj["digest"]

            # Wait briefly for a keepalive comment when idle
            ka = _read_sse_events(resp, 1, timeout=3.0)
            assert ka[0] == ("comment", "keepalive")

            # Edit the task file and expect event: changed
            task_file.write_text(
                "---\nid: T-1\ntitle: \"Edited\"\nstatus: Done\ndependencies: []\n---\n",
                encoding="utf-8",
            )
            st = task_file.stat()
            os.utime(task_file, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

            changed = None
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                batch = _read_sse_events(resp, 1, timeout=1.5)
                if not batch:
                    break
                name, data = batch[0]
                if name == "changed":
                    changed = json.loads(data)
                    break
            assert changed is not None
            assert changed["board"] == "sseboard"
            assert changed["digest"] != initial_digest
        finally:
            conn.close()


def test_sse_all_boards_stream(tmp_path):
    b1 = tmp_path / "one"
    b2 = tmp_path / "two"
    _write_task(b1, "a-1.md", "A-1", status="To Do")
    f2 = _write_task(b2, "b-1.md", "B-1", status="To Do")

    srv = create_server(boards={"one": b1, "two": b2}, port=0, poll_interval=0.1, quiet=True)
    with _running_server(srv) as (host, port, _):
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("GET", "/events")
            resp = conn.getresponse()
            assert resp.status == 200
            ev_name, ev_data = _read_sse_events(resp, 1, timeout=3.0)[0]
            assert ev_name == "ready"
            ready_boards = json.loads(ev_data)["boards"]
            assert set(ready_boards) == {"one", "two"}

            f2.write_text(
                "---\nid: B-1\ntitle: \"Changed\"\nstatus: Done\ndependencies: []\n---\n",
                encoding="utf-8",
            )
            st = f2.stat()
            os.utime(f2, ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))

            ev_name, ev_data = _read_sse_events(resp, 1, timeout=3.0)[0]
            assert ev_name == "changed"
            msg = json.loads(ev_data)
            assert msg["board"] == "two"
            assert msg["digest"] != ready_boards["two"]
        finally:
            conn.close()


@pytest.mark.parametrize("board_filter", ["", "?board=demo"])
@pytest.mark.parametrize("explicit", [False, True])
def test_sse_reports_board_removal(tmp_path, board_filter, explicit):
    board = tmp_path / "demo"
    _write_task(board, "t-1.md", "T-1")
    options = {"boards": {"demo": board}} if explicit else {"boards_dir": tmp_path}
    srv = create_server(**options, port=0, poll_interval=0.1, quiet=True)
    with _running_server(srv) as (host, port, _):
        conn = http.client.HTTPConnection(host, port, timeout=5)
        try:
            conn.request("GET", "/events" + board_filter)
            resp = conn.getresponse()
            name, data = _read_sse_events(resp, 1, timeout=3.0)[0]
            assert name == "ready"
            ready = json.loads(data)
            digest = ready["digest"] if board_filter else ready["boards"]["demo"]
            board.rename(tmp_path / ".gone")
            name, data = _read_sse_events(resp, 1, timeout=3.0)[0]
            assert name == "removed"
            assert json.loads(data) == {"board": "demo", "digest": digest}
            assert _request(host, port, "GET", "/api/boards/demo")[0] == 404

            _write_task(board, "t-2.md", "T-2")
            name, data = _read_sse_events(resp, 1, timeout=3.0)[0]
            assert name == "changed"
            assert json.loads(data)["board"] == "demo"
        finally:
            conn.close()


@pytest.mark.parametrize("no_body", [False, True])
def test_live_payload_and_task_body(tmp_path, no_body):
    board = tmp_path / "demo"
    task = _write_task(board, "special.md", '"T/é #1"', deps=["T-2"])
    _write_task(board, "t-2.md", "T-2", status="In Progress")
    task.write_text(task.read_text(encoding="utf-8") + "\nBody for the first task.\n", encoding="utf-8")
    srv = create_server(boards={"demo": board}, base_path="/tools/roadmaps", no_body=no_body,
                        port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        prefix = "/tools/roadmaps"
        query = "?status=To+Do"
        status, _, page = _request(host, port, "GET", prefix + "/boards/demo" + query)
        assert status == 200
        initial = _extract_payload(page.decode())
        status, _, raw = _request(host, port, "GET", prefix + "/api/boards/demo" + query)
        assert status == 200
        live = json.loads(raw)
        assert live["digest"] == initial.pop("live_reload")["digest"]
        assert live["name"] == "demo"
        assert live["payload"] == initial
        assert len(initial["tasks"]) == 1
        assert initial["tasks"][0]["state"] == "blocked"
        assert "body" not in initial["tasks"][0]

        route = "/api/boards/%64emo/tasks/T%2F%C3%89%20%231"
        for path in [prefix + route, route]:
            status, _, raw = _request(host, port, "GET", path)
            assert status == 200
            expected = {"id": "T/É #1", "body": "Body for the first task.", "digest": live["digest"]}
            if no_body:
                expected.update(body=None, body_mode="none")
            assert json.loads(raw) == expected
            status, headers, body = _request(host, port, "HEAD", path)
            assert status == 200 and body == b""
            assert headers["content-length"] == str(len(raw))

        for missing in ["missing/tasks/T-2", "demo/tasks/missing", "demo/tasks/%FF"]:
            assert _request(host, port, "GET", prefix + "/api/boards/" + missing)[0] == 404


# --- Read-only guarantee & static HTML untouched ---


def test_server_is_strictly_read_only(tmp_path):
    board = tmp_path / "board"
    shutil.copytree(SAMPLE, board)

    def snap():
        return {p: p.read_bytes() for p in board.rglob("*") if p.is_file()}

    before = snap()
    srv = create_server(boards={"demo": board}, port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        for path in ("/", "/healthz", "/api/boards", "/api/boards/demo/analysis", "/boards/demo"):
            status, _, _ = _request(host, port, "GET", path)
            assert status == 200
        status, _, _ = _request(host, port, "POST", "/boards/demo")
        assert status == 405
    assert snap() == before


def test_static_html_stays_offline_without_live_reload(capsys):
    assert main(["html", str(SAMPLE)]) == 0
    static_page = capsys.readouterr().out
    assert "unsafe-inline" not in static_page
    assert "connect-src" not in static_page
    assert "EventSource" not in static_page
    assert "live_reload" not in _extract_payload(static_page)
    assert static_page.count("</script>") == 2

    # Direct to_html without live_reload matches CLI static output
    direct = to_html(load_board(SAMPLE))
    assert direct == static_page


def test_empty_config_only_board_and_cli_startup(tmp_path, monkeypatch, capsys):
    # Board discovered via backlog/config.yml with no tasks/ directory yet
    boards_dir = tmp_path / "workspace"
    cfg_dir = boards_dir / "empty-proj" / "backlog"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.yml").write_text("project_name: Empty Project\n", encoding="utf-8")

    srv = create_server(boards_dir=boards_dir, port=0, quiet=True)
    with _running_server(srv) as (host, port, _):
        status, _, body = _request(host, port, "GET", "/api/boards")
        assert status == 200
        item = json.loads(body)["boards"][0]
        assert item["key"] == "empty-proj"
        assert item["name"] == "Empty Project"
        assert item["counts"] == {"total": 0, "done": 0, "ready": 0, "blocked": 0, "cycle": 0}

        status, _, body = _request(host, port, "GET", "/boards/empty-proj")
        assert status == 200
        page = body.decode("utf-8")
        # Live-reload setup appears before the empty-tasks early return
        assert page.index("new EventSource") < page.index("No tasks match the filters.")

        # Adding a first task invalidates the digest and surfaces immediately
        _write_task(cfg_dir, "e-1.md", "E-1", title="First task")
        status, _, body = _request(host, port, "GET", "/api/boards/empty-proj/analysis")
        assert status == 200
        data = json.loads(body)
        assert data["task_count"] == 1
        assert data["ready"] == ["E-1"]

    # CLI run_serve prints listening URL and handles KeyboardInterrupt cleanly
    def fake_serve_forever(self, *args, **kwargs):
        raise KeyboardInterrupt()

    monkeypatch.setattr(RoadmapHTTPServer, "serve_forever", fake_serve_forever)
    rc = main(["serve", "--boards-dir", str(boards_dir), "--port", "0", "--base-path", "/app"])
    assert rc == 0
    out = capsys.readouterr().out
    assert "Serving 1 board(s) on http://127.0.0.1:" in out
    assert "/app/" in out

