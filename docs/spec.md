# Trove Collector — System Specification

## Purpose and scope

Trove is a self-hosted, single-user collector. It stores files and links as
typed, linked items. Originals remain unchanged. A wall lets the owner review
the collection, and optional processors add information to it.

The design follows Home Assistant's integration model: a small core provides
registries, services, storage, and an event bus. Plugins provide interfaces
and processors. The [roadmap](roadmap.md) lists work that is not yet built.

## Design principles

- **Facts are append-only.** Items, claims, and links retain their activity
  provenance. Blob records are content-addressed. Originals are never modified.
- **Rank, then recency.** Preferred claims outrank normal claims. A newer
  normal claim cannot override a preferred human correction.
- **One write path.** Services and processors use the recorder to create
  facts within activities. Core read commands apply the resolution rules.
- **Small core.** Use the standard library and existing registries before
  adding infrastructure. Plugins carry their own dependencies.
- **Personal software.** One person runs one installation on one server.

## Data model

The fact store contains five append-only tables:

| Fact | Purpose |
| --- | --- |
| Item | Stable identity and type of a capture or emitted item. |
| Blob | SHA-256, size, and content type for content-addressed file bytes. |
| Claim | A JSON value at a path on an item, with rank and provenance. |
| Link | A relation between items, or a retraction of a prior relation. |
| Activity | Agent, context, timing, outcome, and optional parameters and cost. |

An ingest activity creates a capture item. A processor can emit items linked
to the source with `derived_from`. File metadata is stored as claims. A claim
can refer to a blob with `$blob`.

The core resolves claims by rank and recency. Deprecated claims hide matching
values. Links remain live until retracted. SQLite triggers prevent updates and
deletes on fact tables. The recorder validates claims for registered types
and appends facts as one activity.

The command-line server stores facts in `data.sqlite3`, plugin configuration
and hashed tokens in `config.sqlite3`, and file bytes under `blobs/`. Both
databases use numbered SQLite migrations. The core also provides in-memory
fact and blob stores for tests and embedding.

## Core and plugins

The `Trove` object owns the event bus, service and command registries, fact
and blob stores, configuration store, plugin registry, type registry, and
scheduler. A `Context` carries the caller, scopes, and identifiers through
service calls and activities. Code-declared types use Pydantic models;
`describe()` exposes their generated schemas.

Each plugin package exposes a `manifest.json` and a `setup(trove, entry)`
function. Trove discovers installed packages through `trove.plugins` entry
points and local plugins under `plugins/`. A config entry can disable a
plugin. A plugin with a missing or disabled dependency is disabled.

The manifest kind controls setup failure handling, not installation. A core
plugin setup failure stops plugin loading. A built-in or optional plugin setup
failure is isolated. The default project's dependencies determine which
packages ship in a normal install; optional packages use named install extras.
`trove run` requires HTTP, but the registry does not check that every core
plugin is installed.

| Plugin | Kind | Default install | Role |
| --- | --- | --- | --- |
| http | Core | Yes | HTTP transport required by `trove run`. |
| token_auth | Core | Yes | Authenticates HTTP requests. |
| ingest | Core | Yes | Captures files and links. |
| wall | Built-in | Yes | Provides the item review page. |
| agent | Optional | No (`agent` extra) | Extracts typed values with an AI model. |
| archive | Optional | No (`archive` extra) | Saves a web archive of a link. |
| palette | Optional | No (`palette` extra) | Extracts representative image colours. |
| pdf | Optional | No (`pdf` extra) | Renders PDF pages as images. |
| poster | Optional | No (`poster` extra) | Extracts a video poster image. |
| unfurl | Optional | No (`unfurl` extra) | Extracts link titles and preview images. |

An installed optional plugin loads by default unless its config entry disables
it. Backup is a package, not a plugin. `trove-fetch` is a library used by
archive and unfurl. `trove-perkeep` holds the Perkeep protocol client, the
bounded `RecordContext` that maps a capture permanode and its file, and the
policy decision boundary. A policy has a name, a version and a catalog of
declared tools. Trove validates its output into zero or more known tools with
typed options; zero tools is a valid no-op. `run_tools` then runs each chosen
tool over the record's content, read within 16 MiB through Perkeep's download
helper. It uploads the result as a canonical JSON blob and adds its ref to the
record as `trove-output-<tool>`. The blob holds the tool, version, input refs,
input fingerprint, options and result, so a retry of a deterministic tool
yields the same ref. A retry fetches the content and runs the tool again, but a
ref the record already claims is not claimed twice. The content must hash to the
record's `wholeRef`, so a cut-off download is never published. Content over
16 MiB fails every chosen tool. After four overrunning tools that are still
running, no further tool starts and the later tools are `deferred`. A tool
failure, a result over 1 MiB or a 60 second timeout is returned as state and
writes nothing. A tool that overruns is not killed, because there are no
isolated workers.

