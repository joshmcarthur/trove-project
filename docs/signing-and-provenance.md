# Signing and producer provenance

Trove uses Perkeep signing for the claims it publishes. This policy applies to
claims created by Trove, including captures and derived values.

## Supported signing model

Use the owner signing key as the claim signer. This is the visible and
operationally supported model for Perkeep v0.12.

The owner signing key must remain in the Perkeep volume. It must not be copied
into source control, logs, backups exported to unprotected storage, or routine
application configuration. The public key blob ref may be recorded and shared
because it identifies the signer but does not expose the private key.

An HTTP credential identifies who may call Perkeep. It does not identify who
created a claim. Each claim must carry explicit Trove producer metadata.

## Required producer metadata

Set these attributes on every Trove-derived claim, except the
`trove-output-<tool>`, `trove-decision` and `trove-seen` attribute claims
described below:

| Attribute | Meaning |
| --- | --- |
| `trove-producer` | Producer class: `human`, `tool`, or `agent`. |
| `trove-tool` | Tool or application component that created the claim. |
| `trove-model` | Model identifier. Required for model-backed agent claims. |
| `trove-provider` | Provider identifier. Optional; provider credentials are never recorded. |
| `trove-policy` | Stable policy or processing identity. |
| `trove-policy-version` | Version of the policy or processing rule. |

A tool output claim is one `trove-output-<tool>` attribute on the capture
permanode, so it cannot carry these attributes. Its provenance is the output
blob (tool, tool version, input refs, input fingerprint, options). The blob
records no policy, policy version or model. The attribute is multi-valued, and
the output blob is not signed on its own, so the claim's signer is the only
attestation. The current output is the one whose blob matches the record's
current input fingerprint and the tool's current version. When a tool reads
results from earlier tools in the same decision, its envelope records those
tools' output refs under `outputs`.

`trove-decision` and `trove-seen` are also multi-valued attribute claims, so
they cannot carry per-claim attributes either. The `trove-decision` value is
canonical JSON that holds the producer metadata: `policy` and `policyVersion`
(`trove-policy` and `trove-policy-version`), `model` (`trove-model`, null when
no model ran), `provider` (provider identifier, null when no provider ran),
`producer` (`agent` when a model ran, otherwise `tool`), the
tools with their versions (`trove-tool`), the output refs, the input refs and
fingerprint, the outcome, diagnostics and cost. It is written after the outputs
it lists. The model is not part of `Policy`; the caller that ran it passes it
when the decision is written. A `trove-seen` value is the policy identity
(`<policy>@<version>`), and the decision with the same identity and input
fingerprint is its provenance. It is written last. A matching decision without
the marker is finished by writing only the marker.

Tool and model metadata are component identities, not secrets. Use stable,
human-readable values. Changes to policy behavior require a new policy
identity or policy version so that duplicate claims remain explainable.

The issue or run that caused a claim may also be recorded outside the core
claim attributes when an operator needs audit context. The core attributes
above are the minimum supported provenance.

## Owner fallback and agent identity

Owner-signed claims with `trove-producer=agent` are visible through normal
Perkeep search and describe paths. This is the fallback for agent claims.

This fallback is not cryptographic proof of agent identity. The owner key signs
the claim; the producer attributes are metadata from Trove. Do not describe
owner-signed agent claims as cryptographically separate agent signatures.

A separate agent signing ring is experimental only. Perkeep v0.12 signed claims
from a separate key, but normal owner-filtered claim and attribute searches did
not expose the agent-signed value. Trove will not rely on a separate signer
until normal discovery, search, describe, and UI behavior is proven.

## Human corrections

A human correction is a preferred claim. It must use:

- `trove-producer=human`
- the human tool or client identity in `trove-tool`
- the active policy identity and version in `trove-policy` and
  `trove-policy-version`

The normal latest-claim resolution is sufficient for the proven Perkeep
workflow. A later human owner-signed value replaces an earlier agent-labelled
value. Trove does not provide a separate rank resolver.

## Credentials and access

Perkeep v0.12 supports an owner `userpass` credential and a separate `vivify`
password. The vivify password is not a secure restricted iOS key. Discovery
with vivify returns an authentication token that escalates to operations that
the basic vivify credential cannot call directly.

Do not use vivify credentials for untrusted clients. A production deployment
needs a newer scoped access-key mechanism or a trusted external credential
boundary.

The Perkeep proxy must not synthesize authorization or bypass Perkeep
authentication.

## Duplicate claims

Producer metadata explains why equivalent claims exist:

- tool and model fields identify components;
- policy identity identifies the processing rule;
- policy version distinguishes behavior changes;
- claim recency distinguishes later results;
- human corrections remain distinguishable through
  `trove-producer=human`.

Duplicate claims do not require deletion. Preserve their provenance and resolve
the current value through normal Perkeep claim resolution.

## Observation and recovery: bounded duplicates

The pending search `trove-consider=true AND NOT trove-seen=<policy identity>`,
followed through every `continue` page, is the only authority for what needs
work. A WebSocket message is a wake-up hint. It can repeat, arrive late, be
capped by its search limit, or be lost with the connection. Never treat a
message, one page, a recent-time window or a blob-ref order as complete.

Duplicate work is bounded and accepted:

- each worker dispatches a pending record once per search pass;
- a reconnect delivers still-pending records once more on the new connection;
- two workers that both observe a record before either writes `trove-seen` both
  dispatch it. The multi-valued marker then resolves to one policy identity;
- a tool output claimed without a `trove-seen` marker leaves the record pending.
  A retry reuses the output and writes only the missing marker;
- `trove-seen` does not invalidate on later input claims. A new policy
  identity reprocesses a record. An explicit force rerun bypasses terminal
  recovery and appends a fresh decision and seen claim (#277).

The Perkeep contract tests in `packages/trove-perkeep/tests/test_perkeep_contract.py`
check this against the pinned sidecar.

## Key protection and verification

Private signing rings belong only in protected Perkeep state. Operators must:

1. prevent private-key export and world-readable storage;
2. include signing state in protected backup and restore operations;
3. verify that restores preserve signing continuity with the automated sidecar
   restore drill or the exact documented checks;
4. treat backup material as secret state;
5. rotate or replace keys through an explicit, documented procedure.

Public key refs are safe to publish. Tests must verify:

- the public ref is discovered and valid;
- the sign handler is origin-relative;
- private key material is never returned by discovery or application APIs;
- signed claims resolve through normal search and describe;
- owner-signed producer metadata survives upload and resolution;
- a human correction is visible after an agent-labelled claim.
