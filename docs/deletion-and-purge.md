# Deletion and purge

Trove does not purge. In the Perkeep design, a logical delete claim hides a
record from normal search. It does not remove bytes. Only an administrator can remove bytes, and only outside Trove. Purge is
future work (see the [specification](spec.md) and [non-goals](non-goals.md)).

Perkeep is the preferred archive for a future Trove deployment. It is not
implemented in Trove yet. The current small-core store keeps blobs on disk and
has no purge. The Perkeep behaviour below comes from the evaluation spike
(#247), which tested Perkeep directly and not through Trove.

## What Trove says

Trove copy and agents say "hidden" or "deleted" for a logical delete claim.
They never say "purged", "erased", or "permanently deleted" unless an
administrator has confirmed removal outside Trove. A logical claim alone is
never a statement that bytes are gone.

## Logical delete

In the spike, a signed delete claim removed a capture from normal search. Its
raw content still downloaded with HTTP 200 afterwards
([#249 evidence](https://github.com/joshmcarthur/trove-project/issues/249#issuecomment-7330873986)).
Search hiding and byte deletion are different things. In Trove's model claims
are append-only history, so a delete claim does not erase earlier claims.

## Physical retention

The tested Perkeep filesystem storage refused a blob remove request with HTTP
403, and the blob still downloaded afterwards (#249). Purge is not supported
in that configuration. Enabling it is a separate security and retention
decision. Trove does not make it. The settled product decision is that logical
delete is enough and an administrator may remove underlying blob storage when
necessary
([#248](https://github.com/joshmcarthur/trove-project/issues/248#issuecomment-7331344258)).

Identical bytes share one blob identity (#247). One blob can back more than one
record.

## Backups

A stopped full-volume Perkeep backup holds blobs, index, configuration, owner
password and signing keys (#249). The sidecar runbook provides the exact
backup and clean restore commands. Because logical delete leaves the bytes in
storage, every backup taken after capture can retain deleted content.
Removing bytes from live storage does not change existing backups.

Treat every plaintext archive and every encrypted copy as secret state.
The operator owns encryption, 7-daily / 4-weekly / 12-monthly retention,
access and secure deletion. The small-core `trove backup` command
([getting started](getting-started.md)) copies only Trove's SQLite databases
and blob directory. It does not back up a Perkeep volume. Use the Perkeep
sidecar workflow for a complete Perkeep archive.

## Administrator checklist

Only the administrator does this, over the Tailscale-only access path (#248).
Use credentials that iOS and agent clients do not hold. Trove provides no
method for the removal step, and none was tested in #249.

1. Confirm a logical delete claim exists for the record.
2. List every blob to remove: the content, and any derived blobs you know of.
   Check whether another record shares each blob.
3. Stop Trove, the proxy, and Perkeep so no writer runs.
4. Remove the blobs from the underlying storage by a method you choose.
5. Decide what to do about each backup that holds the bytes.
6. Start the services. Request each removed blob by ref and confirm the
   response is not HTTP 200. Confirm normal search still behaves.
7. Record what you did outside Trove. Do not put refs, keys, or backup
   material in shared docs.

Not tested: whether the search index or derived caches keep content after
storage removal. Verify this yourself before telling anyone content is gone.
