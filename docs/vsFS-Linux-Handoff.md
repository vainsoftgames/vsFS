# vsFS on Ubuntu

**Handoff from the Mac project, 27 December 2026**

The owner wants selected files and folders available through overnight UniFi Drive maintenance. Their setup is one Mac, one Windows 11 PC and two to four Ubuntu machines. The two existing Ubuntu machines have 10 and 25 GbE uplinks. A link to the same disconnected NAS is insufficient. Each participating host needs an independent, persistent local disk copy.

**Current scope is local development and tests only.** Leave the Ubuntu hosts, network shares, running services, credentials, firewall and mount configuration alone. This handoff records the design and next work. It does not authorize deployment, installation, connection tests or service changes. Wait for the owner to authorize a particular environment before any live test. No real files or secrets belong in test fixtures.

## Start with the shared implementation

The Linux editor sees this project at `/mnt/vsVirtDrive`. This directory is shared development source. Keep it separate from COLD, HOT, keys and the replica data directory. The original Windows client lives in the project root and the Mac client under `macos/`.

| Path relative to the project | What to use |
| --- | --- |
| `peer/cmd/vsfs-ha/main.go` | Static server and portable recovery CLI |
| `peer/replica/model.go`, `store.go`, `disk_linux.go`, `private_unix.go` | Config validation, SMB origin proof, immutable local storage and snapshot commit |
| `peer/replica/trust.go`, `http.go` | Pinned mutual TLS and two read-only requests |
| `peer/replica/client.go`, `health.go`, `access.go` | Agreement, authenticated heartbeats, bounded failover, integrity, local approvals and recovery |
| `peer/replica/replica_test.go`, `heartbeat_test.go`, `heartbeat_live_test.go`, `resilience_test.go`, `approvals_test.go` | Isolated test cluster, stale-node exclusion, recovery, failover and split votes |
| `peer/ha_darwin.go` | Mac bridge into the same client |
| `docs/bonjour-handoff.md` | Separate opportunistic clean-cache protocol for Mac and Windows |

Reuse the Go package and wire format. Build the specific Linux packages listed below. The top-level `peer` package includes platform-specific code for the desktop Bonjour bridge.

## Storage contract

- The authoritative copy is the owner's existing SMB library on UniFi Drive. On the Mac the selected folder is `/Volumes/vsEarth/Projects/vsFS`. Linux uses the equivalent **already mounted** SMB subdirectory after the owner confirms its mapping. Never infer a live Linux path from a Mac path or the project mount.
- A provider copies an explicit list of safe relative files or recursive folders to a dedicated local disk. Skip hidden metadata, staged data and backups. Refuse links, ambiguous names, devices, traversal and overlapping selectors. No root-wide crawling. Use a read-only account for the source. The local store is private to a separate unprivileged identity.
- A completed generation consists of a local manifest and 4 MiB SHA-256 objects. Recheck the source before publication. Keep the last good generation while the source is blocked, missing, replaced, changing or above quota. Service requests only touch the committed local generation. A server restart must work with the NAS absent.
- Preserve the normal desktop read order and low-latency HOT path. During an outage, serve pending local data first, then verified HOT ranges, then an approved replica version. An unavailable range must return an error. Never fabricate empty files or sparse zero ranges.
- Writes stay in each desktop client's durable local queue. Wait for verified SMB recovery and at least 15 seconds of inactivity, then reconcile automatically in the appropriate direction using the existing newest-wins, conflict-backup and integrity checks. Replicas never receive or publish queued changes. No distributed locks, writable leader election or unsynced edit exchange.
- A future Linux desktop mount should follow the same rules and report COLD capacity. The current Ubuntu role is a replica service. The portable recovery client is read-only.

## Wire contract and authorization

1. Use two to four distinct LAN IPv4 addresses with fixed ports and unique Ed25519 public IDs. Endpoints are `IP:PORT@64_lowercase_hex_digits`. Ports 1024–65535 are accepted. Loopback is limited to isolated fixture mode. Never trust a discovery announcement as an identity.
2. Generate each identity on its own machine. Exchange public IDs only. Each provider's allowlist grants access to its **entire selection**. Use separate stores, identities and service instances for distinct trust groups. The Mac uses its per-volume peer ID. Portable clients have independent keys.
3. TLS 1.3 with verified pinned leaves on both ends and HTTP/1.1. `GET /vsfs-ha/v1/index` returns schema 1, sorted files and an ETag. `GET /vsfs-ha/v1/chunks/<sha256>` returns one allowed object. No write methods, arbitrary paths, redirects, remote SMB reads or unpinned fallback. Check content length, chunk digest and bounds before delivering bytes.
4. A new version needs at least two different pinned providers agreeing on the normalized path, byte count, modification time at 100 ns precision and every chunk digest. A tie between competing versions blocks enrollment. The client must also open that exact file on its verified COLD mount and compare metadata while online. One surviving host can supply a previously approved version. A single host cannot authorize an unseen version.
5. Discovery for the older peer cache stays independent. HA is off by default. Neither mDNS nor an open SMB session is required to fetch an already-approved version from an authorized provider during an outage.

