# Bonjour on Windows x64

The WinFsp adapter uses the [shared protocol](bonjour-handoff.md). Sharing defaults to off.
The desktop build loads only the adjacent vsfs-peer.dll using a restricted
dependency search. The development DLL was checked against the supplied build
record before installation. Its SHA-256 was
`c567aec21d30885b41198eb13cbddac66ac7a328767f86cffca732fc57d666a3`.
Use a trusted installation directory. A checksum from the same distribution
does not establish the publisher's identity.

## Refreshed Windows artifacts

Both refreshed DLLs matched their supplied SHA256SUMS. The normal build
in `peer/dist/windows-amd64` has SHA-256
`2a0082f1d8a88b95ff097bd25175f80027b26bddad9ff0206b99a1d0c8d2b99e`.
It retains CurrentUser DPAPI and was not installed over the existing build.
The test-only build in `peer/dist/test-windows-amd64` has SHA-256
`7cbe893bd0490df7dd4a824fc062f9f80b0f9f526febd329da833026d89ba3d4`.
It was used only in disposable test directories with fixture flag 1.
Never install, package or distribute the test DLL.

## Native test results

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

## Reproduce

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