`settle` then publishes the terminal state as two multi-valued
`add-attribute` claims, in this order: `trove-decision`, then
`trove-seen=<policy>@<version>`. The decision value is bounded canonical JSON:
policy, version, producer, model, reason, outcome (`no-op`, `success` or
`failed`), input refs, input fingerprint, each tool's version, status and
output ref, diagnostics for failed tools, and cost. The caller that ran a model
passes the model and cost to `settle`. They are not in the deterministic output
blobs. A `failed` or `timeout` tool is terminal for that policy version, and a
`deferred` tool is not: nothing is written, and the record stays pending. A
worker calls `recover_seen` first. If the record already has a decision for
this policy and input fingerprint, it writes only the missing `trove-seen`
marker and stops. Otherwise it calls the policy, `run_tools` and `settle`. `trove-seen` is scoped to the policy identity, not the input, so a capture
edited while its tools ran is not reprocessed under the same version. A new
policy version has a new identity, so the record re-enters the pending search
and the earlier decisions stay. Two workers can write equal claims. The decision
carries the fingerprint and policy that explain each copy, and the resolved
record does not change. Normal recovery skips already-complete work; an explicit
`force=True` rerun bypasses recovery and appends a fresh decision and seen
claim. If a forced rerun defers, stale matching decision and seen claims are
removed so the record remains pending. It does not use Trove models, and no
runtime package uses it yet.

`trove-tool-colours` is a separate package that holds the first packaged tool,
`extract_colours@1`. It depends on `trove-perkeep`, Pillow and pillow-heif. The
core `trove-perkeep` package does not, so a core image runs without Pillow and
a derived image adds this package. The tool decodes JPEG (including MPO), PNG,
GIF, WebP and HEIC, and reads only the first frame. It checks the stored
size before decoding and rejects images over 64 million pixels, other formats,
and modes such as 16-bit grey. It scales the image so the long side is at most
256 pixels, composites transparency over white, and quantises with median cut.
The result lists up to `limit` (1 to 32, default 5) hex colours with pixel
counts of that sample, sorted by count and then hex. The same bytes and options
give the same output blob. EXIF orientation is not applied and ICC profiles are
ignored. Decoding is not memory-bounded by the scaling: a 48 megapixel HEIC
peaked near 560 MB resident in measurement, and a 64 megapixel PNG near 260 MB.
The output also depends on the locked Pillow, libjpeg and libheif versions, so
install a derived image from `uv.lock`. Importing the package registers the
HEIF opener in Pillow's process-wide registry. A derived image can install the
package, and the runtime discovers it through the `trove.tools` entry-point
group. It does not select or run the tool automatically; the terminal decision
and `trove-seen` claims for a run are still #276.

## Derived tool images

The core image contains `trove-perkeep` and `trove-perkeep-runtime`. It does not
install tool dependencies. A derived image starts from the exact core image
and adds one or more Python packages:

```dockerfile
ARG TROVE_CORE_IMAGE=trove-core:local
FROM ${TROVE_CORE_IMAGE}

USER root
WORKDIR /app
RUN uv sync --frozen --no-dev --package trove-tool-colours

USER trove
WORKDIR /var/lib/trove
```

A tool package declares its `Tool` object under the `trove.tools` Python
package-entry-point group. The entry-point name must match the `Tool.name`.
The runtime loads and validates this catalog without selecting or running tools
automatically. Policies may use the discovered catalog later.
Tool declarations may name installed dependency distributions. Output blobs
and terminal `trove-decision` claims include resolved installed versions for
those dependencies.

Pin the core image by digest and install derived dependencies from a locked
environment. Derived files and native dependencies must remain in the image;
do not copy core package source or signing configuration into the derived
image. The derived process uses the same non-root UID/GID and `/var/lib/trove`
work directory as core.

The `ocr@1` derived tool uses the same entry-point contract. It accepts
bounded JPEG, PNG, GIF, WebP, HEIC and PDF records. It returns canonical text,
region coordinates, confidence, Tesseract engine version and language-pack
metadata. It runs locally; provider credentials are not required. The derived
image installs Tesseract and language packs, while the core image remains free
of OCR dependencies.

