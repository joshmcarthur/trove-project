import { h, render } from "./preact.module.js";
import htm from "./htm.module.js";

const html = htm.bind(h);
const TOKEN_KEY = "trove.wall.token";
const TOKEN_HELP =
  "Create a new link with: trove token create wall --scope read:all --url <server URL>";
const QUERY = {
  type: "items/list",
  roots_only: true,
  exclude_types: ["colour"],
  first: 50,
  expand: { rels: "*", direction: "both", depth: 2 },
  provenance: true,
};

export function readToken(location, history, storage) {
  const fragment = new URLSearchParams(location.hash.slice(1));
  if (fragment.has("token")) {
    const token = fragment.get("token");
    history.replaceState(null, "", location.pathname + location.search);
    if (token) {
      storage.setItem(TOKEN_KEY, token);
      return token;
    }
    storage.removeItem(TOKEN_KEY);
    return null;
  }
  return storage.getItem(TOKEN_KEY);
}

export function createSSEParser(onEvent) {
  const decoder = new TextDecoder();
  let buffer = "";
  let event = "";
  let data = [];

  function line(text) {
    if (!text) {
      if (data.length) {
        onEvent(event || "message", data.join("\n"));
      }
      event = "";
      data = [];
      return;
    }
    if (text.startsWith(":")) return;
    const colon = text.indexOf(":");
    const field = colon < 0 ? text : text.slice(0, colon);
    let value = colon < 0 ? "" : text.slice(colon + 1);
    if (value.startsWith(" ")) value = value.slice(1);
    if (field === "event") event = value;
    if (field === "data") data.push(value);
  }

  function consume(final) {
    let start = 0;
    for (let i = 0; i < buffer.length; i++) {
      if (buffer[i] !== "\r" && buffer[i] !== "\n") continue;
      if (buffer[i] === "\r" && i === buffer.length - 1 && !final) break;
      line(buffer.slice(start, i));
      if (buffer[i] === "\r" && buffer[i + 1] === "\n") i++;
      start = i + 1;
    }
    buffer = buffer.slice(start);
    if (final && buffer) {
      line(buffer);
      buffer = "";
    }
  }

  return {
    push(chunk) {
      buffer += decoder.decode(chunk, { stream: true });
      consume(false);
    },
    finish() {
      buffer += decoder.decode();
      consume(true);
    },
  };
}

export class Wall {
  constructor(token, { fetch: fetcher, update, sleep } = {}) {
    this.token = token;
    this.fetch = fetcher || fetch.bind(globalThis);
    this.update = update || (() => {});
    this.sleep = sleep || ((ms) => new Promise((resolve) => setTimeout(resolve, ms)));
    this.roots = [];
    this.nodes = {};
    this.edges = [];
    this.pageInfo = {};
    this.pageCount = 1;
    this.selectedId = null;
    this.blobUrls = new Map();
    this.status = "Connecting...";
    this.error = "";
    this.ready = false;
    this.stopped = false;
    this.pending = new Set();
    this.operation = Promise.resolve();
    this.changeScheduled = false;
    this.controller = null;
    this.fatal = null;
  }

  async request(url, options = {}) {
    const response = await this.fetch(url, {
      ...options,
      headers: { ...options.headers, Authorization: `Bearer ${this.token}` },
      credentials: "omit",
    });
    if (response.status === 401) throw new Error(TOKEN_HELP);
    if (!response.ok) throw new Error(`Request failed (${response.status}): ${url}`);
    return response;
  }

