"""Read-only HTTP routing and response rendering.

GET /api/boards/<key> returns the board name, digest, and graph payload.
It accepts the same status and root filters as the HTML view.
GET /api/boards/<key>/tasks/<id> returns id, body (Markdown), and digest.
With --no-body it returns body=null and body_mode="none" for a known task.
Unknown board keys and task IDs return 404. Task IDs are URL-decoded once.
"""

from __future__ import annotations

import html as html_mod
import json
import math
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

from ..html import Page, build_csp, fill, load_asset, render_index_page
from .discovery import KEY_RE
from .events import DEFAULT_KEEPALIVE_INTERVAL, DEFAULT_POLL_INTERVAL, MIN_POLL_INTERVAL, stream_events
from .store import BoardStore


def _index_body(boards: list[dict[str, Any]]) -> str:
    rows: list[str] = []
    for b in boards:
        name = html_mod.escape(str(b["name"]), quote=True)
        key = html_mod.escape(str(b["key"]), quote=True)
        html_url = html_mod.escape(str(b["htmlUrl"]), quote=True)
        analysis_url = html_mod.escape(str(b["analysisUrl"]), quote=True)
        c = b["counts"]
        rows.append(
            f'<li>'
            f'<div class="title"><a href="{html_url}">{name}</a>'
            f' <span class="key">{key}</span></div>'
            f'<div class="meta">'
            f'total {c["total"]} &middot; ready {c["ready"]} &middot; '
            f'blocked {c["blocked"]} &middot; done {c["done"]}'
            + (f' &middot; cycle {c["cycle"]}' if c["cycle"] else "")
            + f' &middot; <a href="{analysis_url}">JSON</a>'
            f'</div></li>'
        )
    if rows:
        return "<ul>\n" + "\n".join(rows) + "\n</ul>"
    return '<p class="empty">No boards configured or discovered.</p>'


def render_board_index(boards: list[dict[str, Any]]) -> Page:
    """Render a minimal, self-contained HTML board index with its hash-based CSP."""
    return render_index_page(_index_body(boards))


def render_index_html(boards: list[dict[str, Any]]) -> str:
    return render_board_index(boards).html


def _render_live_index(boards: list[dict[str, Any]], base_path: str) -> Page:
    style = load_asset("styles", "index.css").strip("\n")
    scripts = [load_asset("scripts", name).strip("\n") for name in ("live.js", "index.js")]
    script = '\n"use strict";\n' + "\n".join(scripts) + "\n"
    csp = build_csp(style=f"\n{style}\n", script=script, live=True)
    base = html_mod.escape(base_path, quote=True)
    body = f'<div id="boards" data-base="{base}">{_index_body(boards)}</div>\n'
    body += f"<script>{script}</script>"
    return Page(fill(load_asset("index.html"), csp=csp, style=style, body=body), csp)


def _has_traversal(raw_path: str) -> bool:
    if "\\" in raw_path:
        return True
    lowered = raw_path.lower()
    if "%5c" in lowered or "%2e%2e" in lowered:
        return True
    for seg in raw_path.split("/"):
        if seg == ".." or unquote(seg) == "..":
            return True
    return False


def _decode_key_segment(raw_segment: str) -> str | None:
    lowered = raw_segment.lower()
    if "%2f" in lowered or "%5c" in lowered:
        return None
    key = unquote(raw_segment)
    if not KEY_RE.fullmatch(key):
        return None
    return key


def _decode_task_id(segment: str) -> str | None:
    # Decode once after routing. The result is a board dictionary key, never a path.
    try:
        return unquote(segment, errors="strict")
    except UnicodeDecodeError:
        return None


class RoadmapHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        store: BoardStore,
        *,
        poll_interval: float = DEFAULT_POLL_INTERVAL,
        keepalive_interval: float = DEFAULT_KEEPALIVE_INTERVAL,
        quiet: bool = False,
    ) -> None:
        if not math.isfinite(poll_interval) or poll_interval < MIN_POLL_INTERVAL:
            raise ValueError(f"poll_interval must be >= {MIN_POLL_INTERVAL}")
        self.store = store
        self.poll_interval = float(poll_interval)
        self.keepalive_interval = float(keepalive_interval)
        self.stop_event = threading.Event()
        self.quiet = quiet
        super().__init__(server_address, RoadmapRequestHandler)

    def shutdown(self) -> None:
        self.stop_event.set()
        super().shutdown()


