"""Self-contained HTML card graph. No network, no build step, no dependencies."""

from __future__ import annotations

import html as html_mod
import json

from .analysis import analyze
from .model import Board
from .render import select_ids

STATIC_CSP = "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'"
LIVE_CSP = (
    "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'"
)

_LIVE_CSS = (
    ".back{color:var(--muted);text-decoration:none;font-size:13px}"
    ".back:hover{color:var(--fg);text-decoration:underline}"
    ".live-status{font-size:12px;color:var(--muted)}"
)

_LIVE_JS = r"""
  var lr = data.live_reload;
  if (lr && lr.eventsUrl && typeof EventSource === "function") {
    var cur = lr.digest || "";
    var hdr = document.querySelector("header");
    var badge = document.createElement("span");
    badge.className = "live-status";
    badge.textContent = "live";
    if (hdr) hdr.appendChild(badge);
    var es = new EventSource(lr.eventsUrl);
    es.addEventListener("ready", function (ev) {
      badge.textContent = "live";
      try {
        var msg = JSON.parse(ev.data);
        var d = msg.digest || (msg.boards && msg.boards[lr.board]);
        if (d && cur && d !== cur) { cur = d; window.location.reload(); }
      } catch (_err) {}
    });
    es.addEventListener("changed", function (ev) {
      try {
        var msg = JSON.parse(ev.data);
        if (msg.board && lr.board && msg.board !== lr.board) return;
        if (msg.digest && msg.digest !== cur) { cur = msg.digest; window.location.reload(); }
      } catch (_err) {}
    });
    es.onerror = function () { badge.textContent = "reconnecting\u2026"; };
    window.addEventListener("beforeunload", function () { es.close(); });
  }"""

