# Roadmap

Version 1 is a weekend build that can pass a two-week live test. Everything
else waits until the test says it is worth building.

## Version 1

- Five fact tables with SQLite triggers, the activity API, the query layer,
  a code-type registry, and plugin loading.
- Scoped bearer tokens and ingest with file metadata. The iOS Shortcut and
  share extension can submit captures.
- Derive jobs with reconcile and retries. Optional plugins provide palette
  extraction and an agent that fills hand-written types.
- The wall, command-line status, and a one-command backup.

Kill criterion for the live test: after two weeks, would you miss it if it
vanished?

## Later, only when needed

1. MCP add-on, with OAuth for MCP clients.
2. Regions and crops, with overlap-based identity.
3. Embeddings and learning from corrections.
4. Two-stage extraction, data types, proposals, and whole-collection backfill.
5. Per-lane budgets, purge, and upcasting.
6. Telegram add-on.
7. Sign-in and device registration for the existing iOS app.
8. A plain-file mirror; SQLite's own `vec1` when it reaches 1.0.

Do not implement roadmap items on a version 1 branch. The spec has the full
write-up; this page is only the version 1 vs later cut.
