"""Cache board snapshots and their filtered views."""

from __future__ import annotations

import hashlib
import os
import threading
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..analysis import Analysis, analyze
from ..html import Page, render_board_page
from ..model import Board
from ..parser import load_board
from ..presentation import BoardPayload, BodyMode, build_board_payload, summary_counts
from ..render import select_ids
from .discovery import KEY_RE, read_board_name, resolve_board_paths, resolve_board_root, validate_board_key
from .paths import normalize_base_path

MAX_FILTER_CACHE_PER_BOARD = 64

_WATCHED_SUBDIRS = ("tasks", "completed", "archive/tasks")
_WATCHED_EXTS = (".md", ".yml", ".yaml")
_CONFIG_EXTS = (".yml", ".yaml")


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
    path: Path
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
        *,
        no_body: bool = False,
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
        self._no_body = no_body
        self._lock = threading.RLock()
        self._parsed: dict[str, _CachedBoard] = {}
        self._html_cache: dict[str, OrderedDict[tuple[str, tuple[str, ...], str | None], Page]] = {}
        self._analysis_cache: dict[
            str, OrderedDict[tuple[str, tuple[str, ...], str | None], dict[str, Any]]
        ] = {}

    def get_board_paths(self) -> dict[str, Path]:
        with self._lock:
            paths = resolve_board_paths(self.explicit_boards, self.boards_dir)
            for key in self._parsed.keys() - paths.keys():
                self._parsed.pop(key, None)
                self._html_cache.pop(key, None)
                self._analysis_cache.pop(key, None)
            return paths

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
        with self._lock:
            path = self.get_board_paths().get(key)
            if path is None:
                return None
            digest, updated_at = compute_board_digest(path)
            cached = self._parsed.get(key)
            if cached is not None and cached.path == path and cached.digest == digest:
                return cached
            board = load_board(path)
            res = analyze(board)
            snap = _CachedBoard(
                key=key,
                path=path,
                digest=digest,
                updated_at=updated_at,
                name=read_board_name(resolve_board_root(path), key),
                counts=dict(summary_counts(board, res)),
                board=board,
                analysis=res,
            )
            self._html_cache.pop(key, None)
            self._analysis_cache.pop(key, None)
            self._parsed[key] = snap
            return snap

    @property
    def body_mode(self) -> BodyMode:
        return "none" if self._no_body else "lazy"

    def _board_payload(
        self, snap: _CachedBoard, statuses: list[str] | None, root: str | None
    ) -> BoardPayload:
        return build_board_payload(snap.board, snap.analysis, statuses, root, body_mode=self.body_mode)

    def get_board_data(
        self, key: str, statuses: list[str] | None = None, root: str | None = None
    ) -> dict[str, Any] | None:
        """Return the versioned graph payload under the same filters as the HTML view."""
        snap = self.get_snapshot(key)
        if snap is None:
            return None
        return {"name": snap.name, "digest": snap.digest, "payload": self._board_payload(snap, statuses, root)}

    def get_task_body(self, key: str, task_id: str) -> dict[str, Any] | None:
        """Return an exact board revision with the task's Markdown or null under --no-body."""
        snap = self.get_snapshot(key)
        if snap is None:
            return None
        task = snap.board.tasks.get(task_id.strip().upper())
        if task is None:
            return None
        if self._no_body:
            return {"id": task.id, "body": None, "body_mode": "none", "digest": snap.digest}
        return {"id": task.id, "body": task.body, "digest": snap.digest}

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
            if self._parsed.get(key) is snap and bucket is not None and cache_key in bucket:
                bucket.move_to_end(cache_key)
                return bucket[cache_key]
        payload = _filter_analysis(snap.board, snap.analysis, statuses, root)
        payload["key"] = key
        payload["digest"] = snap.digest
        payload["updatedAt"] = snap.updated_at
        with self._lock:
            if self._parsed.get(key) is not snap:
                return payload
            bucket = self._analysis_cache.setdefault(key, OrderedDict())
            bucket[cache_key] = payload
            bucket.move_to_end(cache_key)
            while len(bucket) > MAX_FILTER_CACHE_PER_BOARD:
                bucket.popitem(last=False)
        return payload

    def get_html(
        self, key: str, statuses: list[str] | None = None, root: str | None = None
    ) -> Page | None:
        snap = self.get_snapshot(key)
        if snap is None:
            return None
        cache_key = self._filter_key(snap.digest, statuses, root)
        with self._lock:
            bucket = self._html_cache.get(key)
            if self._parsed.get(key) is snap and bucket is not None and cache_key in bucket:
                bucket.move_to_end(cache_key)
                return bucket[cache_key]
        data = self._board_payload(snap, statuses, root)
        data["live_reload"] = {
            "eventsUrl": f"{self.base_path}/events?board={key}",
            "board": key,
            "digest": snap.digest,
        }
        page = render_board_page(
            data,
            live=True,
            title=snap.name,
            index_url=f"{self.base_path}/",
        )
        with self._lock:
            if self._parsed.get(key) is not snap:
                return page
            bucket = self._html_cache.setdefault(key, OrderedDict())
            bucket[cache_key] = page
            bucket.move_to_end(cache_key)
            while len(bucket) > MAX_FILTER_CACHE_PER_BOARD:
                bucket.popitem(last=False)
        return page
