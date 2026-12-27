# Directory and connection limits in vsFS 0.4.1 build 11

Daybreak completed a scan of [vainsoftgames/vsFS at 516a532](https://github.com/vainsoftgames/vsFS/commit/516a532454d4c4424794725c079a692cf20febbe) on 27 December 2026. These fixes and tests apply to the newer shared Mac and Windows working copy. The cloud scan predates these changes. No new scan, GitHub push or change to the three finding statuses was made.

## What changed

| Daybreak finding | Scope | Local fix |
| --- | --- | --- |
| [Directory memory](https://chatgpt.com/mcp-app/connector_openai_defense_factory/open_defense_factory#/findings/raw/rf_wfr_4e253cfc92352224242d76c6d380879c338450ed7d395a6c59d173491a59b63e%3Awfo_508349e8b8a73a62f90676ee749e31b058c229c96a1b2828407e2c08e27962dd%3Aocc_6bfc67baf9a75ea78259e2d4) · Medium | Mac and Windows | Charge directory entries and bytes as they arrive. Refuse the whole listing on overflow. Preserve a previously valid offline index and release unused reservations. |
| [HA listener](https://chatgpt.com/mcp-app/connector_openai_defense_factory/open_defense_factory#/findings/raw/rf_wfr_4e253cfc92352224242d76c6d380879c338450ed7d395a6c59d173491a59b63e%3Awfo_508349e8b8a73a62f90676ee749e31b058c229c96a1b2828407e2c08e27962dd%3Aocc_724da7c83659e5ea09914a51) · Medium | HA provider | Admit a bounded number of connections below TLS. Limit the rate of new admissions, handshake duration, idle time and active HTTP requests. |
| [Peer admission](https://chatgpt.com/mcp-app/connector_openai_defense_factory/open_defense_factory#/findings/raw/rf_wfr_4e253cfc92352224242d76c6d380879c338450ed7d395a6c59d173491a59b63e%3Awfo_508349e8b8a73a62f90676ee749e31b058c229c96a1b2828407e2c08e27962dd%3Aocc_1482d63333eb6574a8b90f99) · Low | Bonjour listener | Track pending TLS handshakes by source address. Release the temporary reservation when the handshake finishes. Keep the established four-stream session available and retry transient admission failures. |

These are resource limits. They do not guarantee service under sustained network congestion or a flood from multiple addresses. A large directory can now return an explicit error. If it exceeds a per-directory limit, split it into subfolders. The limits account for listing data and temporary work. Actual total memory use includes the rest of the app.

### Directory browsing

- [Mac enumeration](../macos/Sources/Directory.hpp) allows up to 65,536 entries and a 32 MiB estimated working set for one listing, including pending HOT names. [Offline reconciliation](../macos/Sources/Library.cpp) processes older records in batches of 256 only after a complete listing. [NFS continuation snapshots](../macos/Sources/NFS.hpp) share a separate 32 MiB allowance and at most 64 retained pages. The [NFS 4.1 share picker](../macos/Sources/NFS41.cpp) caps discovery at 4,096 shares.
- [Windows directory buffers](../crates/vsfs-fixture/src/library.rs) allow up to 65,536 entries and 64 MiB per listing, with 262,144 entries and 256 MiB across a mount. [NFS 4.1](../crates/vsfs-fixture/src/nfs41.rs) charges subsequent pages to the same allowance. Failed fills cannot expose a partial buffer. Closing a directory or refreshing releases the reservation.

### Connections

- The [HA listener](../peer/replica/admission.go) caps raw sockets at 64, including TLS and keep-alive. After an initial burst of 64, it admits at most 64 new connections per second on average. The [HTTP server](../peer/replica/http.go) uses a two-second header and handshake deadline, 25-second idle timeout, 12 active requests and up to ten seconds to drain during shutdown.
- A [peer listener](../peer/transport.go) allows at most two in-progress handshakes from one source address and four in total inside the existing eight-slot inbound pool. Each listening volume has its own allowance. IP addresses are used for counting only. The configured peer key is still required. The Windows initiator remains outbound only.

## Verification

- The signed Mac build passed all eight storage groups. Regression checks cover directory overflow, the offline index and snapshot eviction. Disposable mounts passed the link, peer, volume, HA and offline suites. Two queued saves survived a total outage and restart. Automatic reconciliation completed in 15.18 s with the configured 15 s delay and verified backup.
- Two HA admission tests passed ten times each under the Go race detector. The real-time local HA test recorded five missed heartbeats, no stale transfers and automatic re-entry on the next scheduled check at 156.1 s. That is the HA replica backoff schedule, separate from the desktop peer recovery goal. No Ubuntu server was accessed or changed.
- The Go race run passed 44 top-level tests. A separate multicast run passed the one opt-in test skipped in that run. The focused handshake and recovery tests passed another five runs. The Windows native Go suite passed 26 top-level tests and skipped its optional multicast test. The isolated Rust Bonjour loopback test passed with a disposable identity. Six Rust directory tests and the mixed-range read test passed. Windows resolved all six DLL exports and rejected an isolated mismatched library.
- See [the desktop test](Bonjour-Desktop.md) for measured times and [Mac verification](../macos/VERIFICATION.md) for package hashes. The live test uses UniFi SMB. The NFS tests here use controlled input and do not time another live NAS mount.

## Scan reference

Run `wfr_4e253cfc92352224242d76c6d380879c338450ed7d395a6c59d173491a59b63e`  
Output `wfo_508349e8b8a73a62f90676ee749e31b058c229c96a1b2828407e2c08e27962dd`

Daybreak returned three findings and no output-validation warning.
