const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const { setImmediate: settle } = require("node:timers/promises");
const vm = require("node:vm");
const path = require("node:path");

class Element extends EventTarget {
  constructor(name) {
    super();
    this.name = name;
    this.attrs = {};
    this.children = [];
    this.classes = new Set();
    this.classList = {
      add: (name) => this.classes.add(name),
      remove: (name) => this.classes.delete(name),
      toggle: (name, enabled) => enabled ? this.classes.add(name) : this.classes.delete(name),
    };
  }
  appendChild(child) { this.children.push(child); child.parentNode = this; }
  append(...children) { children.forEach((child) => this.appendChild(typeof child === "string" ? {textContent: child} : child)); }
  replaceChildren(...children) {
    this.children.forEach((child) => { child.parentNode = null; });
    this.children = [];
    this.append(...children);
  }
  setAttribute(name, value) { this.attrs[name] = value; }
  getBoundingClientRect() { return {width: 800, height: 600, left: 0, top: 0}; }
  contains(child) { return child === this || this.children.some((node) => node.contains?.(child)); }
}

const mount = (ids, response) => {
  const requests = [];
  const header = new Element("header");
  const heading = new Element("h1");
  const window = new EventTarget();
  window.location = {href: "https://example.test/p/boards/demo?status=To+Do", search: "?status=To+Do"};
  let stream;
  const context = vm.createContext({
    window, URL,
    document: {
      getElementById: (id) => ids[id],
      querySelector: (selector) => selector === "header h1" ? heading : header,
      createElement: (name) => new Element(name),
      createElementNS: (_, name) => new Element(name),
    },
    EventSource: class extends EventTarget {
      constructor(url) { super(); this.url = String(url); stream = this; }
    },
    fetch: async (url) => {
      requests.push(String(url));
      const value = response();
      return {ok: value !== null, status: value === null ? 404 : 200, json: async () => value};
    },
  });
  return {
    run(name) {
      vm.runInContext(readFileSync(path.join(process.argv[2], name + ".js"), "utf8"), context);
    },
    async emit(name, data) {
      stream.dispatchEvent(new MessageEvent(name, {data: JSON.stringify(data)}));
      await settle();
    },
    get eventsUrl() { return stream.url; },
    requests,
    window,
  };
};

async function checkBoard() {
  const task = {id: "T-1", title: "Initial", state: "ready", labels: [], source: "tasks"};
  const payload = {
    tasks: [task], layers: [["T-1"]], edges: {dependency: [], parent: []},
    summary: {total: 1, ready: 1, blocked: 0, done: 0, cycle: 0},
  };
  const ids = {wrap: new Element("div"), counts: new Element("div"), "roadmap-data": {
    textContent: JSON.stringify({...payload, live_reload: {
      eventsUrl: "/p/events?board=demo", board: "demo", digest: "initial",
    }}),
  }};
  let update;
  const board = mount(ids, () => update);
  board.run("live");
  board.run("board");
  assert.equal(board.eventsUrl, "https://example.test/p/events");
  const [svg] = ids.wrap.children;
  const root = svg.children[1];
  root.children[0].dispatchEvent(new Event("click"));
  svg.dispatchEvent(Object.assign(new Event("pointerdown"), {clientX: 100, clientY: 100}));
  board.window.dispatchEvent(Object.assign(new Event("pointermove"), {clientX: 130, clientY: 105}));
  board.window.dispatchEvent(new Event("pointerup"));
  assert.equal(root.attrs.transform, "translate(50 25) scale(1)");
  svg.dispatchEvent(Object.assign(new Event("wheel"), {deltaY: -120, clientX: 80, clientY: 60}));
  const transform = root.attrs.transform;
  assert.notEqual(transform, "translate(20 20) scale(1)");

  const title = "<img src=x>";
  update = {name: "Renamed", digest: "updated", payload: {...payload, tasks: [{...task, title}]}};
  await board.emit("changed", {board: "other", digest: "updated"});
  assert.equal(board.requests.length, 0);
  await board.emit("changed", {board: "demo", digest: "updated"});
  assert.deepEqual(board.requests, ["https://example.test/p/api/boards/demo?status=To+Do"]);
  assert.strictEqual(ids.wrap.children[0], svg);
  assert.equal(root.attrs.transform, transform);
  assert(root.children[0].classes.has("sel"));
  assert(root.children[0].children.some((node) => node.textContent === title));

  update = null;
  await board.emit("removed", {board: "demo", digest: "updated"});
  assert.equal(ids.wrap.children[0].textContent, "This board is no longer available.");
  update = {name: "Restored", payload, digest: "restored"};
  await board.emit("ready", {boards: {demo: "restored"}});
  assert.strictEqual(ids.wrap.children[0], svg);
  assert.equal(root.attrs.transform, transform);
  assert(!root.children[0].classes.has("sel"));
}

async function checkIndex() {
  const container = new Element("div");
  container.dataset = {base: "/p"};
  const entry = {
    key: "demo", name: "<Demo>", htmlUrl: "/p/boards/demo", analysisUrl: "/p/api/boards/demo/analysis",
    counts: {total: 1, ready: 1, blocked: 0, done: 0, cycle: 0},
  };
  let boards = [entry];
  const index = mount({boards: container}, () => ({boards}));
  index.run("live");
  index.run("index");
  assert.equal(index.eventsUrl, "/p/events");
  await index.emit("ready", {boards: {demo: "initial"}});
  const link = container.children[0].children[0].children[0].children[0];
  assert.equal(link.textContent, "<Demo>");
  assert.equal(link.href, entry.htmlUrl);
  boards = [];
  await index.emit("removed", {board: "demo", digest: "initial"});
  assert.equal(container.children[0].textContent, "No boards configured or discovered.");
}

Promise.resolve().then(checkBoard).then(checkIndex).catch((error) => {
  console.error(error);
  process.exitCode = 1;
});
