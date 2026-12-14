(function () {
  var container = document.getElementById("boards");
  var base = container.dataset.base;
  var refresh = roadmapRefresh(async function () {
    var response = await fetch(base + "/api/boards");
    if (!response.ok) throw new Error("Board list refresh failed");
    return response.json();
  }, function (data) {
    if (!data.boards.length) {
      var empty = document.createElement("p");
      empty.className = "empty";
      empty.textContent = "No boards configured or discovered.";
      container.replaceChildren(empty);
      return;
    }

    var list = document.createElement("ul");
    data.boards.forEach(function (board) {
      var item = document.createElement("li");
      var title = document.createElement("div");
      title.className = "title";
      var link = document.createElement("a");
      link.href = board.htmlUrl;
      link.textContent = board.name;
      var key = document.createElement("span");
      key.className = "key";
      key.textContent = board.key;
      title.append(link, " ", key);

      var counts = board.counts;
      var meta = document.createElement("div");
      meta.className = "meta";
      meta.textContent = "total " + counts.total + " · ready " + counts.ready +
        " · blocked " + counts.blocked + " · done " + counts.done +
        (counts.cycle ? " · cycle " + counts.cycle : "") + " · ";
      var json = document.createElement("a");
      json.href = board.analysisUrl;
      json.textContent = "JSON";
      meta.appendChild(json);
      item.append(title, meta);
      list.appendChild(item);
    });
    container.replaceChildren(list);
  });
  roadmapEvents(base + "/events", refresh);
})();
