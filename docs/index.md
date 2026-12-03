# Trove

Trove is a self-hosted, single-user collector. Send it a file or a link and it
catalogues it into typed, linked, searchable items. Originals are never
modified.

You look at the collection on a wall. MCP is a later add-on. The Go tree was
an event journal; this rewrite is a collector.

Version 1 is a weekend build: ingest, a wall, palette extraction, and an agent
that fills a handful of code-declared types.

| Page | Start here |
|------|------------|
| [Getting started](getting-started.md) | Install, first run, ingest, backup and restore, iOS Shortcut, two-week live test |
| [Concepts](concepts.md) | Items, blobs, claims, links, activities, plugins, jobs, rank |
| [Signing and producer provenance](signing-and-provenance.md) | Supported signer fallback, key boundaries, producer metadata and corrections |
| [Specification](spec.md) | The v1 spec |
| [Roadmap](roadmap.md) | Weekend build vs later work |
| [Non-goals](non-goals.md) | What version 1 will not do |
| [Small-core inventory](small-core-inventory.md) | Which small-core surfaces are replaced, retained, adapted, or deferred |
| [Migration and rollback](migration-and-rollback.md) | Clean-start, rollback, backup, verification, and migration approval gate |
| [Perkeep production acceptance](perkeep-production-acceptance.md) | Production-shaped acceptance matrix and exact commands |
| [Contributing](contributing.md) | uv, ruff, pytest, and this docs site |

The previous Go implementation lives on the
[`legacy-go`](https://github.com/joshmcarthur/trove-project/tree/legacy-go)
branch.
