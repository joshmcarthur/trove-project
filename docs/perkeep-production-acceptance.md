# Perkeep production acceptance

This report records the production-shaped acceptance matrix for the Perkeep,
Caddy, and Trove runtime deployment. It uses disposable local stacks and does
not copy or delete real collection data.

## Architecture checked

- Perkeep owns blobs, permanodes, claims, index, search, and signing state.
- Caddy exposes Perkeep at `/` on loopback.
- Trove runs privately and uses Caddy only for discovery and pending search.
- Trove has no public port, ingest endpoint, or Trove auth server.
- WebSockets are wake-up hints; full paginated search is recovery.

## Acceptance matrix

| Surface | Evidence | Status |
| --- | --- | --- |
| Direct iOS/Shortcut capture | `test_ios_shortcut.py` | Pass |
| Perkeep without Trove | Sidecar root, UI, discovery, upload, search, signing, and restore tests | Pass |
| Pending search | Perkeep contract suite | Pass |
| WebSocket wake-up | Perkeep contract and sidecar WebSocket upgrade tests | Pass |
| No-op, force, policy version | Runtime and Perkeep contract suites | Pass |
| Restart and redispatch | Pending search, restart, and contract suites | Pass |
| Real output tool | Colour extraction and OCR package/container tests | Pass |
| Backup and restore | Full-volume sidecar restore test | Pass |
| Signing | Restored owner identity and new signed claim test | Pass |
| Tailscale Host and Origin | Sidecar loopback proxy and Host/Origin forwarding test | Pass |
| Private credential boundary | Loopback-only proxy; Trove reads a protected password file | Pass |
| Migration | Explicit no-migration gate; no real data copy or delete | Pass |

## Exact commands

```bash
uv run --all-extras pytest \
  packages/trove-perkeep/tests/test_runtime.py \
  packages/trove-perkeep/tests/test_ios_shortcut.py \
  packages/trove-tool-colours/tests/test_extract_colours.py \
  packages/trove-tool-ocr/tests/test_ocr.py

TROVE_TEST_PERKEEP=1 uv run --all-extras pytest \
  packages/trove-perkeep/tests/test_perkeep_contract.py

TROVE_TEST_CONTAINER=1 uv run --all-extras pytest \
  deploy/perkeep/test_sidecar.py

TROVE_TEST_CONTAINER=1 uv run --all-extras pytest \
  packages/trove-core/tests/test_container.py

uv run --all-extras pytest
uv run zensical build
```

## Evidence

The latest local acceptance run passed:

- Runtime, iOS, and tool acceptance units: 33 passed.
- Perkeep protocol contract: 39 passed.
- Perkeep sidecar and restore: 3 passed.
- Core, colour, and OCR container smoke: 3 passed.
- Full workspace suite: 599 passed with 42 skipped before the final
  isolation-only acceptance fix.

The dynamic private Docker network passed sidecar and contract tests without
fixed subnet overlap.

## Failures and rollback

No unresolved acceptance failure remained after the dynamic Docker network fix.

If a future run fails:

1. Preserve the disposable stack logs and no real collection data.
2. Stop all capture and Trove writers.
3. Restore Perkeep from the protected full-volume backup if needed.
4. Verify owner password, signing identity, blob download, search, records,
   claims, and a newly signed claim.
5. Record the failing check and do not bypass branch protection or CI.

See [Migration and rollback](migration-and-rollback.md) for the explicit
no-migration gate and rollback boundaries.
