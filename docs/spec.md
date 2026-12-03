# Trove and Perkeep Specification

## Purpose

Trove is a thin, private observer and tool runtime over Perkeep. Perkeep owns
blobs, permanodes, claims, index, search, signing state, and archive recovery.
Trove owns bounded record context, policy decisions, tool selection, tool
execution, and derived claims.

## Capture

Captures are created in Perkeep. They carry a `trove-consider=true` claim when
eligible for policy observation. iOS and other clients write directly to
Perkeep. Trove does not provide a mandatory ingest endpoint.

## Record context

Policies and tools receive `RecordContext`, not raw discovery or search
payloads. It contains:

- record permanode ref;
- file-schema ref;
- whole-content ref;
- MIME type and filename;
- resolved attributes;
- canonical input fingerprint.

Missing or ambiguous `camliContent` fails explicitly.

## Observation and recovery

Trove observes Perkeep WebSocket messages as wake-up hints. It does not treat
the WebSocket stream as durable state.

For each policy identity, pending records satisfy:

```text
trove-consider=true AND NOT trove-seen=<policy identity>
```

Full, paginated Perkeep search is the authoritative recovery mechanism.
Reconnect, restart, and explicit redispatch use it.

## Decisions and tools

A policy is a name and version plus a catalog of declared tools. It returns zero
or more validated tool choices. Empty choices are a terminal no-op.

Tools declare their name, version, description, Pydantic options schema, and
optional installed dependency distributions. They receive bounded content and
must publish deterministic JSON results.

Tool entries are discovered from the `trove.tools` Python package entry-point
group. A derived image can add a tool package without changing core package
source.

## Provenance

Every Trove-derived claim includes stable provenance:

- policy and policy version;
- tool name and tool version;
- model and provider when a model ran;
- input permanode, file, content, and fingerprint;
- output refs;
- outcome and diagnostics;
- cost when reported.

Provider credentials and inline media bytes are not written to claims.

## Terminal state

Tool output is written first. The terminal `trove-decision` claim is written
second. The `trove-seen=<policy identity>` claim is written last.

Trove may publish duplicate claims. Duplicate state remains resolved when its
provenance and resolved output are stable.

## Derived tool examples

`trove-tool-colours` provides `extract_colours@1`.
`trove-tool-ocr` provides `ocr@1`.

The core image contains only Trove and Perkeep runtime packages. Optional native
tool dependencies remain in derived images.

## Operations

Perkeep remains available at `/` behind Caddy. Trove runs privately and has no
public route or mandatory auth endpoint. The Perkeep owner password is the only
application credential. Full-volume backup stops writers and protects the
password, index, blobs, config, and signing state.

Migration is not authorized by default. Real collection copy or deletion
requires a separate approval and rollback procedure.
