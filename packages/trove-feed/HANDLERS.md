# Feed handlers, api 1

A handler says how the feed shows one kind of record. It is a JSON manifest,
plus an optional ES module that defines custom elements.
[`examples/handlers`](examples/handlers) has a manifest-only recipe and a plant
with a detail element.

Only what is on this page is public. App modules, element names, classes, other
CSS variables and Perkeep's JSON are not.

A handler is trusted code. It can read and change the whole archive. Code is
never loaded from a blob. **The handler files load without a sign-in, so put
nothing private in them.**

## Install

Put the files in a folder and name it in `TROVE_FEED_HANDLERS` for the server
that runs `trove-feed`. In the Compose stack, run from the repository root:

```bash
TROVE_FEED_HANDLERS_DIR=/path/to/handlers docker compose -f deploy/perkeep/compose.yaml -f deploy/perkeep/compose.handlers.yaml up -d
```

A package can ship handlers too. It names an importable package, whose files are
the manifests and modules, in the `trove.feed.handlers` entry point group:

```toml
[project.entry-points."trove.feed.handlers"]
recipes = "trove_recipes.handlers"
```

It does not import `trove-feed`. Restart the server after a change in either
place: the files are read once, at start.

Only `.js`, `.json`, `.css`, `.svg`, `.png` and `.woff2` files of at most 2 MiB
are served, and no dot files. Every `.json` file with an `api` key is a
manifest. A bad file is left out and named in the server log or the browser
console.

To write a handler, use the [web app's dev server](web/README.md).

## Manifest

```json
{
  "api": 1,
  "id": "plant",
  "match": { "camliNodeType": "example.com:plant" },
  "card": { "title": "title", "fields": [{ "attr": "lastWatered", "label": "Watered", "as": "ago" }] },
  "tile": { "title": "title", "badge": "lastWatered" },
  "actions": [{ "label": "Watered today", "set": { "lastWatered": "$today" } }],
  "module": "plant.js",
  "elements": { "card": "example-plant-card", "detail": "example-plant-detail" }
}
```

`api`, `id` and `match` are required.

- Another `api` value skips the manifest. An invalid value refuses it. An
  unknown key is ignored with a warning.
- The first manifest with an `id` wins, so the owner can replace a handler.
- `match` has exactly one of `camliNodeType` (exact), `mime` (exact or
  `type/*`, compared lower-case without parameters) or `attr` (present). A file
  with no mime type whose name ends `.txt` or `.md` is `text/plain`.
- `card.title`, `tile.title` and `tile.badge` name attributes. A field's `as`
  is `text`, `date` or `ago`; another value shows as text.
- An action sets non-empty strings. `$today` is the local date `YYYY-MM-DD`,
  `$now` is UTC RFC 3339, and other `$` values are refused. An action may not set
  `camli*`, `trove-*`, `tag`, or an attribute that has several values. The action
  keys `add` and `remove` are reserved.
- The app draws the actions as buttons, under a card and in the detail view, for
  its own cards and for custom elements. They are hidden in a past view. Each
  write shows what was saved, with Undo. Undo writes the old values back, and
  stops if a value has changed since. The history keeps both writes.
- `module` is a relative `.js` path inside the handler's folder: no `:`, leading
  `/`, `\`, `..`, `%`, `?`, `#`, spaces or control characters.
- `elements` are custom element tags. Each has a hyphen, does not start `pk-`,
  and is used by one handler only.

## Which handler shows a record

1. A `camliNodeType` match beats every other match.
2. Then the owner folder, then packages by entry-point name, then built-ins.
3. Inside the owner folder or a package: exact `mime`, then `attr`, then
   `type/*`, then the manifest's file name.

Built-ins match in this order: `set` (`camliMember`), `post` (`content`),
`photo`, `video`, `audio`, `pdf`, `link` (`url`), `note` (`text/plain`). A
record with no handler gets the generic card. The feed puts two or more photos
of one day in one card, unless another handler replaces `photo`.

## Elements

The app sets three properties before it connects an element:

- `item`: read-only, and set again after a write.
  `{ref, type?, title?, date?, attrs, file?}`. `attrs` maps each attribute to a
  list of strings. `file` is `{ref, name?, size, mime?, width?, height?}`.
- `context`: `"card"` or `"detail"`.
- `api`:
  - `readOnly`: true in a past view.
  - `thumbnailUrl(item, px)`: empty when the item has no image.
  - `fileUrl(item)`: empty when the item has no file.
  - `readText(item, {maxBytes = 65536})`: `{text, truncated}`.
  - `plainText(html)`: the text of the HTML.
  - `lookup(ref)`: an item the app has loaded, or `undefined`.
  - `claims(ref)`: `{date, type, attr?, value?}`, oldest first.
  - `set(set)`: writes to the element's own item. `set` follows the rules of an
    action. The app shows what was saved, with Undo. It resolves once the write is
    saved and `item` is set again. It rejects in a past view, when `set` is
    refused, and when any of it was not saved. If the record cannot be read again
    after the write, it still resolves, but `item` stays as it was.

  A call rejects when its request fails. New members can appear in api 1.

In the detail view, the `detail` element replaces only the preview. The app
still shows the title, the fields, the download link and the history. The app
adds its Open button to its own cards only, so a `card` element opens its record
by sending `pk-open` with `{ref}`. The event must bubble and be composed.

Modules are self-contained: a bare import does not resolve.

The declared or generic card shows at once. The element replaces it when the
module has loaded, the tag is defined and the element renders. A failed import,
an undefined tag, a throw in the constructor, a setter or `connectedCallback`,
or a rejected `updateComplete` keeps the card. A later asynchronous error in a
plain element is not caught.

Every attribute and file is untrusted. Never pass one to `innerHTML` or the
like. Link only to `http:` and `https:` URLs. The content security policy allows
no inline script, no `style` attribute and nothing from another origin.

## Theme

`--pk-font`, `--pk-bg`, `--pk-surface`, `--pk-text`, `--pk-accent`,
`--pk-select`.
