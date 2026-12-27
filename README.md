# vsFS

## Build from source on Windows 11

Install WinFsp with its SDK, Rust MSVC, Visual Studio C++ build tools,
libclang and Python 3.11+ with Tk. Set `LIBCLANG_PATH` to the directory
containing `libclang.dll`. From the repository root, run these commands
in PowerShell to fetch the pinned bindings, build both backends and launch.

```powershell
git clone https://github.com/SnowflakePowered/winfsp-rs.git .tools/winfsp-rs
git -C .tools/winfsp-rs checkout --detach 8356f197ddc6df7cdca8a6c3002c23a221c559b3
cargo build --locked --target-dir target/fleet --release --bin vsfs-library
cargo build --locked --bin vsfs-drive
python vsfs_gui.py
```

## Windows drive and notification area

Open `Start-vsFS.cmd`. Choose a name, HOT, COLD and a free letter.
Select **Save drive** and **Mount drive**. Use **Add drive** for another
profile. Pick separate storage folders and a different letter per drive.
The sidebar switches between drives without unmounting them. The tray
provides independent sync and unmount actions. Exit stops all drives.
Removing an unmounted profile leaves files in place.

**Expire idle HOT** controls clean cached reads per drive. The timer starts
when the final reader releases a file. The worker checks every 30 seconds
or sooner for shorter intervals. Quota pressure can evict clean files sooner.
**Until unmount** disables time-based expiration. Unmount clears the clean
cache. Staged writes, including published local copies, remain in HOT.
Changes apply at the next mount. Run `python tests/multi_smoke.py` to test
two simultaneous local mounts, independent sync and saved settings.
Profiles without a name default to **vsFS**. Remount to apply changes.
The name is a Windows volume label of up to 32 UTF-16 units.

Closing the window while mounting or mounted keeps vsFS running in the
notification area. Click its icon to restore the window or right-click for
unmount and exit controls. Check the hidden icons menu if needed. If the
tray is unavailable the window minimizes instead. **Exit vsFS** requests
a clean unmount before quitting. Closing an idle window exits.

During startup the status shows the current step and elapsed time. The
initial COLD connection has a 30-second limit. **Cancel mount** interrupts
that connection. Later steps finish their current operation before stopping.
If startup fails, check the displayed error, drive letter and NAS access.
Per-attempt logs are in `.tools/gui-*.log`.

## Background uploads (Windows folders and SMB)

Mount using the desktop app. While mounted, including in the tray, a worker
checks staged files every two seconds and uploads each file after 15 seconds
without a detected change. **Sync now** in the window or tray bypasses the
wait. Close the editor first if it buffers writes. The app and tray report
pending work, verification, conflicts and retries. Pending files survive exit
and are rediscovered on the next mount. Allow uploads to finish before
unmounting. In-flight Windows network calls may delay shutdown.

The worker reads the active mount's canonical paths. It uploads to a unique
sibling on COLD, flushes it and checks SHA-256 against the local data. It
verifies the published bytes before saving a receipt in HOT. A changed or
missing known destination causes a conflict. For edits of existing files
the backend records the original content digest on first staging, even
when overwriting. Older staged files without a baseline can populate a
missing destination or match identical bytes. Different existing content
requires review. Back up both versions separately, reconcile changes and
use **Sync now** to recheck. Transient errors retry after 15 seconds.
A disconnected mount may require reconnecting and remounting.

Use a trusted, writable share supporting Windows sharing modes and rename by
handle. Updates move the verified previous file aside before installing the
new file without replacement. There is a brief gap between these operations.
If interrupted, inspect any .vsfs-previous-* and .vsfs-upload-* siblings
before manual recovery. Files inherit permissions on creation. Metadata,
alternate streams, empty directories, rename and deletion are not replicated.
The HOT overlay remains in place and can mask later remote changes. Receipts
track local file identity, length and modification time. A clean queue does
not audit external NAS changes. Keep backups of HOT and COLD.

Uploads apply to desktop Windows/SMB library mounts only. NFS, the fixture
and standalone command-line mounts have no background publisher.
Run `python tests/sync_smoke.py` and `python tests/gui_smoke.py` for local tests.

## NFSv4.1 desktop preview

Enter an IP in **NFS server IP**, select **Find shares** and choose a
readable directory from the COLD dropdown. Discovery lists the NFSv4.1
pseudo-root using the configured anonymous identity, then probes each
directory. Some servers hide the root or expose nested exports.
Enter `nfs://host/export/path` in COLD using the exact NFSv4.1
namespace shown for the NAS export. For example, replace the path in
`nfs://192.0.2.10/your-export`. The existing Windows UNC path continues
to use Windows file APIs. An SMB share name does not confirm an NFS path.
Use a fresh dedicated local HOT folder for each different URL. Never remove
the previous HOT staging directory to change protocols. Unmount before
switching, then use Mount drive. Save drive only after verifying the
selected library. The test-drive button does not use NFS.

