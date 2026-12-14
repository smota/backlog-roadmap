(function () {
  /** @type {BoardPayload} */
  var data = JSON.parse(document.getElementById("roadmap-data").textContent);
  var NS = "http://www.w3.org/2000/svg";
  var W = 230, H = 84, GX = 70, GY = 22;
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
  var view = {x: 20, y: 20, k: 1};
  function apply() { root.setAttribute("transform", "translate(" + view.x + " " + view.y + ") scale(" + view.k + ")"); }
  var wrap = document.getElementById("wrap");
  var fitted = false, selected = null;
  var clearSelection = function () {};
  svg.addEventListener("click", function () { clearSelection(); });

  function render(data, message) {
    var tasks = data ? data.tasks : [];
    var byId = Object.create(null);
    tasks.forEach(function (t) { byId[t.id] = t; });
    var labels = {done: "done", ready: "ready", blocked: "blocked", cycle: "cycle", other: "other"};
    var c = document.getElementById("counts");
    c.replaceChildren();
    var focused = svg.contains(document.activeElement);
    root.replaceChildren();
    if (!data || !tasks.length) {
      selected = null;
      clearSelection = function () {};
      var empty = document.createElement("div");
      empty.id = "empty";
      empty.textContent = message || (data ? "No tasks match the filters." : "This board is no longer available.");
      wrap.replaceChildren(empty);
    }
    if (!data) return;
    var sm = data.summary;
    [["total", sm.total], ["ready", sm.ready], ["blocked", sm.blocked],
     ["done", sm.done], ["cycle", sm.cycle]].forEach(function (p) {
      var s = document.createElement("span");
      s.textContent = p[0] + " " + p[1] + "  ";
      c.appendChild(s);
    });
    if (data.problems && data.problems.length) {
      var pr = document.createElement("span");
      pr.textContent = "problems " + data.problems.length;
      c.appendChild(pr);
    }
    if (!tasks.length) return;

    // columns: precomputed layers, then one extra column for tasks outside the layers (cycles)
    var cols = data.layers.map(function (l) { return l.slice(); });
    var placed = Object.create(null);
    cols.forEach(function (l) { l.forEach(function (id) { placed[id] = true; }); });
    var rest = tasks.map(function (t) { return t.id; }).filter(function (id) { return !placed[id]; });
    if (rest.length) cols.push(rest);

    var preds = Object.create(null), succs = Object.create(null);
    tasks.forEach(function (t) { preds[t.id] = []; succs[t.id] = []; });
    data.edges.dependency.forEach(function (e) {
      preds[e[1]].push(e[0]); succs[e[0]].push(e[1]);
    });
    // order within a layer: barycenter of predecessors, a few sweeps
    var row = Object.create(null);
    function setRows() { cols.forEach(function (l) { l.forEach(function (id, i) { row[id] = i; }); }); }
    setRows();
    for (var sweep = 0; sweep < 4; sweep++) {
      cols.forEach(function (l) {
        var bc = Object.create(null);
        l.forEach(function (id) {
          var ps = preds[id].filter(function (p) { return row[p] !== undefined; });
          bc[id] = ps.length ? ps.reduce(function (a, p) { return a + row[p]; }, 0) / ps.length : row[id];
        });
        l.sort(function (a, b) { return bc[a] - bc[b] || (row[a] - row[b]); });
        l.forEach(function (id, i) { row[id] = i; });
      });
    }
    var pos = Object.create(null);
    cols.forEach(function (l, ci) {
      l.forEach(function (id, ri) { pos[id] = {x: ci * (W + GX), y: ri * (H + GY)}; });
    });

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

    var cardEls = Object.create(null);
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
      g.addEventListener("click", function (ev) { ev.stopPropagation(); select(selected === t.id ? null : t.id); });
      g.addEventListener("keydown", function (ev) { if (ev.key === "Enter") select(selected === t.id ? null : t.id); });
      cardEls[t.id] = g;
    });

    function walk(start, adj) {
      var seen = Object.create(null), todo = [start];
      while (todo.length) {
        var n = todo.pop();
        (adj[n] || []).forEach(function (m) { if (!seen[m]) { seen[m] = true; todo.push(m); } });
      }
      return seen;
    }
    function select(id) {
      selected = id;
      var keep = null;
      if (id) {
        keep = Object.create(null); keep[id] = true;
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
    clearSelection = function () { select(null); };
    select(byId[selected] ? selected : null);

    if (svg.parentNode !== wrap) wrap.replaceChildren(svg);
    if (!fitted) {
      var maxX = cols.length * (W + GX), maxY = Math.max.apply(null, cols.map(function (l) { return l.length; })) * (H + GY);
      var r0 = wrap.getBoundingClientRect();
      view.k = Math.min(1, (r0.width - 40) / maxX, (r0.height - 40) / maxY);
      if (!(view.k > 0.05)) view.k = 0.05;
      fitted = true;
    }
    apply();
    if (focused && selected !== null) cardEls[selected].focus();
  }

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
  render(data);
  if (typeof roadmapLive === "function") roadmapLive(data, render);
})();
