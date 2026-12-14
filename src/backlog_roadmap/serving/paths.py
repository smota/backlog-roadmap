"""URL prefix normalization shared by routing and the board store."""

from __future__ import annotations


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
