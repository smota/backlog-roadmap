"""Read-only HTTP server with live reload over Server-Sent Events. Zero external dependencies."""

from __future__ import annotations

import hashlib
import html as html_mod
import json
import math
import os
import re
import sys
import threading
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, unquote, urlsplit

import yaml

from .analysis import Analysis, analyze
from .html import LIVE_CSP, _state, to_html
from .model import Board
from .parser import load_board
from .render import select_ids

KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
INDEX_CSP = "default-src 'none'; style-src 'unsafe-inline'"
MIN_POLL_INTERVAL = 0.1
DEFAULT_POLL_INTERVAL = 1.5
DEFAULT_KEEPALIVE_INTERVAL = 15.0
MAX_FILTER_CACHE_PER_BOARD = 64

_WATCHED_SUBDIRS = ("tasks", "completed", "archive/tasks")
_WATCHED_EXTS = (".md", ".yml", ".yaml")
_CONFIG_EXTS = (".yml", ".yaml")


def validate_board_key(key: str) -> str:
    """Validate a board key against ^[a-z0-9][a-z0-9_-]*$."""
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        raise ValueError(
            f"invalid board key {key!r}: must match {KEY_RE.pattern}"
        )
    return key


def normalize_base_path(raw: str | None) -> str:
    """Normalize an optional URL prefix: '' or '/prefix' with no trailing slash."""
    if raw is None:
        return ""
    text = raw.strip()
    if not text or text == "/":
        return ""
    if any(ch in text for ch in ("?", "#", "\\")) or any(ch.isspace() for ch in text):
        raise ValueError(f"invalid base path {raw!r}")
    stripped = text.strip("/")
    segments = stripped.split("/")
    for seg in segments:
        if not seg or seg in (".", ".."):
            raise ValueError(f"invalid base path {raw!r}")
    return "/" + "/".join(segments)


def parse_board_spec(spec: str) -> tuple[str, Path]:
    """Parse a --board KEY=PATH argument and validate both key and directory."""
    if "=" not in spec:
        raise ValueError(f"invalid --board {spec!r}: expected KEY=PATH")
    key, raw_path = spec.split("=", 1)
    validate_board_key(key)
    if not raw_path.strip():
        raise ValueError(f"invalid --board {spec!r}: empty path")
    resolved = Path(raw_path).expanduser().resolve()
    if not resolved.is_dir():
        raise ValueError(f"board directory not found for {key!r}: {resolved}")
    return key, resolved


def derive_board_key(path: Path) -> str:
    """Derive a valid board key from a positional board directory path."""
    resolved = path.expanduser().resolve()
    raw = resolved.parent.name if resolved.name.lower() == "backlog" and resolved.parent.name else resolved.name
    cleaned = re.sub(r"[^a-z0-9_-]+", "-", raw.lower())
    cleaned = re.sub(r"^[^a-z0-9]+", "", cleaned).rstrip("-_")
    return cleaned or "board"


def resolve_board_root(board_path: Path) -> Path:
    """Return the effective backlog root (board_path or board_path/backlog)."""
    if not (board_path / "tasks").is_dir() and not (board_path / "completed").is_dir():
        if (board_path / "backlog").is_dir():
            return board_path / "backlog"
    return board_path


def _is_board_dir(path: Path) -> bool:
    return (
        (path / "backlog" / "config.yml").is_file()
        or (path / "backlog" / "tasks").is_dir()
        or (path / "tasks").is_dir()
    )


def discover_boards(boards_dir: Path) -> dict[str, Path]:
    """Auto-discover immediate board subdirectories under boards_dir."""
    root = boards_dir.expanduser().resolve()
    if not root.is_dir():
        raise ValueError(f"boards directory not found: {root}")
    found: dict[str, Path] = {}
    try:
        entries = list(os.scandir(root))
    except OSError as exc:
        raise ValueError(f"cannot read boards directory {root}: {exc}") from exc
    for entry in entries:
        if not KEY_RE.fullmatch(entry.name):
            continue
        try:
            if not entry.is_dir(follow_symlinks=True):
                continue
            resolved = Path(entry.path).resolve()
        except OSError:
            continue
        # Reject symlinks escaping boards_dir
        if not resolved.is_relative_to(root):
            continue
        if _is_board_dir(resolved):
            found[entry.name] = resolved
    return dict(sorted(found.items()))


