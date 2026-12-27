# Phase 0 execution log — 2026-12-26

- Installed Rust stable MSVC: rustc 1.101.0, cargo 1.101.0. PATH unchanged.
- Downloaded official WinFsp 2.2.26323 MSI; Authenticode status Valid,
  signer NAVIMATICS LLC.
- First MSI attempt failed with 1603 / error 1925 (administrator required).
- Explicit UAC-elevated installation completed with exit 0. SDK registry path:
  `C:\Program Files (x86)\WinFsp\`.
- Cloned upstream winfsp-rs into ignored `.tools/winfsp-rs`, revision
  `8356f197ddc6df7cdca8a6c3002c23a221c559b3`.
- Ran `cargo build --locked -p ntptfs-winfsp-rs` against upstream lockfile.
  Build failed in bindgen because libclang.dll was unavailable.
- Requested installation of Visual Studio component
  `Microsoft.VisualStudio.Component.VC.Llvm.Clang`; installation exit 0.

## Successful baseline smoke test

Set LIBCLANG_PATH to the Visual Studio VC/Tools/Llvm/x64/bin directory.
Rebuilt `cargo build --locked -p ntptfs-winfsp-rs`: exit 0, 21.08 seconds.
Resolved binding: winfsp 0.13.3+winfsp-2.1.

Mounted the upstream sample using the project-local `.tools/fixture`
and `.tools/mount` directories. Directory enumeration returned the
20-byte probe.txt fixture. A .NET read-only MemoryMappedFile view returned the
exact fixture bytes after disposing the original FileStream. First harness
attempt failed because PowerShell supplied an empty map name; corrected with
a unique named mapping, then passed. This tiny smoke test does not prove large
file page-fault, cancellation, eviction or cross-session correctness.

The upstream passthrough sample permits mutation; use only isolated disposable
fixtures. It is not the vsFS cache implementation. Full acceptance tests remain pending.

Research review identified async read support but no proven cancellation token
contract. Keep mapped backing handles through Close rather than Cleanup, and
validate shutdown with outstanding operations. These are test hypotheses,
not verified runtime behavior. Distribution licensing remains unresolved.
