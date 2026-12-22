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
- file-schema ref, or no file ref for a URL-only capture;
- whole-content ref, or no content ref for a URL-only capture;
- MIME type and filename;
- resolved attributes;
- canonical input fingerprint.

Missing file content is valid only when the record has one valid HTTP(S) URL.
Missing or ambiguous file and URL shapes fail explicitly.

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
optional installed dependency distributions. They also declare whether they
require file content. A content-free tool may process a URL-only record. A
content-required tool fails explicitly for that record.

Tools receive bounded content and must publish deterministic JSON results.

The `trove-perkeep-runtime` monitor loads plugins from the `trove.plugins` entry-point
group. Decisions is one of them. See `docs/concepts.md`.

The `http` plugin (`trove-http`) runs one HTTP server. A package adds a WSGI app
with a `trove.http.mounts` entry point. The entry point names a callable that
takes the parsed arguments and returns `Mount(prefix, app)` values. It returns
none when its app is not configured, and the server stays off with no mounts.
The server puts `/trove` in front of every prefix, so one proxy rule reaches all
apps. MCP declares `/mcp` and is at `/trove/mcp`. A feed app would declare
`/feed` and be at `/trove/feed`, not under MCP.
The server authenticates nothing: each app must do its own authentication.

Tool entries are discovered from the `trove.decisions.tools` Python package entry-point
group. A derived image can add a tool package without changing core package
source.

## Provider-neutral decision contract

The provider-neutral model contract carries the policy identity, fingerprint,
input refs, declared tool catalog, and bounded normalized parts:

- text;
- image;
- video;
- PDF or text document;
- supported office or OpenDocument file;
- HTTP(S) URL.

URL-only records do not require `camliContent`. Verified file bytes may be sent
as base64. The content limit is 16 MiB. Unsupported MIME types and oversized
files fall back to metadata, URL, title, notes, MIME type, and filename.
Invalid UTF-8 text uses replacement characters and is still bounded. The
terminal decision records a model diagnostic for each fallback or truncation.

Providers implement the contract outside the core package. Provider requests
must treat capture text and media as untrusted data. Credentials, raw provider
responses, request media, and tool output are not written to runtime logs or
terminal claims. Terminal claims contain only bounded identities, refs,
diagnostics, and cost.

An optional provider package declares a `trove.decisions.providers` entry point.
The core runtime discovers the entry point by provider name, validates provider
configuration, builds the provider-neutral request, and passes the strict
provider result through `Policy.decide()`. Provider SDKs and credentials remain
outside the core image.

## Provenance

Every Trove-derived claim includes stable provenance:

- policy and policy version;
- tool name and tool version;
- model and provider when a model ran;
- input permanode, file, content, and fingerprint;
- output refs;
- outcome and diagnostics;
- cost when reported.

Provider credentials and inline media bytes are not written to claims. Model
diagnostics identify metadata fallback, normalization limits, and upstream
identities without including media.

## Terminal state

Tool output is written first. The terminal `trove-decision` claim is written
second. The `trove-seen=<policy identity>` claim is written last.

Trove may publish duplicate claims. Duplicate state remains resolved when its
provenance and resolved output are stable.

## Derived tool examples

`trove-tool-colours` provides `extract_colours@1`.
`trove-tool-ocr` provides `ocr@1`.
OCR output keeps the existing JSON text and region annotations in `result`.
It also publishes `ocrText` as `text/plain`, `annotatedImage` as `image/png`
for a single image, or `annotatedPage<N>` as `image/png` for each PDF page.

The core image contains only Trove and Perkeep runtime packages. Optional native
tool dependencies remain in derived images.

## Operations

Perkeep remains available at `/` behind Caddy. Trove runs privately and has no
public route or mandatory auth endpoint. The Perkeep owner password is the only
application credential. Full-volume backup stops writers and protects the
password, index, blobs, config, and signing state.

Migration is not authorized by default. Real collection copy or deletion
requires a separate approval and rollback procedure.
