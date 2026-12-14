"""Public entry points for the read-only roadmap server."""

from __future__ import annotations

import math
import sys
from pathlib import Path
from typing import Any

from .serving.discovery import (
    KEY_RE,
    derive_board_key,
    discover_boards,
    parse_board_spec,
    read_board_name,
    resolve_board_root,
    validate_board_key,
)
from .serving.events import DEFAULT_KEEPALIVE_INTERVAL, DEFAULT_POLL_INTERVAL, MIN_POLL_INTERVAL
from .serving.paths import normalize_base_path
from .serving.routes import RoadmapHTTPServer, RoadmapRequestHandler, render_board_index, render_index_html
from .serving.store import MAX_FILTER_CACHE_PER_BOARD, BoardStore, compute_board_digest

__all__ = [
    "BoardStore",
    "DEFAULT_KEEPALIVE_INTERVAL",
    "DEFAULT_POLL_INTERVAL",
    "KEY_RE",
    "MAX_FILTER_CACHE_PER_BOARD",
    "MIN_POLL_INTERVAL",
    "RoadmapHTTPServer",
    "RoadmapRequestHandler",
    "build_store_from_args",
    "compute_board_digest",
    "create_server",
    "derive_board_key",
    "discover_boards",
    "normalize_base_path",
    "parse_board_spec",
    "read_board_name",
    "render_board_index",
    "render_index_html",
    "resolve_board_root",
    "run_serve",
    "validate_board_key",
]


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
    no_body: bool = False,
) -> RoadmapHTTPServer:
    """Create a configured, read-only RoadmapHTTPServer."""
    if not (0 <= port <= 65535):
        raise ValueError(f"port must be between 0 and 65535, got {port}")
    if not math.isfinite(poll_interval) or poll_interval < MIN_POLL_INTERVAL:
        raise ValueError(f"poll-interval must be >= {MIN_POLL_INTERVAL}, got {poll_interval}")
    store = BoardStore(
        explicit_boards=boards, boards_dir=boards_dir, base_path=base_path, no_body=no_body
    )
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
        no_body=getattr(args, "no_body", False),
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
