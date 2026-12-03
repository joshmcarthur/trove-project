# Migration and rollback

This issue does not authorize real collection migration. It defines the
operator gate and rollback boundary for a later, separately approved cutover.

## Decision

**Migration status: not authorized.**

The implementation must not copy, transform, delete, or replace real
small-core collection data. The approved default is a clean Perkeep start.

No real collection copy is authorized or performed by this issue.
Small-core authority remains available until a separate migration issue
states a migration is authorized and approved.

No compatibility archive graph or Perkeep FactStore may be added to hide that
decision.

## Preconditions

Before a future migration or cutover:

1. Stop every capture and derive writer.
2. Back up both the small-core authority and the full Perkeep volume.
3. Verify Perkeep owner password and signing identity.
4. Verify blob refs, permanode counts, file schemas, claims, and search state
   on a disposable copy.
5. Obtain explicit operator approval for the migration scope.
6. Preserve the approved source, rollback point, and verification manifest.

Do not run a real migration while any of these checks is incomplete.

## Clean-start cutover

The clean-start cutover has no real collection copy:

1. Stop Trove and other writers.
2. Preserve the small-core backup and Perkeep restore point.
3. Start Perkeep independently through Caddy.
4. Start the Trove runtime if it is ready.
5. Verify discovery, signing, search, WebSocket, and direct capture.
6. Keep small-core authority stopped until the rollback decision is explicit.

The clean start does not claim that old collection data moved. It creates a
new Perkeep authority for captures made after the cutover.

## Rollback

Rollback has two supported forms:

### Return to clean Perkeep

Use this if cutover introduced a runtime or proxy failure without migration:

1. Stop Trove and all capture writers.
2. Restore the Perkeep full volume with
   `deploy/perkeep/restore.sh --confirm-clean-restore`.
3. Start Perkeep and verify owner password, signing identity, blob download,
   search, records, claims, and a newly signed claim.
4. Resume Trove only after verification passes.

The restore workflow is documented in the repository's
`deploy/perkeep/README.md` and `deploy/perkeep/restore.sh`.

### Return to retained small-core authority

Use this if a separately approved migration fails and rollback is permitted:

1. Stop Perkeep writers and Trove.
2. Preserve the post-cutover Perkeep backup.
3. Restore the retained small-core backup.
4. Verify the small-core archive, blob store, status, and capture flow.
5. Restore only the explicitly approved authority.
6. Do not start old and new writers together.

Small-core rollback is not an implicit authority migration. It requires the
same operator approval and verified rollback point as the original cutover.

## Verification record

A future migration issue must record:

- Source collection and backup identifiers.
- Counts for blobs, file schemas, permanodes, claims, and search records.
- Refs and signing identity for the verified copy.
- A checksum or ref manifest for representative content.
- Duplicate and ambiguous record handling.
- Operator approval and approval time.
- Rollback point and restore result.

No real collection counts or refs should be added here until a migration
issue is approved and a disposable verification copy is used.

## Explicit approval gate

A future migration issue must change the decision above to one of:

- **Approved clean start:** no real data copy.
- **Approved migration:** copy rules, verification, and rollback are explicit.

Until that approval exists, migration status remains **not authorized**.
