# Rust fixture implementation

`vsfs-cache` now implements serialized fills, caller-supplied verification,
same-directory temporary publication, quota eviction, pins and Arc-held backing
generations. It requires a new dedicated root and does not implement restart
recovery, persistent state, physical free-space reservation or a digest provider.

`vsfs-fixture` connects this cache to a synthetic read-only WinFsp volume with
one fixed file. It verifies exact fixture bytes, performs no fills in metadata
callbacks, and retains the backing lease through Close rather than Cleanup.
This is not a general NAS filesystem. Blocking small reads do not establish
large-file cancellation or dispatcher responsiveness.

Build with `cargo build --offline -p vsfs-fixture`, setting LIBCLANG_PATH to
the installed Visual Studio VC/Tools/Llvm/x64/bin directory. The current build
uses the local upstream checkout recorded in phase-0-progress.md; it is not yet
a standalone distributable build. Cargo.lock records dependency resolution.

Run `python tests/fixture_smoke.py` for a bounded fixture-only mount test.
Current result: PASSED on V: after replacing generic SDDL rights with explicit
file read/execute rights and specifying volume geometry/ACL capabilities.
The individual contribution of each change was not separately isolated.
The executable is now `target/debug/vsfs-drive.exe`. It defaults to V: and
refuses an occupied drive letter. READY is printed only after enumerating the
mounted root. Failed readiness stops and unmounts the volume.

The live test passed metadata without a fill, repeated content reads, mmap after
closing the original handle, write rejection, graceful shutdown and unmount.
This remains a 20-byte synthetic fixture, not NAS-backed storage.

Double-click `Start-vsFS.cmd` to start V:. Press Enter in its window to stop.
Close any older `vsfs-fixture.exe` manually with Enter; the new launcher does
not terminate an existing user process. Scratch data remains under .tools.

Direct callback and cache tests can run without a mounted path:
`cargo test --offline -p vsfs-cache -p vsfs-fixture`.
