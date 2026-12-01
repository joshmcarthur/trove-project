import assert from "node:assert/strict";
import { test } from "node:test";
import {
  Wall, createSSEParser, isColour, linkName, links, ownsSelection, photoSha, readToken,
} from "../src/trove_wall/static/wall.js";

const encode = (text) => new TextEncoder().encode(text);
const tick = () => new Promise((resolve) => setTimeout(resolve, 1));

async function until(condition) {
  for (let attempt = 0; attempt < 1000; attempt++) {
    if (condition()) return;
    await tick();
  }
  throw new Error("Condition was not reached");
}

function deferred() {
  let resolve;
  const promise = new Promise((done) => { resolve = done; });
  return { promise, resolve };
}

function node(id, type = "capture.link", values = {}) {
  return { id, type, values, provenance: [] };
}

function graph(roots, nodes, edges = [], more = false, cursor = null) {
  return {
    roots,
    nodes: Object.fromEntries(nodes.map((item) => [item.id, item])),
    edges,
    page_info: { has_next_page: more, end_cursor: cursor },
  };
}

function transport(command) {
  const streams = [];
  const requests = [];
  const fetcher = async (url, options) => {
    requests.push({ url, options });
    if (url === "/api/subscribe") {
      let controller;
      const body = new ReadableStream({
        start(stream) {
          controller = stream;
          stream.enqueue(encode(": connected\n\n"));
          options.signal.addEventListener("abort", () => {
            try { stream.error(new Error("aborted")); } catch {}
          }, { once: true });
        },
      });
      streams.push({
        emit(ids) {
          controller.enqueue(
            encode(
              `event: change\ndata: ${JSON.stringify({ touched_item_ids: ids })}\n\n`,
            ),
          );
        },
        close() { controller.close(); },
      });
      return new Response(body, { status: 200 });
    }
    if (url === "/api/command") {
      return Response.json(await command(JSON.parse(options.body)));
    }
    return new Response("blob", { status: 200 });
  };
  return { fetcher, requests, streams };
}

test("fragment token is saved once, removed from history, and reused", () => {
  const entries = new Map();
  const storage = {
    setItem: (key, value) => entries.set(key, value),
    getItem: (key) => entries.get(key) || null,
    removeItem: (key) => entries.delete(key),
  };
  let replaced;
  const history = { replaceState: (_state, _title, url) => { replaced = url; } };
  const location = { pathname: "/wall/", search: "?view=all", hash: "#token=secret%2Btoken" };
  assert.equal(readToken(location, history, storage), "secret+token");
  assert.equal(replaced, "/wall/?view=all");
  assert.equal(readToken({ ...location, hash: "" }, history, storage), "secret+token");
  assert.equal(readToken({ ...location, hash: "#token=" }, history, storage), null);
});

test("SSE parser handles fragmented UTF-8, CRLF, comments, and multiline data", () => {
  const events = [];
  const parser = createSSEParser((event, data) => events.push([event, data]));
  const bytes = encode(": connected\r\nevent: change\r\ndata: café\r\ndata: second\r\n\r\n");
  for (const byte of bytes) parser.push(Uint8Array.of(byte));
  parser.finish();
  assert.deepEqual(events, [["change", "café\nsecond"]]);
});

test("graph retains preview, named archive, relations and derived selection", () => {
  const root = node("root");
  const image = node("image", "capture.image", { $blob: "sha" });
  const archive = { ...node("archive", "capture.file"), content_type: "multipart/related" };
  const colour = node("colour", "colour", { hex: "#336699" });
  const bulb = node("bulb", "bulb");
  const edges = [
    { id: "1", source_id: image.id, target_id: root.id, rel: "derived_from" },
    { id: "2", source_id: archive.id, target_id: root.id, rel: "derived_from" },
    { id: "3", source_id: colour.id, target_id: root.id, rel: "derived_from" },
    { id: "4", source_id: bulb.id, target_id: image.id, rel: "fits" },
  ];
  const wall = { ...graph([root.id], [root, image, archive, colour, bulb], edges) };
  assert.equal(photoSha(wall, root), "sha");
  assert.equal(photoSha(graph([root.id], [root]), root), null);
  assert.equal(linkName(links(wall, root).find((link) => link.id === archive.id)), "Archive");
  assert.equal(links(wall, root).find((link) => link.id === colour.id).values.hex, "#336699");
  assert.equal(links(wall, image).find((link) => link.id === root.id).rel, "derived_from");
  assert.equal(ownsSelection(wall, root, bulb.id), true);
  assert.equal(isColour("#336699"), true);
  assert.equal(isColour("url(https://attacker.test/image)"), false);
  assert.equal(isColour("red"), false);
});

test("subscribes before snapshot and applies changes buffered during the read", async () => {
  const gate = deferred();
  const old = graph(["one"], [node("one")]);
  const newer = graph(["two", "one"], [node("two"), node("one")]);
  let snapshots = 0;
  const server = transport(async (query) => {
    if (query.ids) return newer;
    snapshots++;
    if (snapshots === 1) {
      await gate.promise;
      return old;
    }
    return newer;
  });
  const wall = new Wall("secret", { fetch: server.fetcher });
  const running = wall.start();
  await until(() => snapshots === 1);
  assert.equal(server.requests[0].url, "/api/subscribe");
  server.streams[0].emit(["two"]);
  await until(() => wall.pending.has("two"));
  gate.resolve();
  await until(() => wall.roots[0] === "two");
  const requests = server.requests.filter(({ url }) => url === "/api/command");
  assert.deepEqual(JSON.parse(requests[1].options.body).ids, ["two"]);
  assert.ok(
    server.requests.every(
      ({ options }) => options.headers.Authorization === "Bearer secret",
    ),
  );
  wall.stop();
  await running;
});

test("updates and reconnect refresh every loaded page", async () => {
  let version = 1;
  const server = transport(async (query) => {
    const first = graph(
      ["first"],
      [node("first", "capture.link", { title: `v${version}` })],
      [],
      true,
      "next",
    );
    const second = graph(["second"], [node("second", "capture.link", { title: `v${version}` })]);
    if (query.ids) return second;
    return query.after ? second : first;
  });
  const wall = new Wall("secret", { fetch: server.fetcher, sleep: async () => {} });
  const running = wall.start();
  await until(() => wall.ready);
  await wall.loadMore();
  assert.deepEqual(wall.roots, ["first", "second"]);
  version = 2;
  server.streams[0].emit(["second"]);
  await until(() => wall.nodes.second.values.title === "v2");
  assert.equal(wall.nodes.first.values.title, "v2");
  version = 3;
  server.streams[0].close();
  await until(() => server.streams.length === 2 && wall.nodes.second.values.title === "v3");
  assert.deepEqual(wall.roots, ["first", "second"]);
  wall.stop();
  await running;
});

test("invalid bearer responses show recovery instructions without reconnecting", async () => {
  let requests = 0;
  const wall = new Wall("expired", {
    fetch: async () => { requests++; return new Response("", { status: 401 }); },
    sleep: async () => { throw new Error("must not retry"); },
  });
  await wall.start();
  assert.equal(requests, 1);
  assert.match(wall.error, /trove token create wall --scope read:all --url/);
});

test("the browser fetch function keeps its global receiver", async () => {
  const previous = globalThis.fetch;
  try {
    globalThis.fetch = function () {
      assert.equal(this, globalThis);
      return Promise.resolve(new Response("", { status: 401 }));
    };
    const wall = new Wall("expired");
    await wall.start();
    assert.match(wall.error, /trove token create wall/);
  } finally {
    globalThis.fetch = previous;
  }
});
