function roadmapLive(data) {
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
  }
}
