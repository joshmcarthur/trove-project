# Concepts

Trove stores an append-only collection: facts are never updated in place,
originals are never modified, and meaning is layered on as claims and links.

## Items

An item is a stable identity: an original you ingested, or something a
processor emitted (a colour, a region, a type proposal). An original is
created by an ingest activity. An emitted item is created by a derive
activity and linked to its source with `derived_from`.

## Blobs

A blob is a content-addressed file: sha256, size, content type. Items point
at blobs through claims (for example `$blob`). Format-specific facts (width,
page count, duration) are claims on the item, not columns on `blobs`.

## Claims

A claim is one value at one path on one item, written by a processor or a
person, always inside an activity. A human correction is a preferred claim.
Output from processors and AI has normal rank. Deprecated claims are hidden.

## Links

A link is a relation between two items (`derived_from`, `fits`, and so on).
Links are asserted and retracted. An unlink is a new row whose `retracts`
points at the original. Processors follow the same rule as people.

## Activities

Every write happens inside an activity, such as ingest, derive, or edit.
The activity records who or what acted, when, with which model and prompt,
at what cost, and how it ended. Activities are never purged. They are the
derivation state, the cost ledger, and the failure record.

## Rank

Conflicting values resolve by rank, then recency. Preferred beats normal;
deprecated is hidden. Within a rank, newest wins. A newer AI claim never
overrides a preferred human one. Rank is the archival rule that stops a
re-derive from stomping a correction.

## Plugins

Plugins use a `manifest.json` and a `setup` function. Trove discovers installed
packages through entry points and local plugins in `plugins/`. The manifest
kind controls setup failure handling: a core plugin failure stops plugin
loading; built-in and optional plugin failures are isolated. The kind does not
control installation. The root project's dependencies include plugins for the
default install. Optional plugins are available as install extras and are not
installed by default.

Any discovered plugin loads by default unless its config entry disables it. A
plugin with a missing or disabled dependency is disabled.

The default install includes HTTP, token authentication, ingest, backup, and
the wall. Ingest stores files and links; the wall provides the review page.
Palette extraction, PDF stills, video posters, link archiving, link previews,
and AI extraction are optional extras. Trove can capture and review items
without them.

## Jobs

Processors run as derive jobs; derivation state lives in activities. When an
item is created, matching processors are submitted. Reconcile finds items
that still need a successful derive at the current processor version.
Transient errors retry; a permanent failure ends the activity as `failed`.
Use `trove status` to see recent failures.
