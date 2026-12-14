"""Poll board digests and send Server-Sent Events to connected clients."""

from __future__ import annotations

import json
import time
from collections.abc import Callable
from threading import Event

MIN_POLL_INTERVAL = 0.1
DEFAULT_POLL_INTERVAL = 1.5
DEFAULT_KEEPALIVE_INTERVAL = 15.0


def _event(name: str, payload: dict) -> bytes:
    return f"event: {name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n".encode("utf-8")


def stream_events(
    initial: dict[str, str],
    read_digests: Callable[[], dict[str, str]],
    send: Callable[[bytes], bool],
    stop: Event,
    *,
    board: str | None,
    poll_interval: float,
    keepalive_interval: float,
) -> None:
    """Stream ready, changed (including additions), and removed with the last digest."""
    ready = {"boards": initial} if board is None else {"board": board, "digest": initial[board]}
    if not send(_event("ready", ready)):
        return
    last_write = time.monotonic()
    previous = initial
    while not stop.wait(timeout=poll_interval):
        current = read_digests()
        for key in sorted(previous.keys() - current.keys()):
            if not send(_event("removed", {"board": key, "digest": previous[key]})):
                return
            last_write = time.monotonic()
        for key, digest in current.items():
            if previous.get(key) != digest:
                if not send(_event("changed", {"board": key, "digest": digest})):
                    return
                last_write = time.monotonic()
        previous = current
        if time.monotonic() - last_write >= keepalive_interval:
            if not send(b": keepalive\n\n"):
                return
            last_write = time.monotonic()
