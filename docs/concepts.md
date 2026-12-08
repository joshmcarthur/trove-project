# Concepts

Trove uses Perkeep as the archive and thin policy/tool runtime.

## Permanodes

A permanode is the stable identity for a capture or derived record. A file
schema names the content blob and content type.

## Claims

Claims are signed Perkeep attributes. Trove uses multi-valued claims for
`trove-decision` and `trove-seen`. Duplicate claims are allowed only when
resolved state remains stable and provenance explains each copy.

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
