"""Find configured and auto-discovered boards."""

from __future__ import annotations

import os
import re
from pathlib import Path

import yaml

KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")


def validate_board_key(key: str) -> str:
    """Validate a board key against ^[a-z0-9][a-z0-9_-]*$."""
    if not isinstance(key, str) or not KEY_RE.fullmatch(key):
        raise ValueError(
            f"invalid board key {key!r}: must match {KEY_RE.pattern}"
        )
    return key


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


def resolve_board_paths(explicit: dict[str, Path], boards_dir: Path | None) -> dict[str, Path]:
    """Resolve the current board list, with configured keys taking precedence."""
    discovered: dict[str, Path] = {}
    if boards_dir is not None:
        try:
            discovered = discover_boards(boards_dir)
        except ValueError:
            pass
    for key, path in explicit.items():
        if path.is_dir():
            discovered[key] = path
        else:
            discovered.pop(key, None)
    return dict(sorted(discovered.items()))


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