def read_board_name(board_root: Path, fallback: str) -> str:
    """Read project_name from config.yml / config.yaml if present, else fallback."""
    for filename in ("config.yml", "config.yaml"):
        cfg = board_root / filename
        if not cfg.is_file():
            continue
        try:
            data = yaml.safe_load(cfg.read_text(encoding="utf-8", errors="replace"))
        except (OSError, yaml.YAMLError):
            return fallback
        if isinstance(data, dict):
            name = data.get("project_name")
            if isinstance(name, str) and name.strip():
                return name.strip()
        return fallback
    return fallback


def _format_utc(mtime_ns: int | None) -> str | None:
    if mtime_ns is None:
        return None
    return (
        datetime.fromtimestamp(mtime_ns / 1_000_000_000, tz=timezone.utc)
        .isoformat()
        .replace("+00:00", "Z")
    )


def compute_board_digest(board_path: Path) -> tuple[str, str | None]:
    """Compute a fast SHA-256 digest from relative paths, sizes, and st_mtime_ns."""
    board_root = resolve_board_root(board_path)
    resolved_root = board_root.resolve()
    records: list[tuple[str, int, int]] = []

    def _scan_dir(directory: Path, prefix: str, exts: tuple[str, ...]) -> None:
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    name = entry.name
                    if not name.lower().endswith(exts):
                        continue
                    try:
                        if not entry.is_file(follow_symlinks=True):
                            continue
                        if entry.is_symlink():
                            if not Path(entry.path).resolve().is_relative_to(resolved_root):
                                continue
                        st = entry.stat(follow_symlinks=True)
                    except OSError:
                        continue
                    rel = f"{prefix}/{name}" if prefix else name
                    records.append((rel, st.st_size, st.st_mtime_ns))
        except OSError:
            return

    _scan_dir(board_root, "", _CONFIG_EXTS)
    for sub in _WATCHED_SUBDIRS:
        sub_dir = board_root / sub
        if sub_dir.is_dir():
            _scan_dir(sub_dir, sub, _WATCHED_EXTS)

    records.sort(key=lambda item: item[0])
    hasher = hashlib.sha256()
    newest_ns: int | None = None
    for rel, size, mtime_ns in records:
        hasher.update(f"{rel}\0{size}\0{mtime_ns}\n".encode("utf-8"))
        if newest_ns is None or mtime_ns > newest_ns:
            newest_ns = mtime_ns
    if newest_ns is None:
        try:
            newest_ns = board_root.stat().st_mtime_ns
        except OSError:
            newest_ns = None
    return hasher.hexdigest(), _format_utc(newest_ns)


def _compute_counts(board: Board, res: Analysis) -> dict[str, int]:
    counts = {"total": len(board.tasks), "done": 0, "ready": 0, "blocked": 0, "cycle": 0}
    for tid in board.tasks:
        state = _state(board, tid, res)
        if state in counts:
            counts[state] += 1
    return counts


def _filter_analysis(
    board: Board,
    res: Analysis,
    statuses: list[str] | None,
    root: str | None,
) -> dict[str, Any]:
    if not statuses and not root:
        return res.to_dict()
    keep = select_ids(board, statuses, root)
    layers = [[t for t in layer if t in keep] for layer in res.layers]
    cycles = [[t for t in comp if t in keep] for comp in res.cycles]
    return {
        "task_count": len(keep),
        "ready": [t for t in res.ready if t in keep],
        "blocked": {t: w for t, w in res.blocked.items() if t in keep},
        "layers": [layer for layer in layers if layer],
        "roots": [t for t in res.roots if t in keep],
        "leaves": [t for t in res.leaves if t in keep],
        "cycles": [comp for comp in cycles if comp],
        "unknown_dependencies": {t: d for t, d in res.unknown_dependencies.items() if t in keep},
        "unknown_parents": {t: p for t, p in res.unknown_parents.items() if t in keep},
        "downstream_of_cycle": [t for t in res.downstream_of_cycle if t in keep],
        "edges": {
            "dependency": [list(e) for e in res.dep_edges if e[0] in keep and e[1] in keep],
            "parent": [list(e) for e in res.parent_edges if e[0] in keep and e[1] in keep],
        },
        "problems": res.problems,
    }


