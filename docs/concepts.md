# Concepts

Trove uses Perkeep as the archive and thin policy/tool runtime.

## Permanodes

A permanode is the stable identity for a capture or derived record. A file
schema names the content blob and content type.

## Claims

Claims are signed Perkeep attributes. Trove uses multi-valued claims for
`trove-decision` and `trove-seen`. Duplicate claims are allowed only when
resolved state remains stable and provenance explains each copy.

## Plugins

The `trove-perkeep` core owns the node monitor and the plugin interface. The
`trove-perkeep-runtime` script opens one Perkeep watch per distinct query and
delivers each record that enters a query's result set to the plugins that
subscribed to it. A plugin is a `Plugin` object declared under the
`trove.plugins` entry-point group. It can add CLI flags, stay inert when it is
not configured, and declare subscribers (a query plus `handle` and `removed`
callbacks) and services. A `fatal` subscriber's error restarts the monitor, as a
decision error does. Any other subscriber's error is logged and its batch is
retried. A subscriber may also declare `held`: the refs it already holds with
each record's `modtime`. The monitor then loads no record that is unchanged,
loads again one whose `modtime` moved, and passes `removed` the held refs that
left the set while it was down. `trove-decisions` is the first plugin.
`trove-search` is the second. It keeps a disposable SQLite and sqlite-vec index
of `embed@1` outputs for records that decisions have finished, and is inert
unless `TROVE_EMBED_MODEL` is set.

A watch reports records entering or leaving a result set, not attribute
changes on a record that stays in it. A `removed` callback can also miss refs
when the monitor restarts, so a plugin must not rely on it alone.

## Tools

Tools belong to decisions. The `trove-decisions` package owns the tool
contract and the two extension-point groups, so core does not know about tools:

- `trove.decisions.tools`: installed tool packages (`trove-tool-*`).
- `trove.decisions.providers`: optional decision model providers.

A tool receives one bounded `RecordContext`, typed options, and whole content
within the existing content limit.

## Policy

A policy is a name and version with a catalog of tools. It returns zero or more
validated tool choices. No-op decisions are terminal. Policy completion uses
`trove-seen=<policy identity>`.

## Observation

WebSockets are wake-up hints. Full, paginated Perkeep search is authoritative
recovery. Trove does not require an event journal or durable queue.
