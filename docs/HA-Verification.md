# HA and SMB recovery verification

## Mac 0.4.1 (11) · 27 December 2026 UTC

The [0.4.1 development kit](../peer/dist/ha/vsFS-HA-0.4.1.zip) and [checksum](../peer/dist/ha/vsFS-HA-0.4.1.zip.sha256) include the [updated listener limits](Daybreak-0.4.1.md). SHA-256 is `d5814992b9f813932846341b50e5c08b1fd25c61590a30531381a7988efe647f`. Linux amd64, Linux arm64, Windows amd64 and Darwin arm64 binaries were built locally. No server was changed.

The signed Mac app, a portable client and four disposable loopback providers passed selection and permission checks, heartbeat loss and recovery, single-survivor reads, two offline saves and restart. With one missing node and one corrupted chunk, the Mac verified 9,437,323 mounted bytes with three fallbacks and zero NAS payload. After SMB became available in the simulated outage, changes and a verified backup reconciled in 15.18 seconds. The long-duration heartbeat test passed under the race detector.

## Previous tests

**Mac 0.4.0 (7), local development build · 27 December 2026 UTC**

The signed Mac client served an already-approved file from one surviving Ubuntu provider with both COLD sources unavailable. Files saved during a separate total outage stayed on HOT across restart and synced after reconnection. The tests used synthetic content. There was no physical Ubuntu deployment and no change to any server, firewall, mount policy or user pairing.

## What was tested

| Layer | Outcome |
| --- | --- |
| [Mac mount with four providers](../macos/Tests/ha.py) | Five of six matching entries approved. The sixth had changed on COLD. No COLD content fetched or HOT bytes filled by enrollment. A separate recovery client had its own key and approvals. |
| Damaged copy and lost provider | One provider stopped and the first 4 MiB chunk on another was replaced with same-size incorrect content. The signed Mac read 9,437,323 bytes exactly, with three alternate chunk successes and no NAS data. |
| Provider availability | The mounted client showed the address and state of every configured provider. With one left online, it allowed reads of approved data and withheld new approvals. A restarted provider returned automatically, then left again. No drive remount or manual approval was needed. |
| All providers offline | An edit spanning a 4 MiB boundary and a new file survived restart. The client could read local work. A missing original failed explicitly. No other client received unpublished edits. |
| Automatic recovery | After the original source returned, new and edited files published without review. The test measured 15.44 s from detecting reconnection to completion with 15 s of quiet time measured per file from inactivity. The displaced bytes matched the verified backup. The next outage used the new generation. Disabling replicas removed HA access. |
| [Offline SMB](../macos/Tests/offline.py) | A separate live UniFi SMB development run moved only its own disposable subdirectory. Detection took 2.05 s, reattachment 1.92 s. A lookalike path received no writes. Newer versions won in both directions. Fixture cleanup succeeded. No NAS reboot or real share-wide disconnection was attempted. |
| [Stalled system calls](../macos/Tests/stalls.cpp) | The timed call returned to cached data in 2,010 ms during a seven-second stall. The tests covered a revoked descriptor, lost rename acknowledgement, a later winning save, offline startup, a hung background probe, and recovery with a fresh descriptor before the delayed answer arrived. |
| [Bonjour and HA](../peer/replica/heartbeat_test.go) | A simulated one-hour gap excluded stale connections and providers before any payload request. A current authenticated reply restored eligibility. A late transport failure could not erase a newer observation. |
| [Three silent replicas](../peer/replica/resilience_test.go) | A fourth provider delivered a verified small response in 650 ms under the race detector. Three repeats took 608, 608 and 607 ms. This measures a local failure case, not LAN throughput. |

## Heartbeat timing

The mounted Mac checks each available HA provider around every 15 seconds. The tests treat an age of 29,999 ms as fresh, 30,000 ms as stale and a backwards clock as unverified. A conditional authenticated index reply with unchanged membership and validators preserves the same in-memory index. Bonjour handles its own connections and uses the same 30-second freshness limit. Its clean-cache protocol and offline HA eligibility are separate.

The [real-time loopback test](../peer/replica/heartbeat_live_test.go) used production timers, two TLS providers and the Go race detector. It stopped the preferred server right after successful contact and cleared the in-memory read window before every sample. The first miss occurred after 16.1 seconds. Further misses occurred at 22.2, 33.0, 54.1 and 95.2 seconds. The client scheduled intervals of 5, 10, 20, 40 and 60 seconds. A one-second scheduler tick and request time can extend these intervals slightly.

The test restarted the provider after the fifth miss. The client continued using the survivor until a successful authenticated check at 156.6 seconds. Six uncached reads during exclusion all went to the survivor. The seventh went to the recovered provider. Reading an already cached chunk can issue no network request at all.

[Light panel](../macos/Tests/results/heartbeat-light.png) · [Dark panel](../macos/Tests/results/heartbeat-dark.png). Both images render the SwiftUI panel with synthetic status rows. Server addresses and times in the images are illustrative.

## Ubuntu compatibility

