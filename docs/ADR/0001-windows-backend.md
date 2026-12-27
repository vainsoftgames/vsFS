# ADR 0001: Windows backend investigation

Status: proposed, integration gate pending. Recorded 2026-12-26.

Evaluate WinFsp native API with Rust MSVC. Candidate upstream runtime is
WinFsp 2026, release tag v2.2. No binary is installed or bundled by this project.
The exact installer version, signature, SHA-256 and tested binding revision
must be recorded before the integration gate can pass.

Candidate Rust binding: SnowflakePowered/winfsp-rs. Selection is deferred until
callback lifetimes, pending read completion, cancellation, mapping lifetime,
service startup and build compatibility are exercised. Do not substitute a
directory sync process for a filesystem backend.

WinFsp documents GPLv3 with an open-source exception and a commercial option.
Project distribution licensing is unresolved. Review the exact runtime and
binding licenses before distribution; this ADR grants no redistribution rights.

Sources inspected:
- https://github.com/winfsp/winfsp/releases/tag/v2.2
- https://winfsp.dev/src/
- https://winfsp.dev/rel/
- https://github.com/SnowflakePowered/winfsp-rs
