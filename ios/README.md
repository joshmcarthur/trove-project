# iOS capture

The Trove app and Share extension capture directly to Perkeep. They do not
call `/ingest/` and do not use Trove bearer tokens.

## Configure

Open Trove on iOS. Enter the Perkeep origin and owner username. Enter the owner
password and select Save. The app saves the password in the shared device
Keychain. It saves the origin and username in App Group settings.

Use an HTTPS Tailscale origin for a real device. HTTP origins are allowed only
for `localhost`, `127.0.0.1`, and `::1`. This supports the loopback sidecar
and the simulator.

## Capture

The Share extension accepts URLs, text, images, movies, and files. Text shared
as a strict HTTP(S) URL is handled as a URL. Text and image URL fetches may be
captured with their original URL metadata. Unsupported or failed URL fetches
do not create a capture.

The client discovers Perkeep, uploads 1 MiB content chunks, creates a file
schema blob, creates a new permanode, and adds capture, provenance, and
metadata claims. A failed later claim leaves the append-only Perkeep state
unchanged.

The Shortcut uses the `CaptureToTroveIntent` App Intent in the app. Re-import
`Capture.plist` after updating the app. If the plist does not import on a
device, add the "Capture to Trove" App Intent by hand.

The intent takes `File`, `Text`, `URL`, `Title`, `Notes` and `Kind`. It uses
the first of `File`, `Text` and `URL` that is not blank. `URL` is kept as
metadata when `File` or `Text` is used. Text that parses as a JSON object or
array is stored as `shared-data.json` (`application/json`). Other text is
stored as `shared-text.txt`. A Shortcuts Dictionary passed to `File` is
expected to arrive as JSON. This is not yet checked on a device.

Shortcuts captures add these claims to the permanode, next to `title` and
`notes`:

- `source`: always `shortcuts`.
- `kind`: the `Kind` parameter, when set.
- `device`: the "Device name" setting, when set. It is stored in the App Group
  settings, not in Keychain.

Blank values write no claim. The client never accepts `camliContent` or
`trove-*` names as claims.

## Security

The owner password is the only iOS Perkeep credential. It is never source,
plist, log, or UserDefaults state. The app and Share extension use the shared
Keychain access group. Existing `ingestBaseURL` and `ingestToken` values are
removed when settings load.

This deployment is owner-only. Do not give the owner password to a restricted
agent or a shared device.

## Verify

```bash
cd ios
xcodegen generate
```

Run XcodeBuildMCP build and tests for the `Trove` scheme on an iOS simulator.
The unit suite checks origin validation, strict URL text detection, capture
refs, claim filtering, JSON text inference, empty files, missing
configuration, and Shortcut/Perkeep integration.