## Provider-neutral decision model

The model decision boundary is provider-neutral. It does not contain provider
SDK types, HTTP endpoints, credentials, or retry policy.

`DecisionModelInput` contains a policy identity and version, record fingerprint,
bounded input refs, the declared tool catalog, and normalized parts:

- `TextPart` for bounded text.
- `ImagePart` for one image ref or inline base64 data.
- `DocumentPart` for one PDF, text, markdown, HTML ref, inline text, or inline data.
- `URLPart` for HTTP or HTTPS metadata.

`DecisionModelOutput` contains zero or more choices from the existing tool
catalog and a required reason. `DecisionModelResult` adds provider, model,
optional cost, and diagnostics.

`DecisionModel.decide()` builds the bounded request, calls a caller-supplied
completion function, validates the result, and sends strict tool choices
through the existing `Policy.decide()` boundary. Provider credentials stay in
the completion function and are never written into a decision claim.

`settle()` accepts optional `provider`, `model`, and `cost` metadata. The
terminal `trove-decision` claim records provider, model, policy, tool, input,
fingerprint, output, diagnostics, and cost. Inline media bytes and credentials
are not written to claims.

`redispatch_policy` is the explicit recovery runner for an offline or restarted
Trove process. It uses the authoritative pending search normally and an
all-considered-capture search for `force=True`. Optional title text filters
selected records. The result reports selected, skipped, succeeded and failed
record refs, and malformed or failed records do not stop later redispatch work.

## Derivation

Plugins register processors with a name, version, input pattern, output types,
and run function. The scheduler listens for new items and reconciles existing
items on startup. It uses activities to identify work that needs a successful
derive at the current processor version. It deduplicates pending and running
work.

A scheduler thread coordinates jobs. Each job runs in a spawned process with
a timeout; the parent records its result. Transient failures retry with
backoff. Permanent failures and exhausted retries remain failed activities.
`trove status` shows recent failures and plugin states. The registry checks
processor cycles when plugins load.

The optional agent sends an item and registered type schemas to an
OpenAI-compatible endpoint. It records the model, prompt hash, and reported
cost with the result. The optional palette processor extracts colours without
the agent. See [getting started](getting-started.md) and the
[README](https://github.com/joshmcarthur/trove-project#optional-plugins) for
installation and configuration.

## Interfaces and authentication

The HTTP plugin uses Falcon and waitress. It listens on `127.0.0.1:8123` by
default. `trove token create` creates a named bearer token with either
`read:all` or `write:capture` scope. The token is printed once; only its hash
is stored. `trove token list` and `trove token revoke` manage tokens.

| Interface | Access |
| --- | --- |
| `/ingest/` | Public capture page; POST requires `write:capture`. |
| `/wall/` | Public page and assets; reads require `read:all`. |
| `/api/command` | Authenticated read commands. |
| `/api/blobs/<sha>` | Blob reads require `read:all`. |
| `/api/subscribe` | Server-sent activity events require `read:all`. |

The iOS Shortcut and share extension capture directly into Perkeep. They use
the Perkeep owner password in the shared Keychain and never use a Trove bearer
token or `/ingest/`. URL shares retain URL metadata. URL bytes are fetched in
the iOS app only when text or image content is supported; the URL metadata-only
case remains available to other Perkeep clients. Use Tailscale HTTPS and a
private network or firewall for the owner-only Perkeep service.
Trove does not provide an OAuth server or passkey sign-in.

## Operations and dependencies

`trove run` starts the HTTP server and scheduler. `trove status` shows plugin
states and failures. `trove claim` adds a preferred claim. `trove backup`
creates a tar archive of both databases and the blob directory. Stop Trove and
all other writers before backup: the databases are copied separately. The
backup package provides a safe restore helper.

The core uses Pydantic and the Python standard library. The HTTP plugin uses
Falcon and waitress. The wall uses vendored Preact and htm modules. Optional
plugins bring their own dependencies. The workspace uses Python 3.13 and uv.
See [getting started](getting-started.md) for commands and container use.

## Risks and future work

If the agent uses a cloud endpoint, it sends item information and image content
to that provider. A stale AI claim remains current until replaced or hidden.

MCP, embeddings, regions and crops, proposals, purge, Telegram, and device
registration are future work. See the [roadmap](roadmap.md) and
[non-goals](non-goals.md).

## Background

Trove replaced an earlier Go event-journal design with append-only facts and
Python plugins. A later Django prototype was not shipped. The current design
uses the small core instead; no Django configuration import or collection
parity is required.
