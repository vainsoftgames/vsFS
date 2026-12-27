# vsFS

## macOS

Open [vsFS for Mac](macos/README.md) for the SwiftUI app, named Finder volumes,
local NVMe caching, automatic two-way sync, SMB and direct NFS 4.1 connections.
See the [Wi-Fi measurements](macos/PERFORMANCE.md) for MacBook Neo results.
The Mac source and tests live in [macos](macos/).

## Portable Windows drive links

Save a uniquely named drive and use **Copy vsFS Link** in its settings.
For mounted libraries, **Copy file link** and **Copy folder link** include
the relative item name. A link such as `vsfs://Media/Clips/Take%201.mov`
works on another Mac or Windows machine with the same saved label, regardless
of drive letter. Links disclose the label and item names.

Paste a link in **vsFS Links → Reveal in Explorer**. Confirm before mounting
an offline library. Explorer opens folders and selects files without running
them. Unsaved changes, duplicate labels, test mounts, private metadata and
reparse points prevent item resolution. See the [shared format](docs/vsfs-links.md).

External links require the rebuilt Windows launcher beside the GUI.
**vsFS Links → Register in Default apps** offers vsFS as a per-user candidate
only after confirmation. Choose the handler separately in Windows Settings.
Registration never runs on startup. The launcher forwards incoming links
to the running GUI for the same installation when available.

Run `python tests/windows_links.py` for isolated checks. They use an in-memory
registry, a disposable hidden Windows message receiver and mocked Explorer
selection. Live mount resolution and Windows Default apps remain unverified.

## Windows updates

Open **vsFS → Updates** for the installed version, release notes and a manual
check. Startup checks are optional and off by default. **Get update** tries
a matching patch first. **Full download** always requests the complete ZIP.
See [Windows update verification](docs/windows-updates.md) for the release
format, signing requirements and test coverage.

## Build from source on Windows 11

Install WinFsp with its SDK, Rust MSVC, Visual Studio C++ build tools,
libclang and Python 3.11+ with Tk. Set `LIBCLANG_PATH` to the directory
containing `libclang.dll`. From the repository root, run these commands
in PowerShell to fetch the pinned bindings, build both backends and launch.

```powershell
git clone https://github.com/SnowflakePowered/winfsp-rs.git .tools/winfsp-rs
git -C .tools/winfsp-rs checkout --detach 8356f197ddc6df7cdca8a6c3002c23a221c559b3
cargo build --locked --target-dir target/bonjour --release --bins
cargo build --locked --bin vsfs-drive
Copy-Item target/bonjour/release/vsFS.exe .\vsFS.exe
.\vsFS.exe
```

The Windows launcher and backends embed the shared Mac artwork from
`assets/vsFS.ico` using the Windows SDK resource compiler. Set `RC` to
the full path of `rc.exe` if the SDK is installed in a custom location.
Keep the launcher alongside the Python scripts and assets. The launcher
uses `VSFS_PYTHON` if set, then the bundled runtime or `pythonw.exe` on
PATH. Run `python tests/windows_icons.py` after the release build.

## Optional Bonjour cache sharing on Windows

Sharing is off by default. For Windows x64, review the [native test status](docs/bonjour-windows-results.md)
and [shared transport handoff](docs/bonjour-handoff.md). Run
`.\scripts\Install-Peer.ps1 -Build` to build the library separately and install
the pinned `peer/dist/windows-amd64-initiator` DLL and notice. This client
opens outbound TLS connections and serves peer reads on negotiated reverse
streams without a Windows TCP listener. The installer backs up changed files
in `.tools/peer-backup-*` and checks the staged and installed engine.
`target\bonjour\release\vsfs-library.exe --check-peer` verifies the adjacent
DLL hash, module path and six exports without creating a device identity.
Only pair trusted devices authorized for the same SMB library.

In each drive's Bonjour section, select **Get my ID**. Exchange the two
public IDs privately, paste the other device's ID into **Peer public ID**,
enable sharing, save and remount on both devices. Changing a storage path
clears pairing in the editor. To stop sharing, unmount, clear the pin and save.

Local staged data and clean cache hits take priority. On a clean miss the
backend checks SMB access and file metadata and asks the transport for
each eligible range. The transport uses measured speeds to decide when to
try the paired cache. Missing or rejected ranges come from SMB. The GUI
shows TLS connection count, transferred bytes, misses, skips and failures.
Direct NFS and local folders use their existing read paths.

## Windows drive and notification area

The desktop app requests the shared `assets/vsFS.ico` artwork in Explorer
only after its drive reports ready. An existing custom drive icon takes
precedence. On eject or backend exit the app removes its own unchanged
override and leaves newer customizations in place. The icon uses the
current user's Explorer settings and adds no files to the mounted drive.
Run `python tests/multi_smoke.py` for disposable mounts with isolated
registry and notification adapters.

Open `vsFS.exe` or `Start-vsFS.cmd`. Choose a name, HOT, COLD and a free letter.
The EXE, command file and `python vsfs_gui.py` share one desktop window per
Windows session. Launch again to restore it from the tray or taskbar. Use
the same window to add more drives. Incoming `vsfs://` links wait in order
while the GUI is busy. If all 32 slots stay occupied or shutdown takes more
than ten seconds, retry the launch after the busy message.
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
For IPv4, discovery and mounting try a reserved TCP source port (700–1023).
If none can be bound, or for IPv6, Windows chooses the source port.
Some servers reject high source ports with NFS4ERR_PERM even when the
client IP is allowed. The destination port remains 2049 by default.
There is no Kerberos, encryption, automatic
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
`cargo build --offline --locked --target-dir target/bonjour --release --bin vsfs-library`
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