class RoadmapRequestHandler(BaseHTTPRequestHandler):
    server: RoadmapHTTPServer
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:
        if not self.server.quiet:
            super().log_message(format, *args)

    def _write_response(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        head_only: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        if not head_only and body:
            try:
                self.wfile.write(body)
            except OSError:
                pass

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        head_only: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        body = (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")
        self._write_response(
            status,
            "application/json; charset=utf-8",
            body,
            head_only=head_only,
            extra_headers=extra_headers,
        )

    def _send_text(
        self,
        status: int,
        text: str,
        *,
        head_only: bool = False,
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self._write_response(
            status,
            "text/plain; charset=utf-8",
            text.encode("utf-8"),
            head_only=head_only,
            extra_headers=extra_headers,
        )

    def _send_html(
        self,
        status: int,
        page: str,
        *,
        csp: str,
        head_only: bool = False,
    ) -> None:
        self._write_response(
            status,
            "text/html; charset=utf-8",
            page.encode("utf-8"),
            head_only=head_only,
            extra_headers={"Content-Security-Policy": csp},
        )

    def _send_method_not_allowed(self) -> None:
        self._send_json(
            HTTPStatus.METHOD_NOT_ALLOWED,
            {"error": "method not allowed"},
            extra_headers={"Allow": "GET, HEAD"},
        )

    def send_error(
        self, code: int, message: str | None = None, explain: str | None = None
    ) -> None:
        if code == HTTPStatus.NOT_IMPLEMENTED:
            self._send_method_not_allowed()
            return
        try:
            phrase = HTTPStatus(code).phrase
        except ValueError:
            phrase = "error"
        self._send_json(code, {"error": message or phrase})

    def do_POST(self) -> None:
        self._send_method_not_allowed()

    def do_PUT(self) -> None:
        self._send_method_not_allowed()

    def do_DELETE(self) -> None:
        self._send_method_not_allowed()

    def do_PATCH(self) -> None:
        self._send_method_not_allowed()

    def do_OPTIONS(self) -> None:
        self._send_method_not_allowed()

    def do_TRACE(self) -> None:
        self._send_method_not_allowed()

    def do_CONNECT(self) -> None:
        self._send_method_not_allowed()

    def do_HEAD(self) -> None:
        self._handle_read(head_only=True)

    def do_GET(self) -> None:
        self._handle_read(head_only=False)

    def _strip_base_path(self, raw_path: str) -> str:
        path = raw_path or "/"
        base = self.server.store.base_path
        if base:
            if path == base:
                return "/"
            if path.startswith(base + "/"):
                return path[len(base) :]
        return path

    def _handle_read(self, *, head_only: bool) -> None:
        parsed = urlsplit(self.path)
        raw_path = parsed.path or "/"
        rel_path = self._strip_base_path(raw_path)
        segments = [s for s in rel_path.split("/") if s]
        task_route = len(segments) == 5 and segments[:2] == ["api", "boards"] and segments[3] == "tasks"
        structural_path = raw_path.rstrip("/").rsplit("/", 1)[0] if task_route else raw_path
        if "//" in rel_path or _has_traversal(structural_path):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"}, head_only=head_only)
            return

        query = parse_qs(parsed.query, keep_blank_values=False)
        store = self.server.store

        if rel_path == "/healthz":
            self._send_text(HTTPStatus.OK, "ok\n", head_only=head_only)
            return

        if rel_path == "/":
            index = _render_live_index(store.list_boards(), store.base_path)
            self._send_html(HTTPStatus.OK, index.html, csp=index.csp, head_only=head_only)
            return

        if rel_path == "/api/boards":
            boards = self.server.store.list_boards()
            self._send_json(HTTPStatus.OK, {"boards": boards}, head_only=head_only)
            return

        if rel_path == "/events":
            raw_query = parse_qs(parsed.query, keep_blank_values=True)
            self._handle_events(raw_query, head_only=head_only)
            return

        if task_route:
            key = _decode_key_segment(segments[2])
            task_id = _decode_task_id(segments[4])
            data = store.get_task_body(key, task_id) if key is not None and task_id is not None else None
            if data is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "task not found"}, head_only=head_only)
                return
            self._send_json(HTTPStatus.OK, data, head_only=head_only)
            return

        statuses = [s.strip() for s in query.get("status", []) if s.strip()] or None
        roots = [r.strip() for r in query.get("root", []) if r.strip()]
        root = roots[-1] if roots else None

        if len(segments) == 2 and segments[0] == "boards":
            key = _decode_key_segment(segments[1])
            if key is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only
                )
                return
            try:
                page = store.get_html(key, statuses, root)
            except KeyError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": str(exc.args[0])},
                    head_only=head_only,
                )
                return
            if page is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only
                )
                return
            self._send_html(HTTPStatus.OK, page.html, csp=page.csp, head_only=head_only)
            return

        analysis_route = len(segments) == 4 and segments[3] == "analysis"
        if (len(segments) == 3 or analysis_route) and segments[:2] == ["api", "boards"]:
            key = _decode_key_segment(segments[2])
            if key is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only
                )
                return
            get_data = store.get_analysis if analysis_route else store.get_board_data
            try:
                data = get_data(key, statuses, root)
            except KeyError as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": str(exc.args[0])},
                    head_only=head_only,
                )
                return
            if data is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only
                )
                return
            self._send_json(HTTPStatus.OK, data, head_only=head_only)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"}, head_only=head_only)

    def _send_sse_chunk(self, chunk: bytes) -> bool:
        try:
            self.wfile.write(chunk)
            self.wfile.flush()
            return True
        except OSError:
            return False

    def _handle_events(self, query: dict[str, list[str]], *, head_only: bool) -> None:
        store = self.server.store
        board = query["board"][-1] if "board" in query else None

        def board_digests() -> dict[str, str]:
            digest = store.get_digest(board)
            return {} if digest is None else {board: digest}

        read_digests = store.get_all_digests if board is None else board_digests
        initial = read_digests()
        if board is not None and not initial:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only)
            return

        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        if not head_only:
            stream_events(
                initial,
                read_digests,
                self._send_sse_chunk,
                self.server.stop_event,
                board=board,
                poll_interval=self.server.poll_interval,
                keepalive_interval=self.server.keepalive_interval,
            )
