# backlog-roadmap

Read-only roadmap and dependency views over a [Backlog.md](https://github.com/MrLesk/Backlog.md) board. It parses task files and tells you what is ready, what is blocked and why, and in which order work can run. It never writes to the board.

## Quickstart

```bash
uv tool install git+https://github.com/smota/backlog-roadmap
backlog-roadmap analyze path/to/backlog          # text report
backlog-roadmap analyze path/to/backlog --json   # machine-readable
backlog-roadmap mermaid path/to/backlog --status "To Do" --root TASK-12
backlog-roadmap html path/to/backlog -o roadmap.html   # open in a browser
backlog-roadmap serve --board demo=path/to/backlog     # live-reloading HTTP server
```

`path/to/backlog` is the Backlog.md directory that holds `tasks/`. Tasks in `completed/` and `archive/tasks/` are loaded and flagged.

## What it reports

- Ready: not done, and every dependency is done.
- Blocked: not done, with the IDs that block it. An unknown dependency ID blocks too.
- Layers: topological levels. Layer 0 has no dependencies.
- Roots and leaves: nothing upstream, nothing downstream.
- Cycles and unknown IDs: reported, never silently dropped. `analyze` exits 1 on a cycle.
- Malformed files: listed with the reason. The run continues.

Dependency edges and parent/subtask edges stay separate. A parent task is not blocked by its subtasks; only `dependencies` block. Tasks in `completed/` or `archive/` count as done. Tasks that depend on a cycle are listed as blocked by the cycle and left out of the layers. Dependencies must be full task IDs (`TASK-3`); bare numbers are not expanded.

Exit codes of `analyze`: 0 clean, 1 cycle found, 2 problems (malformed files, duplicates). `board_dir` may be the project root; a `backlog/` subdirectory is detected. Mermaid draws dependencies as solid arrows and parent links as dashed arrows.

## HTML card graph

`backlog-roadmap html <board-dir> [-o FILE] [--status S ...] [--root ID]` writes one self-contained HTML file. It needs no network, no build step and no library: open it in any modern browser, offline.

- One card per task: ID, title, status, priority, labels. The border color shows the state: done, ready, blocked, or in or after a cycle. The state also shows in the card tooltip.
- Dependencies are solid arrows (dependency to dependent). Parent links are dashed.
- Layers run left to right, taken from the analysis. Tasks outside the layers (cycles and what depends on them) sit in a last column.
- Click a card to highlight everything upstream and downstream of it; click the background to clear. Drag to pan, scroll to zoom.
- The header shows counts and a legend. Light and dark themes follow the system setting.
- `--status` and `--root` filter like `mermaid`. States are computed on the full board, so a filtered card keeps its real state.

The analysis is embedded as JSON in the page. Task text is untrusted: it is escaped in the JSON block and drawn with `textContent`, and a Content-Security-Policy blocks network access and external scripts. It is drawn with plain SVG, not React Flow or ELK, to keep the file dependency-free.

## Read-only HTTP server

`backlog-roadmap serve` serves live roadmap views and JSON analysis over one or more local boards with zero extra dependencies. It watches file modification times and notifies open tabs over Server-Sent Events (SSE) when task or config files change. It never writes to any board directory.

```bash
backlog-roadmap serve path/to/backlog
backlog-roadmap serve --board api=path/to/api --board web=path/to/web
backlog-roadmap serve --boards-dir path/to/projects --host 127.0.0.1 --port 8080
backlog-roadmap serve --boards-dir path/to/projects --base-path /roadmaps
```

Flags:

- `--board KEY=PATH` (repeatable): mount a board under `KEY` (must match `^[a-z0-9][a-z0-9_-]*$`). Overrides auto-discovered entries with the same key.
- `--boards-dir PATH`: auto-discover immediate subdirectories containing `backlog/config.yml`, `backlog/tasks/`, or `tasks/`.
- `--host` (default `127.0.0.1`) and `--port` (default `8080`; `0` picks an ephemeral port).
- `--poll-interval` (default `1.5` seconds, minimum `0.1`): interval for checking board file mtime digests.
- `--base-path`: optional URL prefix for reverse-proxy mounts (for example `/roadmaps`); generated links include the prefix, and incoming requests are accepted both with the prefix and with the prefix stripped by a proxy.

Endpoints (`GET` and `HEAD` only; all other methods return `405`):

- `/` — HTML index listing available boards and task counts.
- `/boards/<key>` — SVG card graph (supports repeatable `?status=` and `?root=`) with same-origin SSE live reload.
- `/api/boards` — JSON list of boards with display name (from `config.yml` `project_name`), counts, digest, `updatedAt`, and relative URLs.
- `/api/boards/<key>/analysis` — JSON analysis (same shape as `analyze --json`, plus `key`, `digest`, `updatedAt`; supports `?status=` and `?root=`).
- `/events` (optional `?board=<key>`) — SSE stream emitting `ready`, `changed`, and periodic keepalive comments.
- `/healthz` — `200 text/plain` (`ok`).

Parsed analyses and rendered HTML are cached per board digest and filter set and automatically invalidated when files change. Static `backlog-roadmap html` remains strictly offline with no `EventSource` or `connect-src`.

## Example

Output of `backlog-roadmap mermaid tests/fixtures/sample/backlog` (a synthetic board):

```mermaid
flowchart TD
  t1["DEMO-1: Plan launch<br/>In Progress"]:::inprogress
  t2["DEMO-1.1: Draft scope<br/>Done"]:::done
  t3["DEMO-1.2: Build core<br/>To Do"]:::todo
  t4["DEMO-2: Write docs<br/>To Do"]:::todo
  t5["DEMO-3: Ship release<br/>To Do"]:::todo
  t6["DEMO-4: Orphan task<br/>To Do"]:::todo
  t0["DEMO-0: Kickoff<br/>Done [completed]"]:::done
  t2 --> t3
  t0 --> t3
  t3 --> t4
  t4 --> t5
  t3 --> t5
  t1 -.-> t2
  t1 -.-> t3
  classDef done fill:#d4edda,stroke:#2e7d32,color:#000
  classDef inprogress fill:#cfe2ff,stroke:#1565c0,color:#000
  classDef todo fill:#fff3cd,stroke:#b8860b,color:#000
  classDef blocked fill:#f8d7da,stroke:#c62828,color:#000
  classDef other fill:#e9ecef,stroke:#555,color:#000
  classDef other fill:#e9ecef,stroke:#555,color:#000
```

Summary: DEMO-1.2 gates DEMO-2 and DEMO-3; DEMO-0 is done and comes from `completed/`.

## Agent skill

`skills/roadmap-planning/` is an [Agent Skills](https://agentskills.io) folder. It teaches an agent to run `analyze`, fix cycles and unknown dependencies, and propose a Now/Next/Later plan, with optional RICE scoring when tasks carry `reach`, `impact`, `confidence` and `effort`. It is read-only.

Install: copy the folder into your agent's skills directory (for example `~/.claude/skills/` or `~/.agents/skills/`) so that `roadmap-planning/SKILL.md` sits directly under it. The skill needs `backlog-roadmap` on PATH.

## Status

First release: `v0.1.0`. Read-only by design; edits go through Backlog.md.

## License

MIT. See `LICENSE`.