@dataclass(frozen=True)
class _CachedBoard:
    key: str
    digest: str
    updated_at: str | None
    name: str
    counts: dict[str, int]
    board: Board
    analysis: Analysis


class BoardStore:
    """Thread-safe board registry with mtime-digest caching."""

    def __init__(
        self,
        explicit_boards: dict[str, Path] | None = None,
        boards_dir: Path | None = None,
        base_path: str = "",
    ) -> None:
        self.explicit_boards: dict[str, Path] = {}
        for key, path in (explicit_boards or {}).items():
            validate_board_key(key)
            resolved = Path(path).expanduser().resolve()
            if not resolved.is_dir():
                raise ValueError(f"board directory not found for {key!r}: {resolved}")
            self.explicit_boards[key] = resolved
        self.boards_dir: Path | None = None
        if boards_dir is not None:
            resolved_dir = Path(boards_dir).expanduser().resolve()
            if not resolved_dir.is_dir():
                raise ValueError(f"boards directory not found: {resolved_dir}")
            self.boards_dir = resolved_dir
        self.base_path = normalize_base_path(base_path)
        self._lock = threading.RLock()
        self._parsed: dict[str, _CachedBoard] = {}
        self._html_cache: dict[str, OrderedDict[tuple[str, tuple[str, ...], str | None], str]] = {}
        self._analysis_cache: dict[
            str, OrderedDict[tuple[str, tuple[str, ...], str | None], dict[str, Any]]
        ] = {}

    def get_board_paths(self) -> dict[str, Path]:
        paths: dict[str, Path] = {}
        if self.boards_dir is not None:
            try:
                paths.update(discover_boards(self.boards_dir))
            except ValueError:
                pass
        paths.update(self.explicit_boards)
        return dict(sorted(paths.items()))

    def get_digest(self, key: str) -> str | None:
        if not KEY_RE.fullmatch(key):
            return None
        path = self.get_board_paths().get(key)
        if path is None:
            return None
        digest, _ = compute_board_digest(path)
        return digest

    def get_all_digests(self) -> dict[str, str]:
        out: dict[str, str] = {}
        for key, path in self.get_board_paths().items():
            digest, _ = compute_board_digest(path)
            out[key] = digest
        return out

    def get_snapshot(self, key: str) -> _CachedBoard | None:
        if not KEY_RE.fullmatch(key):
            return None
        path = self.get_board_paths().get(key)
        if path is None:
            return None
        digest, updated_at = compute_board_digest(path)
        with self._lock:
            cached = self._parsed.get(key)
            if cached is not None and cached.digest == digest:
                return cached
        board = load_board(path)
        res = analyze(board)
        name = read_board_name(resolve_board_root(path), key)
        counts = _compute_counts(board, res)
        snap = _CachedBoard(
            key=key,
            digest=digest,
            updated_at=updated_at,
            name=name,
            counts=counts,
            board=board,
            analysis=res,
        )
        with self._lock:
            prev = self._parsed.get(key)
            if prev is not None and prev.digest != digest:
                self._html_cache.pop(key, None)
                self._analysis_cache.pop(key, None)
            self._parsed[key] = snap
        return snap

    def list_boards(self) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for key in self.get_board_paths():
            snap = self.get_snapshot(key)
            if snap is None:
                continue
            items.append(
                {
                    "key": key,
                    "name": snap.name,
                    "counts": dict(snap.counts),
                    "digest": snap.digest,
                    "updatedAt": snap.updated_at,
                    "htmlUrl": f"{self.base_path}/boards/{key}",
                    "analysisUrl": f"{self.base_path}/api/boards/{key}/analysis",
                }
            )
        return items

    @staticmethod
    def _filter_key(
        digest: str, statuses: list[str] | None, root: str | None
    ) -> tuple[str, tuple[str, ...], str | None]:
        st = tuple(s.strip().lower() for s in (statuses or []) if s.strip())
        rt = root.strip().upper() if root and root.strip() else None
        return (digest, st, rt)

    def get_analysis(
        self, key: str, statuses: list[str] | None = None, root: str | None = None
    ) -> dict[str, Any] | None:
        snap = self.get_snapshot(key)
        if snap is None:
            return None
        cache_key = self._filter_key(snap.digest, statuses, root)
        with self._lock:
            bucket = self._analysis_cache.get(key)
            if bucket is not None and cache_key in bucket:
                bucket.move_to_end(cache_key)
                return bucket[cache_key]
        payload = _filter_analysis(snap.board, snap.analysis, statuses, root)
        payload["key"] = key
        payload["digest"] = snap.digest
        payload["updatedAt"] = snap.updated_at
        with self._lock:
            bucket = self._analysis_cache.setdefault(key, OrderedDict())
            bucket[cache_key] = payload
            bucket.move_to_end(cache_key)
            while len(bucket) > MAX_FILTER_CACHE_PER_BOARD:
                bucket.popitem(last=False)
        return payload

    def get_html(
        self, key: str, statuses: list[str] | None = None, root: str | None = None
    ) -> str | None:
        snap = self.get_snapshot(key)
        if snap is None:
            return None
        cache_key = self._filter_key(snap.digest, statuses, root)
        with self._lock:
            bucket = self._html_cache.get(key)
            if bucket is not None and cache_key in bucket:
                bucket.move_to_end(cache_key)
                return bucket[cache_key]
        page = to_html(
            snap.board,
            statuses,
            root,
            live_reload={
                "eventsUrl": f"{self.base_path}/events?board={key}",
                "board": key,
                "digest": snap.digest,
            },
            title=snap.name,
            index_url=f"{self.base_path}/",
        )
        with self._lock:
            bucket = self._html_cache.setdefault(key, OrderedDict())
            bucket[cache_key] = page
            bucket.move_to_end(cache_key)
            while len(bucket) > MAX_FILTER_CACHE_PER_BOARD:
                bucket.popitem(last=False)
        return page


