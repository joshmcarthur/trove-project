# Small-core replacement inventory

This document is an inventory only. It does not authorize migration, deletion,
or removal of the small-core archive.

Status meanings:

- **Remove**: the small-core authority has a tested replacement or is no
  longer required.
- **Retain**: the surface remains useful without becoming archive authority.
- **Adapt**: keep the responsibility, but change its implementation or boundary.
- **Later evidence**: no removal or retention decision is proven yet.

## Archive and storage

| Surface | Evidence | Status | Replacement or next boundary |
| --- | --- | --- | --- |
| `FactStore` and `MemoryStore` | Small-core append-only models; no Perkeep protocol usage. | Remove | Perkeep permanodes, claims, and index. |
| `SqliteStore` | Small-core migration and SQL fact tables. | Remove | Perkeep index and claims. Do not migrate real data under this issue. |
| `BlobStore`, `MemoryBlobs`, `FileBlobs` | Blob identity and local storage implementations. | Remove | Perkeep blob upload, read, and content-addressed refs. |
| `Blob` model | Small-core blob metadata in SQLite. | Remove | Perkeep blob and file-schema refs. |
| `models/item.py`, `models/claim.py`, `models/link.py`, `models/activity.py` | Append-only item, claim, link, and activity graph. | Remove | Perkeep permanodes and signed claims. |
| `ClaimRank` and deprecation logic | Small-core current-value and rank calculation. | Remove | Perkeep claim state and explicit policy/seen claims. Do not recreate rank. |
| `Trove.current_values`, `Trove.live_links` | Read helpers over small-core rank and links. | Remove | Perkeep search and describe. |
| `Recorder` | Activity-scoped record and write lock. | Remove | Direct capture plus bounded `RecordContext`, `run_tools`, and `settle`. |
| `Trove.record()` | Entry point for the recorder. | Remove | Direct Perkeep capture and bounded policy tools. |
| `Item`, `Claim`, `Link`, `Activity`, `ClaimRank` | Small-core model names and rank resolution. | Remove | Perkeep permanodes and signed claims. No replacement rank model. |

## Scheduler and derivation

| Surface | Evidence | Status | Replacement or next boundary |
| --- | --- | --- | --- |
| `Scheduler`, `derive_worker`, reconcile loops | Queue-like process scheduling and successful-derive coupling. | Remove | WebSocket wake-up hints plus full paginated pending search. |
| `MAX_ATTEMPTS`, retry/backoff, in-flight state | Small-core durable derive execution behavior. | Remove | No durable queue; restart and redispatch use Perkeep search. |
| `Processor`, `ProcessorContext`, processor registry | Old processor and context graph. | Remove | `Tool`, `ToolInput`, `Decision`, and `RecordContext`. |
| `derive_result`, `derive_failure`, `Emit`, `Result`, `ResultLink` | Emitted item and graph application. | Remove | Deterministic tool output blobs and output claims. |
| `successful-derive` coupling | Activity outcome controls later scheduling. | Remove | Multi-valued `trove-seen=<policy identity>`. |

## Registries, configuration and process supervision

| Surface | Evidence | Status | Replacement or next boundary |
| --- | --- | --- | --- |
| `ServiceRegistry`, `CommandRegistry`, `EventBus` | Shared in-process registration and event delivery. | Later evidence | Keep only if a concrete runtime entry point proves it is required. |
| `PluginRegistry`, plugin manifests | Entry-point discovery and plugin setup. | Adapt | Keep package discovery where useful; replace processor registry and result graph. |
| `ConfigStore` and config migrations | SQLite plugin/config/token state. | Adapt | Keep non-archive configuration only; move secrets to protected local config. |
| Token and bearer auth services | Small-core HTTP token boundary. | Later evidence | No mandatory Trove auth is established by this inventory. |
| `trove run`, CLI status and activity commands | Small-core process supervision and read commands. | Later evidence | `trove-perkeep-runtime` health and explicit redispatch are the first replacement. |
| Docker/Compose supervision | Existing sidecar and runtime stack. | Retain | Keep Perkeep behind Caddy at `/` and Trove independent. |

## Capture and client surfaces

| Surface | Evidence | Status | Replacement or next boundary |
| --- | --- | --- | --- |
| Mandatory `/ingest/` endpoint | Small-core HTTP capture API. | Remove | iOS and Shortcut capture write directly to Perkeep. |
| iOS ingest bearer workflow | Existing app support. | Adapt | Keep client metadata and direct Perkeep authentication. |
| Shortcut ingest workflow | Existing Shortcut flow. | Adapt | Direct file/text/URL capture through Perkeep. |
| Wall and wall GraphQL result graph | Old item/claim/link presentation. | Later evidence | Perkeep search and thin clients; no compatibility wall graph. |

## Tools and derived work

| Surface | Evidence | Status | Replacement or next boundary |
| --- | --- | --- | --- |
| `trove-tool-colours` | #281 merged, derived HEIC image support. | Retain | Production derived tool package. |
| `trove-tool-ocr` | OCR derived package and native Tesseract image. | Retain | Production derived tool package. |
| Decision and provider-neutral contract | #324 merged. | Retain | `Policy`, `Decision`, bounded model input/output, and terminal provenance. |
| `trove-palette` processor | Small-core palette plugin. | Remove for archive graph | Retain only if its extraction logic is extracted into a focused derived tool. |
| `trove-pdf`, `trove-poster` processors | Small-core PDF/poster derivation. | Later evidence | Move to focused derived tools only with separate issues. |
| `trove-unfurl` processor | Small-core URL metadata derivation. | Later evidence | Move to a bounded URL derived tool only with separate evidence. |
| `trove-agent` processor | Small-core model-backed item filling. | Adapt | Replace item emission with provider-neutral tool selection and Perkeep claims. |

## Backup, restore and deletion

| Surface | Evidence | Status | Replacement or next boundary |
| --- | --- | --- | --- |
| Small-core SQLite and blob backup | Existing backup package and restore behavior. | Adapt | Perkeep full-volume stopped backup and restore. |
| Logical delete claims | Perkeep deletion documentation. | Retain | Search hiding without a physical-purge claim. |
| Administrator blob purge | Perkeep storage removal is not supported by the default sidecar. | Later evidence | Separate operator-only purge decision. |
| Backup signing keys and credentials | Perkeep backup/restore evidence. | Retain | Protected, encrypted backup containing full Perkeep volume. |

## Removal gate

The following are not authorized by this inventory:

- Copying or deleting real collection data.
- Removing Perkeep-independent capture or UI behavior.
- Dropping the old archive database before restore and acceptance evidence.
- Adding a compatibility `FactStore` over Perkeep.
- Recreating item/claim/link/activity/rank/reconcile/result graphs.

Issue #288 must explicitly decide migration and rollback.
Issue #290 must prove production-shaped Perkeep-backed acceptance.
Issue #291 may remove only surfaces with a tested replacement and rollback point.