  async command(data) {
    const response = await this.request("/api/command", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    });
    return response.json();
  }

  exclusive(work) {
    const result = this.operation.then(work);
    this.operation = result.catch(() => {});
    return result;
  }

  async snapshot() {
    const roots = [];
    const nodes = {};
    const edges = new Map();
    let pageInfo = {};
    let after;
    for (let page = 0; page < this.pageCount; page++) {
      const result = await this.command({ ...QUERY, ...(after ? { after } : {}) });
      roots.push(...result.roots);
      Object.assign(nodes, result.nodes);
      for (const edge of result.edges) edges.set(edge.id, edge);
      pageInfo = result.page_info;
      if (!pageInfo.has_next_page) break;
      after = pageInfo.end_cursor;
      if (!after) throw new Error("Missing page cursor.");
    }
    this.roots = roots;
    this.nodes = nodes;
    this.edges = [...edges.values()];
    this.pageInfo = pageInfo;
    if (!this.selectedId || !nodes[this.selectedId]) {
      this.selectedId = roots[0] || null;
    }
    this.status = roots.length ? `${roots.length} on the wall` : "Nothing on the wall yet.";
    this.error = "";
    this.update();
    await this.loadBlobs();
  }

  async loadBlobs() {
    const shas = new Set(this.roots.map((id) => photoSha(this, this.nodes[id])).filter(Boolean));
    for (const [sha, url] of this.blobUrls) {
      if (!shas.has(sha)) {
        URL.revokeObjectURL(url);
        this.blobUrls.delete(sha);
      }
    }
    for (const sha of shas) {
      if (this.blobUrls.has(sha)) continue;
      const response = await this.request(`/api/blobs/${encodeURIComponent(sha)}`);
      this.blobUrls.set(sha, URL.createObjectURL(await response.blob()));
    }
    this.update();
  }

  async loadMore() {
    if (!this.pageInfo.has_next_page) return;
    try {
      await this.exclusive(async () => {
        this.pageCount++;
        await this.snapshot();
      });
    } catch (error) {
      this.fail(error);
    }
  }

  queueChange(payload) {
    if (!Array.isArray(payload.touched_item_ids)) {
      throw new Error("Invalid change event.");
    }
    for (const id of payload.touched_item_ids) {
      if (typeof id !== "string") throw new Error("Invalid change event.");
      this.pending.add(id);
    }
    this.scheduleChanges();
  }

  scheduleChanges() {
    if (!this.ready || this.changeScheduled || !this.pending.size) return;
    this.changeScheduled = true;
    this.exclusive(async () => {
      while (this.ready && this.pending.size) {
        const ids = [...this.pending];
        this.pending.clear();
        for (let i = 0; i < ids.length; i += 50) {
          const result = await this.command({
            ...QUERY,
            roots_only: false,
            exclude_types: [],
            ids: ids.slice(i, i + 50),
          });
          for (const [id, node] of Object.entries(result.nodes)) {
            if (this.nodes[id]) this.nodes[id] = node;
          }
        }
        await this.snapshot();
      }
    }).catch((error) => this.fail(error)).finally(() => {
      this.changeScheduled = false;
      this.scheduleChanges();
    });
  }

  fail(error) {
    this.fatal = error;
    this.error = error.message || "Could not open the wall.";
    this.status = "";
    this.ready = false;
    this.update();
    if (this.controller) this.controller.abort();
  }

  async connect() {
    this.controller = new AbortController();
    const response = await this.request("/api/subscribe", { signal: this.controller.signal });
    if (!response.body) throw new Error("Subscription has no stream.");
    const reader = response.body.getReader();
    const parser = createSSEParser((event, data) => {
      if (event === "change") this.queueChange(JSON.parse(data));
    });
    const first = await reader.read();
    if (first.done) throw new Error("Subscription closed.");
    parser.push(first.value);
    let connected = true;
    const pump = (async () => {
      try {
        while (!this.stopped) {
          const chunk = await reader.read();
          if (chunk.done) {
            parser.finish();
            break;
          }
          parser.push(chunk.value);
        }
        return null;
      } catch (error) {
        return error;
      } finally {
        connected = false;
        this.ready = false;
        reader.releaseLock();
      }
    })();
    try {
      await this.exclusive(() => this.snapshot());
      if (!this.stopped && connected) {
        this.ready = true;
        this.scheduleChanges();
      }
      const error = await pump;
      if (this.fatal) throw this.fatal;
      if (error && !this.stopped) throw error;
    } catch (error) {
      this.controller.abort();
      await pump;
      throw error;
    }
  }

  async start() {
    if (!this.token) {
      this.fail(new Error(TOKEN_HELP));
      return;
    }
    while (!this.stopped) {
      try {
        await this.connect();
        if (this.stopped) return;
        this.status = "Reconnecting...";
        this.update();
      } catch (error) {
        if (this.stopped) return;
        if (
          this.fatal ||
          error.message === TOKEN_HELP ||
          error.message.startsWith("Request failed")
        ) {
          this.fail(error);
          return;
        }
        this.status = "Reconnecting...";
        this.error = error.message || "Connection lost.";
        this.update();
      }
      await this.sleep(1000);
    }
  }

  stop() {
    this.stopped = true;
    this.ready = false;
    if (this.controller) this.controller.abort();
    for (const url of this.blobUrls.values()) URL.revokeObjectURL(url);
    this.blobUrls.clear();
  }
}

