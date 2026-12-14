function roadmapEvents(url, receive, disconnected) {
  if (typeof EventSource !== "function") return;
  var stream = new EventSource(url);
  ["ready", "changed", "removed"].forEach(function (name) {
    stream.addEventListener(name, function (event) {
      receive(name, JSON.parse(event.data));
    });
  });
  stream.onerror = disconnected;
  window.addEventListener("pagehide", function (event) {
    if (!event.persisted) stream.close();
  });
}

function roadmapRefresh(load, render, failed) {
  var running = false, queued = false;
  return async function () {
    queued = true;
    if (running) return;
    running = true;
    try {
      while (queued) {
        queued = false;
        try {
          var result = await load();
          if (!queued) render(result);
        } catch (_err) {
          if (!queued && failed) failed();
        }
      }
    } finally {
      running = false;
    }
  };
}

function roadmapLive(data, render) {
  var live = data.live_reload;
  if (!live || !live.eventsUrl || typeof EventSource !== "function") return;

  var badge = document.createElement("span");
  badge.className = "live-status";
  badge.textContent = "live";
  document.querySelector("header").appendChild(badge);
  var events = new URL(live.eventsUrl, window.location.href);
  var boardUrl = new URL(events);
  boardUrl.pathname = events.pathname.replace(/\/events$/, "/api/boards/" + encodeURIComponent(live.board));
  // The unfiltered stream also reconnects when this board is temporarily absent.
  events.search = "";

  var refresh = roadmapRefresh(async function () {
    boardUrl.search = window.location.search;
    var response = await fetch(boardUrl);
    if (response.status === 404) return null;
    if (response.status === 400) return {filterUnavailable: true};
    if (!response.ok) throw new Error("Board refresh failed");
    return response.json();
  }, function (update) {
    if (update && update.filterUnavailable) {
      badge.textContent = "filter unavailable";
      render(null, "No tasks match the filters.");
      return;
    }
    badge.textContent = update ? "live" : "board removed";
    if (update) {
      document.querySelector("header h1").textContent = update.name;
      document.title = update.name + " \u2014 Backlog roadmap";
    }
    render(update ? update.payload : null);
  }, function () {
    badge.textContent = "refresh failed";
  });

  roadmapEvents(events, function (name, message) {
    if (name === "ready" || message.board === live.board) refresh();
  }, function () {
    badge.textContent = "reconnecting\u2026";
  });
}