The experimental client connects directly over TCP (default 2049) using
AUTH_SYS UID and GID 65534 and anonymous READ stateids. It requires a trusted
LAN and an export granting that identity read and directory traversal access.
There is no Kerberos, encryption, privileged source-port support, automatic
session recovery or fallback to SMB. Remount after connection loss.
Only regular files and directories are supported. Server names are case
sensitive. Avoid trees with case collisions or names invalid on Windows.
The client uses one synchronous session slot, so throughput may be lower
than SMB. Large cold fills remain subject to dispatcher timeouts.
Write operations stay in private HOT staging. No NFS writes are sent.

Run `python tests/nfs41_smoke.py` after building. This uses a synthetic TCP
server and a real WinFsp drive. UniFi hardware interoperability, lease recovery
and comparative SMB/NFS performance have not been verified.

Windows 11 desktop preview. Open `Start-vsFS.cmd`, choose existing HOT and
COLD folders and a free drive letter, then click **Mount drive**. Save
profile remembers the fields for the next launch. Unmount the test drive
first if it occupies your chosen letter. A blank COLD directory produces
an empty drive. Explorer shows COLD capacity and free bytes available to the
mounting account. Actual writes must also fit on HOT with a 2 GiB reserve.

The desktop library creates files and directories and stages changes to existing
files under HOT/.vsfs-pending/files. This private tree takes precedence on the
same PC after remount. Keep it backed up. It is the only copy of unpublished
changes. A source.txt marker binds a HOT folder to its COLD root. Use a
separate HOT folder for each library. Conflict resolution is manual. Virtual drive
rename and deletion are unavailable. Editors that require atomic rename on save
may fail. Use trusted private NTFS storage. A clean read cache is separate
from pending files. The synthetic test volume remains read-only.

The desktop library uses WinFsp under the current Windows account. It lists
the COLD tree and copies a file to a private session directory inside HOT on
first read. HOT must be on a fixed local drive. Use a dedicated folder with
private permissions. The starting cache budget is free space minus 2 GiB.
Files that do not fit fail to read. Concurrent fills share a reservation for each generation. Normal
unmount clears session objects. Interrupted sessions can leave .vsfs- folders.
Reparse points and internal .vsfs- names are excluded. Use trusted storage
with stable file versions. The preview checks file identity, length and
timestamps, without authoritative checksums. Same-metadata replacements
and SMB coherence are unverified. Large slow reads may hit WinFsp timeouts.
No persistent clean cache, push or background service is provided yet.

Build the desktop backend with
`cargo build --offline --locked --target-dir target/fleet --release --bin vsfs-library`
and the test drive with `cargo build --offline --bin vsfs-drive` using the SDK,
binding checkout and LIBCLANG_PATH in docs/rust-fixture.md. Run
`python tests/library_smoke.py` and `python tests/gui_smoke.py` on Windows.
Both use isolated local directories and free drive letters. The library
test exercises nested Unicode names, empty folders, concurrent and mapped
reads, COLD capacity, local writes, Windows file copy and remount persistence.

`vsfs.py` provides drive definition `create`, `list`, and `doctor` commands.
`cache_model.py` is an executable Python reference for the intended Rust cache
contract, tested using disposable local fixtures. Run
`python -m unittest test_cache_model test_vsfs -v`.

The reference cache verifies digests, hides incomplete fills, retains active
objects and protects pinned objects from quota eviction. It serializes fills
with one process-local lock and rehashes cache hits; this is not the production
performance design. Pins and access history are not persistent. It does not
implement dirty staging, recovery, actual volume free-space reservation,
cross-process coordination, NAS confinement or WinFsp handle lifetimes.
Only use it with trusted isolated fixture directories and one Cache instance.

Run `powershell -NoProfile -File scripts/Check-Prerequisites.ps1` to inspect the
development prerequisites. See [Phase 0](docs/phase-0.md) and the
[backend decision](docs/ADR/0001-windows-backend.md).

The NAS remains authoritative. All spike tests must use isolated fixtures.
Production NAS paths and existing Ollama stores must not be used for testing.

## Measuring Windows write throughput

Build the desktop backend above and run
`python tests/write_perf.py --size 256 --runs 5`. This copies one warm
source through CopyFileW into separate new files directly on the project
volume and through a disposable WinFsp drive backed by that same volume.
It rotates destination order, excludes one warmup, and verifies SHA-256
outside each timed copy. Add `sync write fleet` to include an existing older
target/sync release build. Allow space for the source and one full copy per
destination per run plus warmup and the 2 GiB HOT reserve. The benchmark
measures buffered local staging, excluding the publisher and NAS.

The desktop writer keeps a checked handle and directory guards per open
stream until flush, cleanup or close. With more than 256 MiB above the HOT
reserve, all writers share a free-space estimate for up to 16 MiB of growth
or 100 ms. Other processes can consume space between checks. Near the
reserve, each growth request checks free space directly.