export function links(wall, item) {
  if (!item) return [];
  return wall.edges.flatMap((edge) => {
    if (edge.source_id !== item.id && edge.target_id !== item.id) return [];
    const id = edge.source_id === item.id ? edge.target_id : edge.source_id;
    const node = wall.nodes[id];
    return node ? [{ ...node, rel: edge.rel, source_id: edge.source_id }] : [];
  });
}

export function photoSha(wall, item) {
  if (!item) return null;
  if (item.type === "capture.image") return item.values.$blob || null;
  if (item.type === "capture.link") {
    const preview = links(wall, item).find((link) =>
      link.rel === "derived_from" && link.source_id === link.id &&
      link.type === "capture.image" && link.values.$blob
    );
    return preview ? preview.values.$blob : null;
  }
  return null;
}

export function ownsSelection(wall, root, selectedId) {
  let frontier = [root.id];
  const seen = new Set(frontier);
  for (let depth = 0; depth <= 2; depth++) {
    if (frontier.includes(selectedId)) return true;
    const next = [];
    for (const id of frontier) {
      for (const link of links(wall, wall.nodes[id])) {
        if (!seen.has(link.id)) {
          seen.add(link.id);
          next.push(link.id);
        }
      }
    }
    frontier = next;
  }
  return false;
}

export function linkName(link) {
  return link.type === "capture.file" && link.content_type === "multipart/related"
    ? "Archive"
    : link.type;
}

export function isColour(value) {
  return typeof value === "string" &&
    /^#(?:[\da-f]{3}|[\da-f]{4}|[\da-f]{6}|[\da-f]{8})$/iu.test(value);
}

function visibleValues(values) {
  return Object.entries(values).filter(([key]) => !key.startsWith("$") && key !== "title");
}

function displayValue(value) {
  if (value == null) return "";
  if (typeof value === "string" || typeof value === "number") return String(value);
  return JSON.stringify(value);
}

function formatWhen(iso) {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString(undefined, {
    dateStyle: "medium", timeStyle: "short",
  });
}

function provenanceNote(row) {
  const parts = [];
  if (row.model) parts.push(row.model);
  if (typeof row.prompt_hash === "string" && row.prompt_hash) {
    parts.push(row.prompt_hash.slice(0, 12));
  }
  if (row.cost != null) parts.push(`cost ${row.cost}`);
  return parts.join(" · ");
}

function Values({ values }) {
  return html`<dl class="kv">${visibleValues(values).map(([key, value]) => html`
    <div key=${key}><dt>${key}</dt><dd>${displayValue(value)}</dd></div>
  `)}</dl>`;
}

