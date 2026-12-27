# Bonjour on Windows x64

The WinFsp adapter uses the [shared protocol](bonjour-handoff.md). Sharing defaults to off.
The desktop build loads only the adjacent vsfs-peer.dll using a restricted
dependency search. The original development DLL was checked against the supplied build
record before installation. Its SHA-256 was
`c567aec21d30885b41198eb13cbddac66ac7a328767f86cffca732fc57d666a3`.
Use a trusted installation directory. A checksum from the same distribution
does not establish the publisher's identity.

## Windows initiator installation · 27 December 2026

The [signed-in Windows trial and retest](Bonjour-Desktop.md) both passed. Build 11 uses the updated [directory limits and transport](Daybreak-0.4.1.md). Windows confirmed the following installed hashes under `target/bonjour/release`.

| Installed file | SHA-256 |
| --- | --- |
| `vsfs-library.exe` | `2f885182e436ce7e1f4b2202f08325af447d31649127af6ccb61517aa54ce723` |
| `vsfs-peer.dll` | `fc007a9663d4495ee42ec2e06fe11aa7b08aca77052b1234aa6fb05511eae428` |

The staged and installed six-export checks passed. A mismatched library was refused. The previous pair is in `.tools/peer-backup-e30789c6c6004b9f932d9e2c5c0dcbca`. A first SMB read of the backup DLL returned a different hash. Local Windows verification and a later Mac SMB read both matched the build 10 hash below. The cause of that initial discrepancy is unknown.

The Windows desktop entry point now uses one owner per interactive Windows session. Reopening restores the existing window, and URLs queue for the same app while a dialog is active. [Windows tests](../tests/windows_instance.py) covered simultaneous launch, link dispatch, a busy window, queue limits and restart. Independent test helpers can still initialize isolated windows.

### Earlier initiator installation for build 10

After the lab runs, the Windows desktop backend was rebuilt and the adjacent
DLL replaced with the initiator build
`e633d2af79479c104c7f98b2d94946a6ca5e766cd88c1436839cde4e766da8d2`.
The previous engine and DLL were backed up. The staged and installed
`vsfs-library.exe --check-peer` checks both passed. An isolated copy rejected
a mismatched DLL before loading. The Rust mixed-range regression passed.
The production engine verifies the compiled-in hash before loading and
checks the resolved module path and all six symbols. No profile migration
or change to default sharing is required.

The managed runner could not access the SMB test owner or protect a value
with CurrentUser DPAPI. The subsequent desktop tests ran in the signed-in
account with a temporary DPAPI key and the real WinFsp volume. The earlier
lab timings apply to isolated Go providers.

## Faster recovery with the Mac 0.4.1 client · 27 December 2026

In [four completed live runs](Bonjour-Recovery.md), Windows initiated the connections to the Mac without opening a Windows TCP listener. All twelve reconnections and first verified files took less than five seconds, including two trials that deliberately interrupted two Windows transfers after a silent period. The slowest first verified file took 4.320 seconds. The Mac kept its mount and pairing during every run. The report includes the earlier failed attempts.

Each Windows native suite passed 23 top-level tests plus two subtests, with the optional local multicast check skipped. Windows verified both new [development DLLs](bonjour-handoff.md#windows-artifacts) with SHA-256, loaded each separately with restricted dependency lookup and resolved the six exports without invoking them. The network tests used isolated Windows providers built with the same Go transport. The installed Windows app and saved profiles were unchanged. No firewall exception was added.

## Live heartbeat and rediscovery · 27 December 2026

The [Windows and Mac recovery tests](Bonjour-Heartbeat.md) passed six interruptions. Windows used the shared Go peer implementation in temporary native processes with one in-memory identity per run. The Mac recovered all four connections without manual pairing, read from the returning Windows cache, and served a verified 512 KiB reverse read in each run. Thirteen Windows tests passed in each run, including the simulated one-hour stale connection. The optional loopback multicast test was skipped. Both Windows test supervisors exited with code zero.

The normal heartbeat DLL still returned zero from `VsPeerID` in this runner’s isolated profile. CurrentUser DPAPI and end-to-end use of the logged-in WinFsp profile remain unverified. See the [separate Wi-Fi benchmark](../macos/Bonjour-vs-SMB.md) for throughput and controlled generation checks.

## Historical Windows artifacts

Both refreshed DLLs matched their supplied SHA256SUMS. The normal build
in `peer/dist/windows-amd64` has SHA-256
`2a0082f1d8a88b95ff097bd25175f80027b26bddad9ff0206b99a1d0c8d2b99e`.
It retains CurrentUser DPAPI and was not installed over the existing build.
The test-only build in `peer/dist/test-windows-amd64` has SHA-256
`7cbe893bd0490df7dd4a824fc062f9f80b0f9f526febd329da833026d89ba3d4`.
It was used only in disposable test directories with fixture flag 1.
Never install, package or distribute the test DLL.

## Earlier local tests before live LAN verification

| Check | Result |
|---|---|
| Windows x64 release build, Rust host and six DLL exports | Built. The isolated identity call reached the DLL. |
| Default WinFsp mount with the DLL installed | Passed. No peer DLL in the backend process module list. Direct read succeeded with an inherited pin stripped by the GUI. |
| Profile handling | Passed malformed ID rejection, opt-in save, path change reset, and sample statistics display with synthetic settings. |
| Range adapter | Passed deterministic 4 MiB hit, 4 MiB fallback at the correct offset, 12,345-byte final tail, 512 KiB hit, short-source rejection and learning only fallback ranges. This test supplies simulated hits. |
| Regression tests | Passed GUI, concurrent drives, library, NFS loopback, eight sync tests, and fifteen Python unit tests. |
| Normal DLL identity | Earlier run blocked before discovery. VsPeerID returned zero and a separate Windows CurrentUser DPAPI Protect call failed in this runner session. The refreshed production identity flow remains unverified. |
| Test DLL and Rust adapter | Passed twice. Each invocation ran exactly one loopback test with process-only keys, reciprocal localhost TLS and in-process endpoint discovery. |
| Live Windows to Mac SMB transfer | Not attempted. No production pairing, NAS change, firewall adjustment or live drive restart. |

The right endpoint received 4,194,304 peer bytes during the mixed read.
The 12,345-byte final tail came from the direct file path. The complete
output matched the synthetic source. Additional 512 KiB reads succeeded
in both directions. Final counters showed 4,718,592 bytes served by the
left endpoint and 524,288 served by the right, with zero transport failures.
The test also checked partial-file exclusion, no re-learning of peer data,
eviction, stopped-peer fallback and rejection after source mutation.

These tests used local fixture directories. LAN multicast discovery,
production key protection, real SMB throughput and Windows-to-Mac
interoperability remain separate acceptance checks. No Go tests were run.

## Reproduce the earlier local tests

From the repository root, with the Windows build prerequisites and the
trusted peer artifacts in place, run in PowerShell

```powershell
cargo build --offline --locked --target-dir target/bonjour --release --bin vsfs-library
cargo test --offline --locked --target-dir target/bonjour --release --bin vsfs-library
python tests/bonjour_settings.py
python tests/bonjour_native.py --memory-fixture
```

The explicit flag selects the pinned test DLL only inside a temporary
VSFS_TEST_DIR with isolated LOCALAPPDATA. The harness removes VSFS_TEST_MDNS
from the child's environment. Without the flag the harness uses the normal
DLL and requires working user DPAPI. A normal release backend passes fixture
flag zero. Follow the handoff's two-machine procedure only after isolated
tests pass on both systems.
