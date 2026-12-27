# Phase 0: integration gate

## Observations — 2026-12-26

- Workspace was empty; no existing repository or protocol was present here.
- Windows 11 Pro for Workstations x64, version 10.0.26300 (CIM query).
- Visual Studio Community 2022 17.14.32 with x64/x86 C++ tools detected by vswhere.
- Rust/cargo and Ollama not detected on PATH or in checked default locations.
- WinFsp not detected in default installation directories or its WOW6432Node registry key.
- These are detection results, not proof that no alternate installation exists.

## Next execution steps

1. Install Rust MSVC and the signed upstream WinFsp runtime plus developer files.
   Record exact versions and installer provenance. Verify Windows SDK compilation.
2. Build the binding's minimal sample against the chosen runtime, then implement
   a vsFS read-only fixture volume with immutable local backing and counters.
3. Exercise the gates below on the actual mounted filesystem. Record commands,
   exit codes, logs, elapsed times and exact dependency revisions.
4. Inspect the intended Ollama installation's version and storage behavior using
   an isolated store. Do not redirect an existing live installation.

## Required evidence (all currently NOT RUN)

| Gate | Evidence required |
| --- | --- |
| Mount | Empty directory disk mount; volume identity; safe unmount |
| Metadata | Enumeration/stat produce zero backing content reads |
| Reads | Sequential/random fixture reads match bytes; parallel readers succeed |
| Mapping | CreateFileMapping/MapViewOfFile works after original handle closes |
| Lifetime | Live mappings retain backing generation during eviction attempt |
| Delay | Delayed first read leaves metadata responsive beyond ordinary timeout |
| Cancellation | Cancel delayed read; no stuck request, leaked references or zero-filled success |
| Visibility | Secondary user and service session can see the intended mount |
| Readiness | Stopped service cannot accept writes into underlying mount directory |
| Validation | Applicable upstream WinFsp filesystem and mmap tests pass |

Phase 0 remains blocked on prerequisites. No Windows filesystem support,
slow-read strategy, binding compatibility or Ollama compatibility is claimed.