function DerivedList({ wall, item }) {
  const rows = links(wall, item).filter((link) => link.type !== "colour");
  if (!rows.length) return null;
  return html`<div class="derived"><h3>Related</h3>${rows.map((link) => html`
    <button type="button" class="derived-item" key=${`${link.rel}:${link.id}`}
      onClick=${() => { wall.selectedId = link.id; wall.update(); }}>
      <p class="type">${linkName(link)}</p>
      <${Values} values=${link.values} />
    </button>
  `)}</div>`;
}

function ItemCard({ wall, item, current, active }) {
  const title = item.values.title || item.type;
  const sha = photoSha(wall, item);
  const url = sha && wall.blobUrls.get(sha);
  const colours = links(wall, item).filter((link) =>
    link.rel === "derived_from" && link.source_id === link.id &&
    link.type === "colour" && isColour(link.values.hex)
  );
  return html`<article class="card" aria-current=${active ? "true" : undefined}>
    <button type="button" class="card-select" onClick=${() => {
      wall.selectedId = item.id;
      wall.update();
    }}>
      ${url
        ? html`<img class="tile" src=${url} alt=${title} />`
        : html`<div class="tile tile-empty" aria-hidden="true"></div>`}
      <div class="card-copy"><p class="type">${item.type}</p><h2 class="title">${title}</h2>
        <${Values} values=${Object.fromEntries(visibleValues(item.values).slice(0, 4))} />
        ${colours.length ? html`<div class="chips">${colours.map((colour) => html`
          <span
            class="chip"
            style=${{ background: colour.values.hex }}
            title=${colour.values.hex}
          ></span>
        `)}</div>` : null}
      </div>
    </button>
    ${active ? html`<${DerivedList} wall=${wall} item=${current} />` : null}
  </article>`;
}

function Provenance({ item }) {
  if (!item) {
    return html`<aside class="panel">
      <p class="empty">Select an item to see who set it.</p>
    </aside>`;
  }
  const rows = item.provenance || [];
  return html`<aside class="panel">
    <p class="type">${item.type}</p><h2>${item.values.title || item.type}</h2>
    <${Values} values=${item.values} /><h2>Provenance</h2>
    ${rows.length ? html`<ol class="timeline">${rows.map((row) => html`
      <li><span class="when">${formatWhen(row.when)}</span><div>
        <div class="kind">${row.kind}</div><div class="agent">${row.agent}</div>
        ${provenanceNote(row) ? html`<div class="agent">${provenanceNote(row)}</div>` : null}
      </div></li>
    `)}</ol>` : html`<p class="empty">No history for this item.</p>`}
  </aside>`;
}

function App({ wall }) {
  const current = wall.nodes[wall.selectedId] || null;
  const ownerId =
    current &&
    (wall.roots.includes(current.id)
      ? current.id
      : wall.roots.find((id) => ownsSelection(wall, wall.nodes[id], current.id)));
  return html`<header class="masthead"><h1>Trove</h1><p class="status">${wall.status}</p></header>
    ${wall.error ? html`<p class="error" role="alert">${wall.error}</p>` : null}
    <div class="layout"><div>
      <section class="grid" aria-label="Items">${wall.roots.map((id) => html`
        <${ItemCard}
          key=${id}
          wall=${wall}
          item=${wall.nodes[id]}
          current=${current}
          active=${id === ownerId}
        />
      `)}</section>
      ${wall.pageInfo.has_next_page
        ? html`<button type="button" onClick=${() => wall.loadMore()}>
            Load more
          </button>`
        : null}
    </div><${Provenance} item=${current} /></div>`;
}

if (typeof document !== "undefined") {
  let wall;
  const update = () => render(html`<${App} wall=${wall} />`, document.getElementById("wall"));
  try {
    const token = readToken(window.location, window.history, window.localStorage);
    wall = new Wall(token, { update });
    wall.update();
    window.addEventListener("pagehide", () => wall.stop(), { once: true });
    wall.start();
  } catch (error) {
    wall = new Wall(null, { update });
    wall.fail(error);
  }
}