## Heartbeat compatibility

Keep the index endpoint available even when CIFS has stopped responding. Answer from the last locally committed snapshot. A client presenting the current quoted `If-None-Match` must receive HTTP 304 and the matching `ETag` over the same authenticated connection. Send the new validated catalog with HTTP 200 on change. Do not use an unauthenticated ping, a directory scan, or a call to COLD as a heartbeat. No additional listener is needed.

The mounted Mac client checks healthy servers about every 15 seconds. A failed check removes the node from reads immediately. A previous success expires at 30 seconds, including time asleep. Each failed server has a separate recovery timer of 5, 10, 20, 40 and then 60 seconds. A valid response re-admits it. Preserve the same boundary for future long-running clients. See [HA setup and status](HA.md) for health fields, deployment examples and rollback.

The Mac lab used a disposable Ubuntu ARM64 guest with synthetic SMB 3.1.1 data. It detached CIFS, stopped both providers, remounted the disposable ext4 volume and restarted one provider. The Mac and Linux recovered the same bytes. See `docs/HA-Verification.md` in the project for the test scope. This run used no physical Ubuntu host.

## Follow-up to the Linux validation report

The 09:58 UTC snapshot predates the current fixes. Keep the snapshot as historical evidence. The four original regression assertions now pass against the new code in the isolated Mac-hosted Linux guest. The protocol version and on-disk schema are unchanged.

- In `access.go` check the saved path, size and modification time against the complete token-bound manifest record before creating an export. This includes empty files. When an older pair disagrees with a valid survivor, check the new candidate against COLD before replacing the still-readable approved version. Preserve the previous approval set if the enrollment view changes during a slow scan.
- `spelling.go` resolves Unicode components to their unique native spelling for selection and enrollment. Keep the canonical NFC name on the wire. Reject ambiguous components. Both the CLI and the mounted Mac recovered an accented filename stored in decomposed form on the test share.
- `client.go` gives other replicas a chance before the total deadline expires. The fourth healthy replica test passed even when the first three stalled. `http.go` and `store.go` let an in-flight reader load its bytes before garbage collection, without waiting on a remote socket during the catalog switch.
- For production, place keys, local stores and approval indexes on a persistent local volume. Linux rejects a writable container overlay for these locations. A bind mount backed by a supported local filesystem can be used. Fixture tests may use an overlay. A filesystem type check alone cannot prove persistence across a host rebuild.

No live deployment is authorized by this update.

## Reproduce in an isolated local development copy

Use a disposable directory on local Linux storage with Go 1.26 or later and the dependencies pinned by `peer/go.mod` and `peer/go.sum`. With a local checkout and local module cache, run the following from the root of that copy. Tests use loopback, synthetic data and temporary keys. Do not run these on the owner's servers during this phase.

```sh
cd peer
go vet -mod=readonly ./replica ./cmd/vsfs-ha
go test -mod=readonly -count=1 -race -v ./replica ./cmd/vsfs-ha
CGO_ENABLED=0 go build -mod=readonly -trimpath -o ./vsfs-ha ./cmd/vsfs-ha
```

The CLI exposes `keygen`, `id`, `sync`, `serve`, `enroll`, `watch`, `status`, `list` and `get`. Use the checked-in config structs for field names. `serve` refreshes in the background relative to reads. `sync` performs one refresh and needs exclusive ownership of the store. A client has its own private authorization index. `get` creates a new output only.

## Next Linux work, after authorization

1. Confirm the target architecture, local filesystem, free space, source mount type, stable inode behavior across remounts, desired selectors and quota. Do not assume a host's network speed represents local storage throughput. Confirm that an empty mountpoint and a remounted different share are both rejected.
2. Validate one unprivileged instance per local store in a disposable Linux environment. Verify an offline restart, a corrupted chunk, an interrupted refresh, insufficient disk space, concurrent reads, a stale or split manifest and an unpaired client. Check that removing a selection stops its exposure. Use a private test network for any future multi-host trial.
3. Validate CIFS metadata against the Mac for the same test files, including non-ASCII names, nanosecond rounding, same-size replacements and remounts. Test **only synthetic data** under a scope approved by the owner. A future trial should interrupt only its disposable test mount. Keep production SMB online.
4. Measure direct SMB versus each independently pinned replica with identical bytes and randomized order. Record first-byte latency, total time, MiB/s, verification result, cache state, fallback counters and source bytes. Include a simultaneous Mac and Windows read. Separate Linux tests, Mac fixture runs and physical-host benchmarks in the results.
5. Report changes, exact tests, limitations, architecture, hashes and rollback procedure in the Linux project. Coordinate any change to the shared protocol with Mac and Windows before editing it. Keep server-specific files, keys, private catalogs and user data outside this repository.

