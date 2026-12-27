# vsFS Bonjour handoff for Windows 11 and Mac

The [two-machine benchmark](../macos/Bonjour-vs-SMB.md) covers both transfer directions, the managed Windows runner’s limitations, adapter selection and automatic fallback. The shared source is in [peer](../peer/). Both adapters use one ABI, one discovery name and one authenticated transport. Windows integration belongs in the Windows WinFsp and GUI clients. The Mac implementation lives under [macos](../macos/). Keep sharing **off by default**. Only enable it after pairing two devices authorized for the same SMB library.

## Windows artifacts

For this Mac pairing, use the [Windows initiator build](../peer/dist/windows-amd64-initiator/vsfs-peer.dll) with the paired Mac on 0.4.1 or later. Windows looks up only its paired Mac and starts the connections. The Mac can read from Windows over the authenticated reverse streams. The initiator does not register a service or open an inbound TCP listener. At least one peer must advertise. Two initiators cannot find each other.

| Windows x64 development build | SHA-256 of `vsfs-peer.dll` | Build option |
| --- | --- | --- |
| [Windows initiates](../peer/dist/windows-amd64-initiator/SHA256SUMS) | `fc007a9663d4495ee42ec2e06fe11aa7b08aca77052b1234aa6fb05511eae428` | `-tags vsfs_initiator` |
| [Both sides advertise](../peer/dist/windows-amd64-recovery/SHA256SUMS) | `2d2afc9ac45188a49810c6b0081e082b9b37f417d9afe54a7acfd0bec72d304c` | Default |

The [desktop retest](Bonjour-Desktop.md) used the installed build 11 Mac and the signed-in Windows WinFsp backend with the updated initiator DLL. It passed all three restarts, SMB fallback and both transfer directions. Windows checked all six exports and reopened a temporary CurrentUser DPAPI identity. Both unsigned development DLLs have the same generated C header. Only the initiator was installed. The [earlier laboratory runs](Bonjour-Recovery.md) used isolated providers. The previous DLLs remain under [build 10](../peer/dist/0.4.1-build10/).

The desktop [WinFsp adapter](../crates/vsfs-fixture/src/peer.rs) now accepts only the initiator DLL matching its [compiled SHA-256](../crates/vsfs-fixture/initiator.sha256). The two-way build remains available for separate development tests. Both use the same ABI. Reserve `vsfs_fixture` and `vsfs_lanbench` for tests.

Use [Install-Peer.ps1](../scripts/Install-Peer.ps1) with `-Build` from the Windows project to stage and verify the backend, install the matching DLL and keep a backup. Run `target\bonjour\release\vsfs-library.exe --check-peer` to check the installed pair. A successful load verifies six exports. Pairing and file reads also require a signed-in account with working CurrentUser DPAPI and access to the same SMB folder as the Mac. See [Windows results](bonjour-windows-results.md).

### Earlier artifacts

The [heartbeat test DLL](../peer/dist/windows-amd64-heartbeat/vsfs-peer.dll) has SHA-256 `30a52279bb1b36a76e84e2f1377a2df609b598c76d1f7a9bae7428fca0b32afe`. The six `VsPeer` exports and generated C header match the previous development build. [Build checksums](../peer/dist/windows-amd64-heartbeat/SHA256SUMS) cover the DLL, header and notices. Cross-compiled on Mac with the normal Windows identity provider. The [two-machine heartbeat tests](Bonjour-Heartbeat.md) passed with native Windows providers and the signed Mac app. In the Windows runner both isolated calls to the normal DLL’s `VsPeerID` returned zero. CurrentUser DPAPI and full WinFsp user-profile pairing still need interactive desktop validation. Keep this unsigned build in a separate local test directory.

