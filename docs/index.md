# Trove

Trove is a self-hosted, single-user collector backed by Perkeep. Perkeep owns
blobs, permanodes, claims, index, search, signing, and archive operations.
Trove observes captures, selects zero or more tools, and writes derived claims.

Perkeep stays available through Caddy at `/`. Trove is private and has no
mandatory ingest endpoint or Trove wall/auth surface.

| Page | Start here |
|------|------------|
| [Getting started](getting-started.md) | Start Perkeep/Caddy, direct capture, derived tools, and iOS Shortcut |
| [Concepts](concepts.md) | Permanodes, claims, tools, policies, and derived output |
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
