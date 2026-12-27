# vsFS desktop performance audit, 2026-12-26

The largest repeatable delay is waiting behind an unrelated whole-file copy.
The GUI currently starts target/debug/vsfs-library.exe. No application
behavior was changed during this audit.

## Local measurements

Three alternating runs per build on Windows 11 with the installed WinFsp stack.
All times below are milliseconds, median of run medians. One first read and
one contention sample per run. Direct column uses the three release-run
baselines. [Raw samples](performance-samples.json) include per-run median
and nearest-rank p95 arrays. Individual runs varied substantially.

| Operation | Direct | Desktop debug | Release |
|---|---:|---:|---:|
| List 1,000 entries | 0.395 | 3.982 | 2.105 |
| Stat one file | 0.016 | 0.945 | 0.887 |
| First 4 KiB of 64 MiB file | 6.332 | 116.940 | 114.749 |
| Reopen and read 4 KiB | 0.113 | 0.795 | 0.732 |
| Read warm 64 MiB in 1 MiB blocks | 12.532 | 40.949 | 34.807 |
| Reopen small cached file, idle | — | 0.816 | 0.787 |
| Same probe during 256 MiB fill | — | 484.432 | 388.596 |

Both folders were temporary siblings on D:. Buffered I/O, OS caches left
enabled, direct reads first. First means absent from vsFS HOT only.
These timings include open/close and Python overhead. They do not measure
raw disk bandwidth, SMB latency or Ollama. The contention probe starts
after observing a partial file and includes scheduling effects. The slowest
debug run had a much slower direct baseline too. Do not attribute the whole
difference between builds to compiler optimization.

## Recommended changes in order

1. **Isolate unrelated reads.** Cache::acquire in crates/vsfs-cache/src/lib.rs
   holds state across metadata checks, copying, sync_all and verification.
   Reserve bytes under a short lock, coalesce waiters by generation, and
   copy outside the lock with bounded concurrency. Release reservations and
   wake waiters on all failures. Test with a deliberately paused fill and
   require an unrelated warm read to complete before resuming it.
   Already leased handles skip acquisition.
2. **Reduce first-read work.** Library::read in crates/vsfs-fixture/src/library.rs
   blocks the dispatcher until the full file is local. For large files evaluate
   pending reads, cancellation and verified range caching. Never serve
   a partial whole-file object. Current finish_session also discards all
   cached files on unmount. Persistent reuse requires a durable generation
   index and revalidation before reuse.
3. **Trim metadata traffic.** Both security lookup and open walk ancestors,
   query metadata and intern a path. The first read can query source metadata
   again in the adapter, cache and verifier. Reuse validated handle metadata
   within a request and limit path registration to files needing a cache key.
   Keep reparse protections and strict generation checks. Trace SMB operations
   under the actual user before estimating network savings.
4. **Reduce cost as the library grows.** Each miss sums all sizes and sorts
   eviction candidates even when space is ample. Maintain a byte counter
   and sort only under pressure. The path map grows until unmount. Startup
   also enumerates the entire root and directory buffers are filled eagerly.
   Measure memory and time to first page on a large directory.
5. **Use optimized binaries and trim idle UI work.** Release listings were
   faster in two of three runs, but release alone left contention intact.
   Package matching release binaries with the GUI. After READY, stop reopening
   the log every 200 ms in App.poll and just monitor process exit.

## Reproduction

With the local SDK, binding checkout and LIBCLANG_PATH described in
[rust-fixture.md](rust-fixture.md), build both variants. Run from the project
root on Windows with a free P: through Z: letter and at least 4 GiB free.
The script creates its own local files and does not use the saved profile.

    cargo build --locked --offline --bin vsfs-library
    cargo build --locked --offline --release --bin vsfs-library
    python tests/performance.py --profile release
    python tests/performance.py --profile debug

Repeat the pair three times. Each run checks the backend reported exactly
three fills. The next validation should use an isolated SMB export with 1,
4 and 16 readers plus larger files, measuring both new opens and existing
handles and recording actual NAS bytes transferred.