The previous development DLL has SHA-256 `3ed61c8108139d8766d9d1ab7413d87166de0a6162d5ccecfcab7f53130318c9`. It seals the Windows identity with CurrentUser DPAPI before atomically publishing the record. See the [Windows verification log](bonjour-windows-results.md) for earlier binaries and test scope. The loopback-only DLL under `test-windows-amd64` uses process-only test identities. Never install it or ship it in a release. See [Mac setup](../macos/README.md#optional-bonjour-peer-cache).

- [Windows x64 DLL](../peer/dist/windows-amd64/vsfs-peer.dll), [generated C ABI](../peer/dist/windows-amd64/vsfs-peer.h), [checksums](../peer/dist/windows-amd64/SHA256SUMS) and [licenses](../peer/NOTICE.txt) are in the shared workspace. The DLL is a local development build. It has no Authenticode signature. Build outputs are excluded from Git.
- Verify SHA-256 against the provided build record before copying the DLL. Package it beside the opted-in backend. Use the fully qualified path and a restricted Windows DLL dependency search path. Never load a DLL from a cache, NAS, current working directory or untrusted PATH. Keep the Go library loaded for the process lifetime.

## Rebuild an initiator candidate

The release target is 64-bit Windows 11. Build with Go 1.26 or later, CGO enabled and a 64-bit MinGW-w64 C compiler. The Rust host can still use MSVC. This PowerShell example keeps a new candidate separate from the pinned package. A different build requires independent verification and a matching backend build before deployment.

```powershell
Push-Location peer
try {
    $env:CGO_ENABLED = "1"
    $env:CC = "x86_64-w64-mingw32-gcc"
    go mod verify
    if ($LASTEXITCODE) { throw "Dependency verification failed" }
    go test ./...
    if ($LASTEXITCODE) { throw "Transport tests failed" }
    New-Item -ItemType Directory -Force dist/initiator-candidate | Out-Null
    go build -mod=readonly -trimpath -buildvcs=false -tags vsfs_initiator -ldflags="-s -w" -buildmode=c-shared -o dist/initiator-candidate/vsfs-peer.dll .
    if ($LASTEXITCODE) { throw "DLL build failed" }
    Get-FileHash -Algorithm SHA256 dist/initiator-candidate/vsfs-peer.dll
} finally { Pop-Location }
```

## Adapter contract

The [C entry points](../peer/api.go) borrow buffers for the duration of a call. Use the generated header for exact types. Every string is NUL-terminated UTF-8. All failures fall back to the regular SMB path. A read must remain possible when discovery, the peer library or the other device is unavailable.

1. Call `VsPeerID(hot, cold, out65)` only when the user asks for a pairing ID. The public ID is 64 hexadecimal characters plus NUL. Use identical absolute root spellings for this call and start. Pairing is reciprocal. Exchange the public IDs through a trusted channel. Changing either root or removing a pairing requires a fresh check. Never exchange the private device file. Windows uses current-user DPAPI.
2. When the user has opted in, call `VsPeerStart(hot, cold, cleanSessionPath, otherPublicID, 0)`. The return is a 64-bit handle, or zero for unavailable. Only use the active clean session under HOT. Never give the DLL a pending tree, an entire HOT root, a partial file or a path selected by a network client. Fixture flag 1 is reserved for loopback tests.
3. Try the local cache first. Inside a clean SMB fill, hold the existing authorized SMB source handle, preserve path guards and check the live version. Use slash-separated relative paths with original case, file size, last-write time and creation time as exact unsigned Windows FILETIME ticks. No local drive letters, inode numbers or machine-specific cache keys go into the cross-machine version token.
4. Call `VsPeerFetch(handle, relative, size, lastWrite, creation, offset, dst, n)` for up to 4 MiB at a 512 KiB boundary, using a multiple of 512 KiB or the exact final tail. Return 1 means a complete validated range. On 0, read that same offset and byte count from the held SMB handle. Use positional reads or explicitly seek after every peer hit. A peer hit does not advance the SMB handle. Recheck the source and the path after filling, before committing the clean file. Preserve quota and all existing validation.
5. For **direct SMB** bytes call `VsPeerLearn(handle, relative, size, lastWrite, creation, offset, finalCleanObjectKey, src, n, elapsedReadNanoseconds)`. Windows keys use the existing `obj-number-index-creation-write-length` format. The final key must stay absent until the verified local rename. Never learn pending, partially written, unverified or peer-supplied data. The provider reads from the final object, opens COLD only to verify access and the current version, and compares the bytes with the fill-time hashes.
6. `VsPeerStats(handle, out6u64)` reports live TLS connections, received file bytes, served file bytes, peer misses, bypasses and failures. Several connections can belong to one paired device. Stop with `VsPeerStop(handle)` on eject, including failed mount paths. Disable or unpair without deleting any cached files.

## Heartbeat behavior

Keep using `VsPeerStats`. Its first counter counts authenticated sockets with activity in the last 30 seconds. Read the counter live. An old display value does not authorize a transfer. A fresh discovery record alone never qualifies a connection. One idle socket is checked 450 ms after the previous check finishes. The deadline is 650 ms. A lost socket triggers a concurrent check of the other idle sockets. Busy streams remain with their readers. A successful authenticated reply renews the timestamp. When the last socket disappears, targeted discovery restarts immediately subject to a one-second spacing limit. After two minutes offline the interval increases to two seconds. The file-read path discards stale sockets locally, including after laptop sleep or a clock rollback, and returns a bypass when no eligible socket remains. Reconnection needs a new authenticated ping. No wire or exported function signature changed.

Each failed file transfer falls back to SMB. After a fresh heartbeat on a different stream, another file can use Windows after 300 ms for the first failure and 600 ms for the second. Three consecutive failures keep the full three-second delay. Failed integrity checks still quarantine the peer for a minute. The [recovery tests](Bonjour-Recovery.md) include two deliberate interruptions in a row during Windows transfers.

This applies to the paired clean cache. Keep that cache independent of [HA replica recovery](HA.md). The [portable tools](../peer/dist/ha/vsFS-HA-0.4.1.zip) include `vsfs-ha-windows-amd64.exe` with a read-only recovery client. The WinFsp mount does not yet use these backups. Any future integration needs a local durable queue, SMB source verification, and the same access, heartbeat and agreement rules described in the HA guide.

## What to test on Windows

- In a disposable local copy run `go test -mod=readonly -count=1 -run TestStaleBonjourDoesNotFetch .` from `peer` with the Windows cgo toolchain. After leaving a machine offline for longer than 30 seconds, verify the connection counter returns to zero and reads bypass to SMB. Verify that a new pinned handshake restores eligibility. Repeat across sleep and wake. Do not enable sharing on the user's installed profile.

Use disposable synthetic files, fresh profiles and a separate clean directory. Leave the running user drive, persistent settings, firewall and NAS permissions unchanged. The Mac tests cover local-only Bonjour, both object layouts, mutual TLS, integrity, rejection of missing and changed objects, and source selection. Native Windows results should be recorded separately in `docs/bonjour-windows-results.md`.

- Confirm a disabled profile loads no library and opens no listener. Missing DLL, invalid ID, unpaired peer, stopped server, stale version, failed digest and absent clean object must leave the correct SMB read intact.
- Test a full read plus a final non-aligned tail. Compare hashes after mixed peer and SMB reads. In the other direction, confirm an already cached Windows generation serves a Mac-sized 512 KiB read and a 4 MiB window. Confirm no bytes leak from pending or partial files and old generations disappear after eviction.
- After a successful local test on both platforms, a controlled two-machine test needs the same disposable SMB folder, paired temporary IDs on both sides and private LAN access. Check discovery and counters on both sides before claiming an end-to-end result. Do not enable sharing on a production library as part of testing.

## Wire and trust

Bonjour uses `_vsfs-cache._tcp.local.`, TXT `v=1`, an ephemeral TCP port, and an opaque instance name derived from the public ID. Filenames, inventories, share paths and pairing secrets are absent from the announcement. Both advertising builds use [zeroconf](https://pkg.go.dev/github.com/libp2p/zeroconf/v2) on the selected LAN. The Mac also uses the [system DNS-SD API](https://developer.apple.com/bonjour/) for resolution, loopback and fallback registration. This prototype supports one paired device and one directly attached private IPv4 network per volume.

When normal resolution misses the paired instance, the client sends a bounded [one-shot mDNS query](https://www.rfc-editor.org/rfc/rfc6762.html#section-5.1) for that instance on the selected private interface. The client requires a matching SRV, TXT and on-link A record before using a response. A numeric SMB host favors the directly attached NAS subnet. Windows otherwise favors an adapter with an IPv4 gateway over a gateway-less virtual switch.

Both endpoints require TLS 1.3 and the exact pinned Ed25519 public key, with ALPN `vsfs-cache/1` for ordinary streams. If only one side discovers the other, that client can offer provider streams on the same authenticated endpoint with `vsfs-cache-reverse/1`. Both roles use the same identity checks, limits and cache protocol. Older builds can decline the additional ALPN and keep ordinary reads. See [identity validation](../peer/identity.go) and [Go TLS verification](https://pkg.go.dev/crypto/tls#Config). The 44-byte network request is a 32-byte opaque token, 64-bit offset and 32-bit count in network byte order. Zero count is reserved for liveness. A reply is a one-byte miss or success. On success, one SHA-256 per 512 KiB piece precedes the exact bytes. The protocol has no file listing, arbitrary path open, write or publish request.

A paired machine is a **trusted cache provider**. For content the requester has never seen, it relies on the authenticated provider's fill-time hashes and matching SMB metadata. These hashes can detect cache corruption. They do not provide an independently signed NAS content manifest. A malicious paired device or an in-place rewrite that preserves all version fields is outside this prototype’s guarantees. Only pair machines trusted with the same library. SMB governs all writes, permissions and conflict handling.