_TEMPLATE = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'">
<title>Backlog roadmap</title>
<style>
:root{--bg:#f6f7f9;--fg:#1b1f24;--muted:#57606a;--card:#fff;--edge:#6e7781;--parent:#8c959f;
--done:#2e7d32;--ready:#1565c0;--blocked:#b8860b;--cycle:#c62828;--other:#6e7781;--hl:#8250df}
@media (prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--muted:#9da7b3;--card:#161b22;--edge:#8b949e;
--parent:#6e7681;--done:#56d364;--ready:#58a6ff;--blocked:#e3b341;--cycle:#ff7b72;--other:#8b949e;--hl:#d2a8ff}}
html,body{margin:0;height:100%;background:var(--bg);color:var(--fg);font:14px system-ui,sans-serif}
header{padding:8px 12px;display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center;border-bottom:1px solid var(--parent)}
h1{font-size:16px;margin:0}
.counts span,.legend span{white-space:nowrap}
.legend{margin-left:auto;display:flex;gap:12px;flex-wrap:wrap;color:var(--muted)}
.sw{display:inline-block;width:12px;height:12px;border:2px solid;border-radius:3px;vertical-align:-2px;margin-right:4px}
.sw.done{border-color:var(--done)}.sw.ready{border-color:var(--ready)}.sw.blocked{border-color:var(--blocked)}
.sw.cycle{border-color:var(--cycle)}.sw.other{border-color:var(--other)}
.ln{display:inline-block;width:22px;border-top:2px solid var(--edge);vertical-align:3px;margin-right:4px}
.ln.p{border-top-style:dashed;border-color:var(--parent)}
#wrap{height:calc(100% - 52px)}
svg{width:100%;height:100%;cursor:grab;touch-action:none}
svg.drag{cursor:grabbing}
.card rect{fill:var(--card);stroke-width:2.5}
.card.done rect{stroke:var(--done)}.card.ready rect{stroke:var(--ready)}.card.blocked rect{stroke:var(--blocked)}
.card.cycle rect{stroke:var(--cycle)}.card.other rect{stroke:var(--other)}
.card text{fill:var(--fg);font-size:12px}.card .id{font-weight:700}.card .meta{fill:var(--muted);font-size:11px}
.card{cursor:pointer}
.dim{opacity:.18}.sel rect{stroke:var(--hl)!important;stroke-width:4}
.edge{fill:none;stroke:var(--edge);stroke-width:1.5}.edge.p{stroke:var(--parent);stroke-dasharray:6 4}
.edge.hl{stroke:var(--hl);stroke-width:2.5}
marker path{fill:var(--edge)}
#empty{padding:24px;color:var(--muted)}
</style>
</head>
<body>
<header>
<h1>Backlog roadmap</h1>
<div class="counts" id="counts"></div>
<div class="legend">
<span><i class="sw done"></i>done</span><span><i class="sw ready"></i>ready</span>
<span><i class="sw blocked"></i>blocked</span><span><i class="sw cycle"></i>in or after a cycle</span>
<span><i class="sw other"></i>other</span>
<span><i class="ln"></i>dependency</span><span><i class="ln p"></i>parent</span>
</div>
</header>
<div id="wrap"></div>
<script id="roadmap-data" type="application/json">__DATA__</script>
<script>
"use strict";
(function () {
  var data = JSON.parse(document.getElementById("roadmap-data").textContent);
  var NS = "http://www.w3.org/2000/svg";
  var W = 230, H = 84, GX = 70, GY = 22;
  var tasks = data.tasks, byId = {};
  tasks.forEach(function (t) { byId[t.id] = t; });
  var labels = {done: "done", ready: "ready", blocked: "blocked", cycle: "cycle", other: "other"};

  var counts = {};
  tasks.forEach(function (t) { counts[t.state] = (counts[t.state] || 0) + 1; });
  var c = document.getElementById("counts");
  [["total", tasks.length], ["ready", counts.ready || 0], ["blocked", counts.blocked || 0],
   ["done", counts.done || 0], ["cycle", counts.cycle || 0]].forEach(function (p) {
    var s = document.createElement("span");
    s.textContent = p[0] + " " + p[1] + "  ";
    c.appendChild(s);
  });
  if (data.problems && data.problems.length) {
    var pr = document.createElement("span");
    pr.textContent = "problems " + data.problems.length;
    c.appendChild(pr);
  }
  if (!tasks.length) {
    var e = document.createElement("div");
    e.id = "empty";
    e.textContent = "No tasks match the filters.";
    document.getElementById("wrap").appendChild(e);
    return;
  }

  // columns: precomputed layers, then one extra column for tasks outside the layers (cycles)
  var cols = data.layers.map(function (l) { return l.slice(); });
  var placed = {};
  cols.forEach(function (l) { l.forEach(function (id) { placed[id] = true; }); });
  var rest = tasks.map(function (t) { return t.id; }).filter(function (id) { return !placed[id]; });
  if (rest.length) cols.push(rest);

  var preds = {}, succs = {}, up = {}, down = {};
  tasks.forEach(function (t) { preds[t.id] = []; succs[t.id] = []; up[t.id] = []; down[t.id] = []; });
  data.edges.dependency.forEach(function (e) {
    preds[e[1]].push(e[0]); succs[e[0]].push(e[1]);
  });
  // order within a layer: barycenter of predecessors, a few sweeps
  var row = {};
  function setRows() { cols.forEach(function (l) { l.forEach(function (id, i) { row[id] = i; }); }); }
  setRows();
  for (var sweep = 0; sweep < 4; sweep++) {
    cols.forEach(function (l) {
      var bc = {};
      l.forEach(function (id) {
        var ps = preds[id].filter(function (p) { return row[p] !== undefined; });
        bc[id] = ps.length ? ps.reduce(function (a, p) { return a + row[p]; }, 0) / ps.length : row[id];
      });
      l.sort(function (a, b) { return bc[a] - bc[b] || (row[a] - row[b]); });
      l.forEach(function (id, i) { row[id] = i; });
    });
  }
  var pos = {};
  cols.forEach(function (l, ci) {
    l.forEach(function (id, ri) { pos[id] = {x: ci * (W + GX), y: ri * (H + GY)}; });
  });

  function el(name, attrs, parent) {
    var n = document.createElementNS(NS, name);
    for (var k in attrs) n.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(n);
    return n;
  }
  function clip(s, n) { s = String(s); return s.length > n ? s.slice(0, n - 1) + "\u2026" : s; }

  var svg = el("svg", {role: "img", "aria-label": "Task dependency graph"});
  var defs = el("defs", {}, svg);
  var mk = el("marker", {id: "arr", viewBox: "0 0 10 10", refX: "9", refY: "5", markerWidth: "7", markerHeight: "7",
    orient: "auto-start-reverse"}, defs);
  el("path", {d: "M0 0L10 5L0 10z"}, mk);
  var root = el("g", {}, svg);
  var edgeEls = [];

  function addEdge(a, b, parent) {
    var pa = pos[a], pb = pos[b];
    if (!pa || !pb) return;
    var x1 = pa.x + W, y1 = pa.y + H / 2, x2 = pb.x, y2 = pb.y + H / 2, d;
    if (x2 > x1) {
      var m = (x1 + x2) / 2;
      d = "M" + x1 + " " + y1 + "C" + m + " " + y1 + " " + m + " " + y2 + " " + x2 + " " + y2;
    } else {  // same or backward column (parent links, cycles): loop around the cards
      var yy = Math.max(y1, y2) + H;
      d = "M" + x1 + " " + y1 + "C" + (x1 + 50) + " " + yy + " " + (x2 - 50) + " " + yy + " " + x2 + " " + y2;
    }
    var p = el("path", {d: d, "class": "edge" + (parent ? " p" : "")}, root);
    if (!parent) p.setAttribute("marker-end", "url(#arr)");
    edgeEls.push({a: a, b: b, node: p, parent: parent});
  }
  data.edges.parent.forEach(function (e) { addEdge(e[0], e[1], true); });
  data.edges.dependency.forEach(function (e) { addEdge(e[0], e[1], false); });

  var cardEls = {};
  tasks.forEach(function (t) {
    var p = pos[t.id];
    var g = el("g", {"class": "card " + t.state, transform: "translate(" + p.x + " " + p.y + ")", tabindex: "0"}, root);
    el("rect", {width: W, height: H, rx: 8}, g);
    var tip = el("title", {}, g);
    tip.textContent = t.id + ": " + t.title + "\n" + (t.status || "no status") + " (" + labels[t.state] + ")";
    function line(txt, y, cls) {
      var x = el("text", {x: 10, y: y, "class": cls || ""}, g);
      x.textContent = txt;
    }
    line(clip(t.id, 28), 20, "id");
    line(clip(t.title || "(untitled)", 34), 40);
    line(clip((t.status || "no status") + (t.priority ? " \u00b7 " + t.priority : "") +
      (t.source !== "tasks" ? " \u00b7 " + t.source : ""), 36), 58, "meta");
    if (t.labels.length) line(clip(t.labels.join(", "), 36), 74, "meta");
    g.addEventListener("click", function (ev) { ev.stopPropagation(); select(t.id); });
    g.addEventListener("keydown", function (ev) { if (ev.key === "Enter") select(t.id); });
    cardEls[t.id] = g;
  });

  function walk(start, adj) {
    var seen = {}, todo = [start];
    while (todo.length) {
      var n = todo.pop();
      (adj[n] || []).forEach(function (m) { if (!seen[m]) { seen[m] = true; todo.push(m); } });
    }
    return seen;
  }
  var selected = null;
  function select(id) {
    if (selected === id) id = null;
    selected = id;
    var keep = null;
    if (id) {
      keep = {}; keep[id] = true;
      [walk(id, preds), walk(id, succs)].forEach(function (s) { for (var k in s) keep[k] = true; });
    }
    tasks.forEach(function (t) {
      var g = cardEls[t.id];
      g.classList.toggle("dim", !!keep && !keep[t.id]);
      g.classList.toggle("sel", t.id === id);
    });
    edgeEls.forEach(function (e) {
      var on = !!keep && keep[e.a] && keep[e.b];
      e.node.classList.toggle("dim", !!keep && !on);
      e.node.classList.toggle("hl", !!on && !e.parent);
    });
  }
  svg.addEventListener("click", function () { select(null); });

  // pan and zoom
  var view = {x: 20, y: 20, k: 1};
  function apply() { root.setAttribute("transform", "translate(" + view.x + " " + view.y + ") scale(" + view.k + ")"); }
  var wrap = document.getElementById("wrap");
  wrap.appendChild(svg);
  var maxX = cols.length * (W + GX), maxY = Math.max.apply(null, cols.map(function (l) { return l.length; })) * (H + GY);
  var r0 = wrap.getBoundingClientRect();
  view.k = Math.min(1, (r0.width - 40) / maxX, (r0.height - 40) / maxY);
  if (!(view.k > 0.05)) view.k = 0.05;
  apply();
  svg.addEventListener("wheel", function (ev) {
    ev.preventDefault();
    var r = svg.getBoundingClientRect(), mx = ev.clientX - r.left, my = ev.clientY - r.top;
    var k = Math.min(3, Math.max(0.05, view.k * Math.exp(-ev.deltaY * 0.0015)));
    view.x = mx - (mx - view.x) * (k / view.k);
    view.y = my - (my - view.y) * (k / view.k);
    view.k = k; apply();
  }, {passive: false});
  var drag = null, moved = false;
  svg.addEventListener("pointerdown", function (ev) {
    drag = {x: ev.clientX, y: ev.clientY, vx: view.x, vy: view.y}; moved = false;
  });
  window.addEventListener("pointermove", function (ev) {
    if (!drag) return;
    var dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > 3) { moved = true; svg.classList.add("drag"); }
    view.x = drag.vx + dx; view.y = drag.vy + dy; apply();
  });
  window.addEventListener("pointerup", function () { drag = null; svg.classList.remove("drag"); });
  svg.addEventListener("click", function (ev) { if (moved) { ev.stopPropagation(); moved = false; } }, true);
})();
</script>
</body>
</html>
"""


def _state(board: Board, tid: str, res) -> str:
    if board.tasks[tid].is_done:
        return "done"
    if any(tid in c for c in res.cycles):
        return "cycle"
    if tid in res.downstream_of_cycle:
        return "cycle"
    if tid in res.blocked:
        return "blocked"
    if tid in res.ready:
        return "ready"
    return "other"


def build_payload(
    board: Board, statuses: list[str] | None = None, root: str | None = None
) -> dict:
    """Analysis plus per-task card data, limited to the tasks the filters keep."""
    keep = select_ids(board, statuses, root)
    res = analyze(board)  # state comes from the full board, never from the filtered view
    tasks = []
    for tid in sorted(keep, key=lambda t: (board.tasks[t].ordinal is None, board.tasks[t].ordinal or 0, t)):
        t = board.tasks[tid]
        tasks.append(
            {
                "id": t.id,
                "title": t.title,
                "status": t.status,
                "labels": list(t.labels),
                "priority": t.priority,
                "source": t.source,
                "state": _state(board, tid, res),
                "blocked_by": res.blocked.get(tid, []),
            }
        )
    layers = [[t for t in layer if t in keep] for layer in res.layers]
    return {
        "tasks": tasks,
        "layers": [layer for layer in layers if layer],
        "edges": {
            "dependency": [list(e) for e in res.dep_edges if e[0] in keep and e[1] in keep],
            "parent": [list(e) for e in res.parent_edges if e[0] in keep and e[1] in keep],
        },
        "cycles": res.cycles,
        "problems": res.problems,
    }


def _escape_json(data: dict) -> str:
    payload = json.dumps(data, ensure_ascii=False)
    # "<" as \u003c keeps task text from closing the script block or opening a comment
    return payload.replace("<", "\\u003c").replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")


def to_html(
    board: Board,
    statuses: list[str] | None = None,
    root: str | None = None,
    *,
    live_reload: dict[str, str] | None = None,
    title: str | None = None,
    index_url: str | None = None,
) -> str:
    data = build_payload(board, statuses, root)
    if live_reload is not None:
        data["live_reload"] = dict(live_reload)
    page = _TEMPLATE
    if live_reload is not None:
        page = page.replace(
            f'content="{STATIC_CSP}"',
            f'content="{LIVE_CSP}"',
            1,
        )
        page = page.replace("</style>", f"{_LIVE_CSS}\n</style>", 1)
        anchor = 'var data = JSON.parse(document.getElementById("roadmap-data").textContent);'
        page = page.replace(anchor, anchor + _LIVE_JS, 1)
    if title:
        esc_title = html_mod.escape(title, quote=True)
        page = page.replace(
            "<title>Backlog roadmap</title>",
            f"<title>{esc_title} \u2014 Backlog roadmap</title>",
            1,
        )
        page = page.replace(
            "<h1>Backlog roadmap</h1>",
            f"<h1>{esc_title}</h1>",
            1,
        )
    if index_url is not None:
        esc_url = html_mod.escape(index_url, quote=True)
        page = page.replace(
            "<header>\n",
            f'<header>\n<a class="back" href="{esc_url}">\u2190 Boards</a>\n',
            1,
        )
    return page.replace("__DATA__", _escape_json(data), 1)
