# backlog-roadmap

## Purpose

Read-only roadmap and dependency views over Backlog.md boards: ready, blocked, layers, cycles, Mermaid output. Public, MIT.

## Domain

Task: one Backlog.md file with front matter (`id`, `status`, `dependencies`, `parent_task_id`). Dependency edge: task needs another task done. Parent edge: subtask grouping, kept separate from dependencies. Ready: not done, all dependencies done. Blocked: not done, at least one dependency not done or unknown.

## Architecture

`src/backlog_roadmap/`: `parser.py` (board to `Task` objects, collects malformed files), `analysis.py` (graph, ready, blocked, layers, cycles), `render.py` (Mermaid), `cli.py` (`analyze`, `mermaid`). The tool never writes to a board.

## Verify

`uv run pytest -q`

## Backlog

Work is tracked on the home board in the private smota/backlogs repository.

## Release

Not yet released. Releases are tagged `vX.Y.Z` and published with `gh release` after Samuel approves.

## Security

Keep credentials and private board content out of the repo. Fixtures are synthetic. The tool reads task files only and writes nothing.