def render_index_html(boards: list[dict[str, Any]]) -> str:
    """Render a minimal, self-contained HTML board index."""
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
        body = "<ul>\n" + "\n".join(rows) + "\n</ul>"
    else:
        body = '<p class="empty">No boards configured or discovered.</p>'
    return (
        "<!doctype html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="utf-8">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{INDEX_CSP}">\n'
        "<title>Backlog roadmaps</title>\n"
        "<style>\n"
        ":root{--bg:#f6f7f9;--fg:#1b1f24;--muted:#57606a;--card:#fff;--border:#d0d7de;--link:#1565c0}\n"
        "@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#9da7b3;--card:#161b22;--border:#30363d;--link:#58a6ff}}\n"
        "body{margin:0;padding:24px;background:var(--bg);color:var(--fg);font:14px/1.5 system-ui,sans-serif;max-width:760px}\n"
        "h1{font-size:18px;margin:0 0 16px}\n"
        "ul{list-style:none;padding:0;margin:0;display:grid;gap:10px}\n"
        "li{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:12px 14px}\n"
        ".title a{color:var(--link);font-weight:600;text-decoration:none}\n"
        ".title a:hover{text-decoration:underline}\n"
        ".key{color:var(--muted);font-size:12px;margin-left:6px}\n"
        ".meta{color:var(--muted);font-size:12px;margin-top:4px}\n"
        ".meta a{color:var(--muted)}\n"
        ".empty{color:var(--muted)}\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        "<h1>Backlog roadmaps</h1>\n"
        f"{body}\n"
        "</body>\n"
        "</html>\n"
    )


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

    def _strip_base_path(self, raw_path: str) -> str | None:
        base = self.server.store.base_path
        if not base:
            return raw_path or "/"
        if raw_path == base:
            return "/"
        if raw_path.startswith(base + "/"):
            return raw_path[len(base) :]
        return None

    def _handle_read(self, *, head_only: bool) -> None:
        parsed = urlsplit(self.path)
        raw_path = parsed.path or "/"
        if _has_traversal(raw_path):
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"}, head_only=head_only)
            return

        rel_path = self._strip_base_path(raw_path)
        if rel_path is None or "//" in rel_path:
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "not found"}, head_only=head_only)
            return

        query = parse_qs(parsed.query, keep_blank_values=False)

        if rel_path == "/healthz":
            self._send_text(HTTPStatus.OK, "ok\n", head_only=head_only)
            return

        if rel_path == "/":
            boards = self.server.store.list_boards()
            self._send_html(
                HTTPStatus.OK,
                render_index_html(boards),
                csp=INDEX_CSP,
                head_only=head_only,
            )
            return

        if rel_path == "/api/boards":
            boards = self.server.store.list_boards()
            self._send_json(HTTPStatus.OK, {"boards": boards}, head_only=head_only)
            return

        if rel_path == "/events":
            raw_query = parse_qs(parsed.query, keep_blank_values=True)
            self._handle_events(raw_query, head_only=head_only)
            return

        segments = [s for s in rel_path.split("/") if s]

        if len(segments) == 2 and segments[0] == "boards":
            key = _decode_key_segment(segments[1])
            if key is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only
                )
                return
            statuses = [s.strip() for s in query.get("status", []) if s.strip()] or None
            roots = [r.strip() for r in query.get("root", []) if r.strip()]
            root = roots[-1] if roots else None
            try:
                page = self.server.store.get_html(key, statuses, root)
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
            self._send_html(HTTPStatus.OK, page, csp=LIVE_CSP, head_only=head_only)
            return

        if len(segments) == 4 and segments[0] == "api" and segments[1] == "boards" and segments[3] == "analysis":
            key = _decode_key_segment(segments[2])
            if key is None:
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only
                )
                return
            statuses = [s.strip() for s in query.get("status", []) if s.strip()] or None
            roots = [r.strip() for r in query.get("root", []) if r.strip()]
            root = roots[-1] if roots else None
            try:
                data = self.server.store.get_analysis(key, statuses, root)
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
        board_filter: str | None = None
        if "board" in query:
            raw_board = query["board"][-1]
            if not KEY_RE.fullmatch(raw_board) or raw_board not in store.get_board_paths():
                self._send_json(
                    HTTPStatus.NOT_FOUND, {"error": "board not found"}, head_only=head_only
                )
                return
            board_filter = raw_board

        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Accel-Buffering", "no")
        self.send_header("Connection", "close")
        self.end_headers()
        if head_only:
            return

        if board_filter is not None:
            digest = store.get_digest(board_filter)
            if digest is None:
                return
            last_digests: dict[str, str] = {board_filter: digest}
            ready_payload = {"board": board_filter, "digest": digest}
        else:
            last_digests = store.get_all_digests()
            ready_payload = {"boards": dict(last_digests)}

        ready_msg = (
            f"event: ready\ndata: {json.dumps(ready_payload, ensure_ascii=False)}\n\n"
        ).encode("utf-8")
        if not self._send_sse_chunk(ready_msg):
            return

        last_write = time.monotonic()
        poll = self.server.poll_interval
        keepalive = self.server.keepalive_interval

        while not self.server.stop_event.wait(timeout=poll):
            sent = False
            if board_filter is not None:
                cur = store.get_digest(board_filter)
                if cur is None:
                    break
                if cur != last_digests.get(board_filter):
                    last_digests[board_filter] = cur
                    ev = (
                        "event: changed\ndata: "
                        + json.dumps({"board": board_filter, "digest": cur}, ensure_ascii=False)
                        + "\n\n"
                    ).encode("utf-8")
                    if not self._send_sse_chunk(ev):
                        return
                    sent = True
            else:
                current = store.get_all_digests()
                for key, cur in current.items():
                    if last_digests.get(key) != cur:
                        last_digests[key] = cur
                        ev = (
                            "event: changed\ndata: "
                            + json.dumps({"board": key, "digest": cur}, ensure_ascii=False)
                            + "\n\n"
                        ).encode("utf-8")
                        if not self._send_sse_chunk(ev):
                            return
                        sent = True
                for gone in list(last_digests):
                    if gone not in current:
                        last_digests.pop(gone, None)

            now = time.monotonic()
            if sent:
                last_write = now
            elif now - last_write >= keepalive:
                if not self._send_sse_chunk(b": keepalive\n\n"):
                    return
                last_write = now