A disposable Apple Virtualization guest booted the Ubuntu 24.04 ARM64 kernel 6.8.0-155-generic. It had two virtual CPUs, 1 GiB of RAM, no external network adapter, no host disk and no shared folders. The guest ran Samba, the Linux CIFS client and two providers with distinct keys and stores. A temporary ext4 filesystem in guest RAM held the stores and client approvals. Connections to the Mac used loopback and virtual sockets. The guest served synthetic files over authenticated SMB 3.1.1. A separate APFS fixture on the Mac held the corresponding data for online approval.

- Both providers agreed on three entries. The Mac approved two, withholding one with a different timestamp. Neither file had been read through the Mac volume. The production Linux helper rejected an overlay filesystem for persistent storage.
- The guest detached CIFS, the Mac fixture went offline, and both providers stopped. The guest unmounted and remounted ext4, then restarted one provider with SMB still unavailable. The Mac reported one offline and one online provider.
- The signed Mac client read all **6,291,857 bytes** of `Média/test.bin` from that provider in 0.1634 s. The counters were `coldRead=0`, `cacheBytes=0` and `haRead=6291857`. The Mac and Linux recovery CLI both matched SHA-256 `f36ecc09f11219c082b08e1a951c05d84264703461c88b12c968748defb5a340`. Both also recovered `Média/Météo.txt` under its normalized name, although the CIFS filename used decomposed accents.
- A plain directory and a different SMB share were rejected. The same SMB source was accepted when it returned. The guest shut down and the Mac fixture was removed. This verifies the restart and remount sequence. It cannot measure physical LAN throughput or prove crash durability of an actual disk.

### Linux validation follow-up

The isolated guest passed **26 tests** against the final source. Thirteen came from the shared project, nine were compatibility checks, and four were regression cases from the Linux validation 09:58 UTC snapshot on 27 December. The independent tests were copied unchanged into the temporary test package. The original snapshot was preserved.

The four regression cases verified rejection of inconsistent saved metadata, retention of an approved survivor when a stale pair disagrees, decomposed Unicode paths and a responsive fourth provider behind three silent connections. The fourth response took 0.65 s in that test. [Shared regression tests](../peer/replica/approvals_test.go) also cover a genuine empty file, ambiguous source spellings and an active reader during removal of a retired object. See the [Linux handoff](vsFS-Linux-Handoff.md#follow-up-to-the-linux-validation-report) for implementation notes.

| Independent test source | SHA-256 |
| --- | --- |
| `linux_regression_test.go` | `8fa1cce31db52178b4f42afb198c43092746e852f542df08c4dfcc68f191de92` |
| `linux_validation_test.go` | `ad7cac8721299187f6499b1bc3fec7945c72d3fe55799b31c8c297e931080b0d` |

The guest used [Canonical's Ubuntu kernel and initrd checksums](https://cloud-images.ubuntu.com/noble/current/unpacked/SHA256SUMS) from the test date. The tested kernel image SHA-256 was `73d8d133e8992c398b0295ee4f2398f589a746e4ec6afad5407ae5b8e556865c`. Current upstream images can change. No OS image is bundled.

## Local checks

Run from a local disposable development checkout on a Mac. Use a fresh output path and a build including the Go library. The timed test lasts about three minutes. These commands run the repeatable local checks. The separate guest setup and isolated live SMB check are described above.

```sh
(cd peer && go vet -mod=readonly ./... && go test -mod=readonly -count=1 -race -p 1 ./...)
(cd peer && VSFS_TEST_LONG_HEARTBEAT=1 go test -race -mod=readonly -count=1 -timeout 5m -run '^TestLiveHeartbeatTimers$' -v ./replica)
/bin/bash peer/build-ha.sh /absolute/new-output
exe=/absolute/vsFS.app/Contents/MacOS/vsFS
python3 -B macos/Tests/ha.py "$exe" --helper /absolute/new-output/vsfs-ha-darwin-arm64
python3 -B macos/Tests/offline.py "$exe"
/bin/bash macos/Tests/stalls.sh
```

## Build artifacts and limits

The [private development tools](../peer/dist/ha/vsFS-HA-0.4.0.zip) and [checksum](../peer/dist/ha/vsFS-HA-0.4.0.zip.sha256) are in the local workspace and excluded from Git. The ZIP has SHA-256 `fb5d387515fb365faed5dda582cb70706da0ff04c0d0d902229a689f8a794ab1`. The extracted `SHA256SUMS` covers the four executables, notices, example configurations and guides. Binaries were built with Go 1.27.5 from the shared source.

| Target | Verification |
| --- | --- |
| Darwin ARM64 | The extracted helper passed the full four-provider run with the signed Mac client on disposable fixtures. |
| Linux ARM64 | Ran in the isolated guest with CIFS and ext4. The executable extracted from the ZIP matched the tested binary byte for byte, SHA-256 `e70023ca684119f409296c5caccb7a53e0adc2987545ea3a91ca9f09aba8e5c7`. |
| Linux x64 | Cross-built. Physical Ubuntu testing awaits authorization. |
| Windows x64 | Cross-built portable recovery CLI. Native WinFsp offline reads and write queue remain future work. |

[Setup and limitations](HA.md) · [Linux handoff](vsFS-Linux-Handoff.md) · [Windows peer handoff](bonjour-handoff.md) · [Mac verification](../macos/VERIFICATION.md)
