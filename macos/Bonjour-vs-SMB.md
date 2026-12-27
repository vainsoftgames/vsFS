# Windows HOT or UniFi SMB over Wi-Fi?

On this MacBook Neo, **keep SMB as the default**. Direct SMB won 29 of 30 matched reads. Through a newly mounted vsFS volume, SMB won 12 of 18. The 256 MiB mounted result was a tie in practice. A fast Windows SSD can help when the NAS is busy or the peer has a better network path, but it gave no consistent speedup on this network.

[All 120 measurements, hashes and counters](Tests/results/bonjour-wifi.json) · [Mac settings](README.md#optional-bonjour-peer-cache) · [Windows library](../docs/bonjour-handoff.md)

## First read through the drive

The following values are median elapsed times over six alternating pairs for each file. Each read used an empty Mac HOT cache and a new private vsFS mount. Timing starts at file open and ends after reading and closing the file, with the peer connections already established. It includes SMB permissions and version checks, the local filesystem bridge, verification, and filling the Mac cache. The final independent SHA-256 check was outside timing.

| Size | UniFi SMB | Windows HOT | SMB wins |
| --- | ---: | ---: | ---: |
| 512 KiB | 27.4 ms | 30.7 ms | 5/6 |
| 96 MiB | 1.576 s | 1.882 s | 4/6 |
| 256 MiB | 4.473 s | 4.475 s | 3/6 |

For this comparison a disposable build disabled the macOS SMB file cache on the source descriptor and gave a peer request two seconds to complete. Both sides used the same app. The SMB baseline had pairing off. The Windows run required all file bytes to come from the peer. Its 2,217,738,240 bytes received exactly matched the Windows bytes sent. No misses, skipped ranges or transport errors occurred. Every SMB baseline recorded at least the file length on the NAS receive counter. Both paths had variable Wi-Fi performance. For example, the 256 MiB trials ranged from 45.6 to 68.9 MiB/s for SMB and 43.2 to 68.4 MiB/s for Windows.

## Direct network reads

The Mac read the same files to memory over SMB with F_NOCACHE or through the pinned TLS cache protocol. Each worker read windows up to 4 MiB. Four workers read disjoint parts of the same file. These measurements isolate the network sources and exclude the local vsFS mount and cache writes. Median rates are in MiB/s except for the small-file latency.

| Size | Concurrent reads | UniFi SMB | Windows HOT | SMB wins |
| --- | ---: | ---: | ---: | ---: |
| 512 KiB | 1 | 8.75 ms | 12.50 ms | 5/6 |
| 96 MiB | 1 | 123.9 | 91.2 | 6/6 |
| 256 MiB | 1 | 127.2 | 85.9 | 6/6 |
| 96 MiB | 4 | 155.7 | 140.5 | 6/6 |
| 256 MiB | 4 | 153.7 | 144.7 | 6/6 |

Four pinned sessions were ready after 472 ms. No peer address or TCP port was supplied to discovery. The Mac accepted exactly the 4,432,330,752 bytes Windows reported sending. A separate three-run unbuffered read on the Windows D: NVMe measured 2,493 MiB/s locally for 256 MiB. The wireless link, request processing and verification limit the benefit of that disk speed.

## Shipping selection policy

A separate four-pair check used a signed development build with normal source selection and normal macOS caching. It followed an SMB reconnect and should be compared within this group only. SMB-only won 10 of 12 pairs. Median times for 96 MiB were 1.442 s with sharing off and 1.687 s with it on. For 256 MiB they were 5.027 s and 5.691 s. The Mac accepted 142 MiB of verified peer data. Windows completed writing 154.5 MiB to sockets. Five peer requests failed to complete at the client and fell back to SMB. All final hashes matched. SMB read-ahead, operating system caches, congestion and other traffic can affect these counters. This test does not establish a universal crossover point.

## Interoperability and scope

Tested 27 December 2026 UTC. The Mac was on 6 GHz Wi-Fi. Windows 11 used a 5 GbE Aquantia adapter and local NVMe. UniFi Drive used 10 GbE and SMB 3.1.1. Three new random files were used throughout. Ordinary OS and NAS server caches may have held some bytes. This measures receiving Windows HOT data across the LAN, not the physical SSD in isolation.

The managed Windows runner could not access the desktop user's SMB login or CurrentUser DPAPI. The opt-in test provider used a temporary in-memory identity and a local copy of the three test files for generation checks, with the same creation times, modification times, lengths and SHA-256 digests. This avoids Windows-side NAS metadata latency and may favor the peer. All Mac tests used the real SMB share. The provider served from separate Windows clean objects using the shared production transport. No Windows user profile was paired or installed. Normal Windows sign-in and a production WinFsp-to-Mac pairing remain unverified.

A targeted one-shot mDNS question recovered the Windows announcement when system DNS-SD alone missed it. The initial Windows adapter order also put a gateway-less Hyper-V switch ahead of Ethernet. The new selector chose Ethernet automatically with both literal NAS and fallback routing. macOS discovered Windows. Windows received a **512 KiB file from Mac HOT** on the separately negotiated reverse streams even when Windows did not discover Mac independently. Four request connections were available in each direction. Mac served 524,288 bytes, Windows verified 524,288, and Mac read zero file payload from SMB during delivery. The final native Windows suite passed 13 tests, including one-sided discovery, legacy compatibility and rejection of an unpaired request. The six DLL exports loaded from the isolated path. The temporary provider exited successfully.

## Recovery after a Windows interruption

A [separate mounted-drive test](../docs/Bonjour-Heartbeat.md) interrupted the Windows provider during idle operation and during new reads. All six recoveries were automatic. SMB continued serving new files throughout rediscovery.

## Test harness

- [Provider](../peer/bench_windows.go) requires a Windows-only test tag, CGO disabled, a SHA-256-pinned test manifest and an explicit run argument. The production DLL always uses DPAPI. The short-lived test process cannot accept arbitrary file paths.
- [Direct comparison](../peer/bench_darwin_test.go) is opt-in with the same test tag. The private test directory contains a dedicated HOME, ejected volume profile, independently checked peer ID, provider report and manifest. The expected interface address only checks scope. Discovery receives no endpoint hint.
- [Diagnostic build](Tests/build-peer-benchmark.sh) stages a separate temporary source copy. [Mounted comparison](Tests/lanbench.py) rejects a mismatched fixture, mounted drive or nonempty cache. Its `--adaptive` option is for an ordinary app build. Never install a diagnostic build.
- Keep the production profiles unchanged. Stop the temporary provider, check its exit and remove only the marker-owned test files after verification.