def create_server(
    *,
    boards: dict[str, Path] | None = None,
    boards_dir: Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8080,
    poll_interval: float = DEFAULT_POLL_INTERVAL,
    base_path: str = "",
    keepalive_interval: float = DEFAULT_KEEPALIVE_INTERVAL,
    quiet: bool = False,
) -> RoadmapHTTPServer:
    """Create a configured, read-only RoadmapHTTPServer."""
    if not (0 <= port <= 65535):
        raise ValueError(f"port must be between 0 and 65535, got {port}")
    if not math.isfinite(poll_interval) or poll_interval < MIN_POLL_INTERVAL:
        raise ValueError(f"poll-interval must be >= {MIN_POLL_INTERVAL}, got {poll_interval}")
    store = BoardStore(explicit_boards=boards, boards_dir=boards_dir, base_path=base_path)
    return RoadmapHTTPServer(
        (host, port),
        store,
        poll_interval=poll_interval,
        keepalive_interval=keepalive_interval,
        quiet=quiet,
    )


def build_store_from_args(args: Any) -> tuple[BoardStore, str, int, float]:
    """Validate CLI args for `serve` and build a BoardStore."""
    raw_boards = getattr(args, "board", None) or []
    raw_boards_dir = getattr(args, "boards_dir", None)
    positional = getattr(args, "board_dir", None)

    if not raw_boards and not raw_boards_dir and not positional:
        raise ValueError("at least one of --board, --boards-dir, or board_dir is required")

    if not (0 <= args.port <= 65535):
        raise ValueError(f"port must be between 0 and 65535, got {args.port}")
    if not math.isfinite(args.poll_interval) or args.poll_interval < MIN_POLL_INTERVAL:
        raise ValueError(
            f"poll-interval must be >= {MIN_POLL_INTERVAL}, got {args.poll_interval}"
        )

    base_path = normalize_base_path(args.base_path)
    boards_dir_path = Path(raw_boards_dir).expanduser().resolve() if raw_boards_dir else None
    if boards_dir_path is not None and not boards_dir_path.is_dir():
        raise ValueError(f"boards directory not found: {boards_dir_path}")

    explicit: dict[str, Path] = {}
    if positional:
        pos_path = Path(positional).expanduser().resolve()
        if not pos_path.is_dir():
            raise ValueError(f"board directory not found: {pos_path}")
        explicit[derive_board_key(pos_path)] = pos_path

    for spec in raw_boards:
        key, path = parse_board_spec(spec)
        explicit[key] = path

    store = BoardStore(
        explicit_boards=explicit,
        boards_dir=boards_dir_path,
        base_path=base_path,
    )
    return store, args.host, args.port, args.poll_interval


def run_serve(args: Any) -> int:
    """Entry point for `backlog-roadmap serve`."""
    try:
        store, host, port, poll_interval = build_store_from_args(args)
        server = RoadmapHTTPServer(
            (host, port),
            store,
            poll_interval=poll_interval,
        )
    except (ValueError, OSError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2

    actual_host, actual_port = server.server_address[:2]
    count = len(store.get_board_paths())
    prefix = store.base_path
    print(
        f"Serving {count} board(s) on http://{actual_host}:{actual_port}{prefix}/",
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.stop_event.set()
        server.server_close()
    return 0
