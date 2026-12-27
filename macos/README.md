# vsFS for Mac

**0.4.1 · build 11** · [Live desktop results](../docs/Bonjour-Desktop.md) · [Directory and connection limits](../docs/Daybreak-0.4.1.md) · [Windows recovery tests](../docs/Bonjour-Recovery.md) · [SMB recovery and replicas](../docs/HA.md) · [HA tests](../docs/HA-Verification.md) · [Links](../docs/vsfs-links.md) · [Updates](UPDATES.md) · [HOT write measurements](HOT-Write-Results.md) · [Verification](VERIFICATION.md)

vsFS presents a named volume in Finder. It reads the library from COLD, keeps frequently read data in HOT, and stages new files and edits on the Mac. After 15 idle seconds per file, vsFS syncs new files and edits automatically. It chooses the newer version and keeps a verified backup when it replaces a different version.

## Open your library

One vsFS app manages all your volumes for the current Mac user. Opening it again brings back the drive window. A second launch carrying a `vsfs://` link passes the link to the running app. Command-line operations and the update worker can still run while the app is open.

1. Connect the existing **vsEarth** share in Finder.
2. Open `~/Applications/vsFS.app`. Select **vsFS** and click **Mount Drive**.
3. Click **Open in Finder**, or point an application at `~/vsFS`. Closing the window leaves the mounted drive in the menu bar. **Quit vsFS** ejects drives owned by this app.

| Setting | Initial value |
| --- | --- |
| Volume | `vsFS`, mounted at `~/vsFS` |
| COLD | `/Volumes/vsEarth/projects/vsFS` on the existing SMB share |
| HOT | `~/Library/Application Support/vsFS/HOT` on local APFS |
| Clean cache | 2 GiB, with 512 KiB ranges for seeks and up to 4 MiB for streams |
| Free space to keep on HOT | 4 GiB |
| Expiration | 30 days since the last read observed by vsFS |
| Auto sync | 15 idle seconds per file, newest modification time wins |

The server returns `projects` in lowercase. Use that spelling on both protocols. The Mac volume reports COLD's total and available capacity, including the effect of any NAS quotas. The tested library reported 119,951,157,362,688 bytes (119.95 TB, about 109 TiB). Local staging remains limited by free NVMe space and the configured reserve.

## Links, Finder and startup

The mounted drive uses the vsFS artwork. The icon is presented locally through the volume. It takes no space on the NAS and creates no pending save.

- Click the chain beside the drive path or choose **Edit → Copy vsFS Link**. Use **Edit → Copy Link to Item…** for a file or folder. In Finder, the **Copy vsFS Link** service can also accept selected items.
- Open `vsfs://vsFS/` to show this library. A link such as `vsfs://vsFS/Projects/Clip%201.mov` selects a file in Finder without running it. An ejected drive asks before mounting. The same drive name must already be saved on each device. For apps that expect a filesystem path, continue using the mount at `~/vsFS`. See [portable links and platform rules](../docs/vsfs-links.md).
- **vsFS → Startup…** has two independent opt-in settings. Launch the app at login and select drives to mount when vsFS opens. The app waits up to five minutes for an external disk or mounted SMB share. Connect the share in Finder first. A direct NFS volume that requires a reserved port stays manual.
- **vsFS → Updates…** checks VainSoft App Store for release notes and signed updates. The Mac checks on launch at most once a day per installed version by default. Download and install are manual. [Update and packaging details](UPDATES.md) cover patches, complete packages and recovery.

## Add a volume

Click **New Volume**. Enter the name, select a local parent for the mount, choose a dedicated HOT folder on a local APFS drive, and select a mounted NAS folder or **NFS 4.1**. **Check Storage** tests access and can create the local HOT directory. It leaves a new cache unbound. Choose **Create & Mount** or **Save Only**.

Each volume needs a distinct name, HOT folder and mount location. The mount folder must be empty and owned by you. The first successful initialization binds HOT to the specific COLD source. Use a fresh HOT folder when changing source or protocol. Avoid editing the same NAS files through two mounts at once. Eject before changing the volume name or storage folders.

While mounted, the sliders button or **Command–Comma** opens **Cache & Sync**. Set the idle time for sync from 1 to 3,600 seconds. Change the cache limit, free-space reserve or expiry independently and click **Apply**. Choose seconds, minutes, hours, days, **On eject**, or **Never**. The last two options respectively clear clean blocks on eject or disable idle expiration. Pressure may remove older clean blocks sooner. Pending data does not expire. macOS can serve reads from memory without a request to vsFS, so idle time reflects reads the app observes.

## Overnight NAS maintenance

Mount an SMB library while it is online once with this version. vsFS remembers the original share and folder, observed names, file versions and COLD capacity. When the NAS disappears the drive stays mounted. It can also restart offline with the same profile and intact HOT data. The capacity shown during an outage is the last known COLD capacity. Available space for new queued work still depends on local storage and its reserve.

- In **Offline** mode, open pending work and verified cached ranges. An optional approved replica can supply other selected content. Seeing a name does not imply that all its bytes are available. A missing range returns an error. An in-place edit that needs unavailable original data must wait.
- Save new files and supported edits on HOT. vsFS preserves them across restarts and suspends publication until the original library is verified. The idle timer is per file. On return, eligible changes reconcile automatically with verified backups. Keep the Mac and HOT disk safe until sync finishes.
- vsFS checks the mount and retries a silent SMB reconnect when macOS has saved access. If the app asks you to sign in, reconnect the original share in Finder. Use the original server name, mount path and folder. A different share, same-named empty directory or different library leaves the queue on HOT. Avoid clearing clean cache data during an outage.

## Optional Linux replicas

Read the [HA guide](../docs/HA.md) before pairing. A separate operator chooses the folders held on each local server disk. With the SMB volume ejected, use **Volume Settings → Add Replicas** to enter two to four authorized servers. This is off by default. New approvals need matching versions on two servers plus access to the original SMB file. During an outage, one surviving server can supply an approved version. Writes remain local until SMB recovers.

**Heartbeat** shows each server's state, last contact and next check. The Mac checks about every 15 seconds. A failed check or 30 seconds without confirmation takes a server out of reads. Unavailable servers are rechecked in the background at increasing intervals up to a minute. The local command `status` exposes this data under `haNodes`.

## Wi-Fi performance

vsFS starts with 512 KiB cache ranges for previews and random reads. It fetches up to 4 MiB at a time when a reader has covered at least three quarters of the preceding 4 MiB window. The first ranges can arrive concurrently. Cached ranges survive remounts and the previous 4 MiB cache format remains readable. A large replacement can save locally without downloading the original first. In-place edits reuse clean ranges whose NAS file ID, size, birth time and modification time still match, fetching gaps from COLD. Automatic sync still verifies the old and new versions.

The dashboard shows bytes requested by vsFS. A zero NAS read count on a warm remount means vsFS requested no file payload from COLD. It still checks metadata, and macOS can cache reads independently. The upload meter counts the new payload. Backup writes and verification have additional costs. See the [original Wi-Fi measurements](PERFORMANCE.md) and [HOT write diagnosis and retest](HOT-Write-Results.md). Version 0.3.0 reduces the local write size to 256 KiB and the server queue to eight while retaining 512 KiB reads.

## Optional Bonjour peer cache

[Windows HOT vs UniFi SMB on Wi-Fi](Bonjour-vs-SMB.md) covers two-way interoperability and 120 measurements. SMB was faster overall on this network.

A Mac and Windows prototype can use another trusted machine’s clean cache for reads. It is **off by default**. Each device still needs independent access to the same SMB library. Peer devices cannot publish or sync changes to each other. All writes and version decisions go through the NAS.

1. Use a private IPv4 LAN and a dedicated test library on both machines. For an existing volume, eject first. Open **Volume Settings… → Pair Device…**. The Mac build must contain the optional peer library.
2. Exchange the public IDs through a trusted channel and confirm the exact IDs on both sides. Select **Use This Device**, save and mount. Pair one device per volume. To stop sharing, eject, choose **Manage Pairing… → Remove Pairing** and save.
3. Read the same file at each end. A device uses its local data first. On a miss, it checks SMB metadata and may ask the paired device for a verified range. The peer choice considers recent transfer times. Unavailable, changed, untrusted or slow responses fall back to SMB. The dashboard reports peer traffic when enabled.

A trusted peer can supply content the receiver has never seen. Integrity checks cannot detect a deliberately dishonest provider or every edit with preserved size and timestamps. Pair only devices authorized for all the same data. The [protocol and trust model](../docs/bonjour-handoff.md) and [Windows test record](../docs/bonjour-windows-results.md) describe the limits. The live two-way benchmark used real Windows NVMe objects and a version-matched metadata fixture on Windows. The Mac checked SMB directly.

vsFS checks one idle connection at a time, about 450 ms after the previous check finishes. If one fails, it checks the remaining idle connections together. Reads skip any connection that has gone 30 seconds without a verified reply, including after sleep. When Windows returns, the existing Mac volume can use it again without a remount or another pairing. On this LAN the [Windows initiator](../docs/bonjour-handoff.md#windows-artifacts) found the Mac and supplied verified files in both directions without a Windows TCP listener. See the [recovery measurements](../docs/Bonjour-Recovery.md).

## Direct NFS 4.1 on UniFi Drive

The installed volume uses the existing SMB connection. In the [UniFi Drive Wi-Fi comparison](NFS-vs-SMB.md), SMB read uncached files faster through vsFS. The SMB account could not read files published through NFS with the current access settings. Use separate test data when evaluating NFS.

To try native NFS without reconfiguring it, eject **vsFS** and use **New Volume** with a new name and HOT folder.

1. Select **NFS 4.1**, enter `192.168.1.102` and choose **Find Shares**. Discovery combines a read-only NFS 4.1 root listing with advertised export names. **This Mac listed** means the server explicitly named the local IP. **Other IPs** means its advertised list contained only other addresses. A listing alone does not guarantee access.
2. Choose `/vsEarth` and set **Export path** to `/vsEarth/projects/vsFS`. The field accepts subfolders. You can enter the path directly on servers that hide export lists.
3. Enable **Reserved client port** for this UniFi Drive. Confirm the macOS authorization dialog when checking or mounting. macOS can also ask for authorization when finding shares with this setting enabled. vsFS never receives or stores the administrator password.
4. Use **Check Storage**, then **Create & Mount**. macOS mounts the selected export privately on TCP 2049. The app releases that mount on eject. Your existing SMB connection stays separate.

If access fails, verify the Mac's current IP in the share's NFS client list, the export spelling and the reserved-port setting. The live UniFi connection required a reserved source port. The NFS option requests version 4.1 explicitly and does not fall back to v3 or SMB. The app uses AUTH_SYS with the server's configured identity mapping. Use a trusted network or a suitable VPN.

## Automatic two-way sync

Work in the mounted volume, such as `~/vsFS`. The HOT folder is managed storage. Files placed directly in it bypass the volume.

- Each new file, edit or rename in the volume starts its own quiet interval. Further writes and flushes reset only that file’s timer. vsFS checks for open files belonging to this Mac user, waits for them to close, and retries. Transfers take additional time. **Sync Now** skips the countdown for ready files and uses the same comparison and backup rules.
- When HOT is newer, vsFS uploads a private snapshot, verifies its SHA-256 digest, saves and verifies the old NAS file as a hidden sibling named `.vsfs-previous-…`, and rechecks both versions before replacing the destination. It verifies the published bytes again. If the local file changes mid-transfer, the newer save stays pending.
- When COLD is newer and a local save is pending, vsFS preserves the displaced HOT file and its SHA-256 record in `HOT/.vsfs-mac/versions` before adopting the NAS version. Choose **Show Local Versions** from the drive actions menu to see those copies. Identical content needs no backup. With identical modification times, a local edit wins if the NAS original is unchanged. If both copies changed, COLD wins and the displaced local save is kept. Keep the NAS and Mac clocks in sync.
- COLD is the library. A background check looks for changes to cached files and refreshes previously read blocks when a remote change settles. A normal read can see the new version sooner. New NAS files appear during directory browsing and load on demand. This keeps a large NAS usable on a small NVMe. It does not replicate the entire NAS.
- The queue shows the per-file countdown, transfers and delays. Temporary errors retry automatically while mounted, initially after five seconds and up to five minutes between attempts. Ejecting pauses sync. Remounting restarts the idle interval. No routine decision or confirmation is needed. If a local write fails partway through, the partial file is withheld until a fresh save replaces it. Neither pending files nor retained versions are removed by cache expiry. Retained versions consume space on their respective drives.

## Reads and recovery

- Browsing names and file attributes does not fetch file contents. Quick Look, an indexer or an application opening data can trigger reads. A cache miss fetches the requested blocks. Concurrent readers share a fill. Blocks are checked against their SHA-256 digest on first reuse after restart and when their local metadata changes. If HOT has too little space for a block, reads can go directly to COLD.
- An in-place edit may stage a complete copy of the original. Allow sufficient HOT space for pending files in addition to the clean cache. Save and close work before ejecting. A normal eject refuses busy files.
- Pending files remain visible in the app after eject. The export button on a pending row can save a separate copy outside HOT, COLD and the volume. After an unexpected exit, reopen the same profile and mount again. vsFS can release its own abandoned mount and recover its own interrupted upload. It leaves other publishers’ locks alone.
- **Clear Read Cache** removes unused clean blocks. Preserve the entire `HOT/.vsfs-mac` tree when recovering or moving unpublished work, including the SQLite index, its journal files, `versions` and `pending`. Never delete the tree to clear the cache. Unindexed files stay in place for recovery.
- The mounted drive protects published files and folders against delete and rename. New unpublished items may be renamed or removed. Symbolic links, devices, nested mounts and ambiguous case collisions are unsupported. Finder sidecars such as `.DS_Store` and AppleDouble files stay local. Publishing covers ordinary file contents. It does not replicate ACLs, resource forks or full extended metadata.
- COLD must be reachable for normal browsing and version checks. The cache checks the NAS file identity, size and timestamps. External changes can take time to appear. Avoid simultaneous writers. A per-file sibling lock coordinates participating vsFS Mac clients. On servers lacking exclusive rename, the final existence check and rename are separate operations. Other software can race them. This build has no central lease server or coordinated model downloader.

## Command line

Use `./macos/vsfs` from the repository root, or call `~/Applications/vsFS.app/Contents/MacOS/vsFS` directly. The wrapper prefers the installed copy. No background service is required to inspect saved settings.

```sh
./macos/vsfs volumes
./macos/vsfs doctor
./macos/vsfs status
./macos/vsfs pending
./macos/vsfs link
./macos/vsfs --volume vsFS link "Projects/Clip 1.mov"
./macos/vsfs resolve 'vsfs://vsFS/'
./macos/vsfs check-updates
./macos/vsfs discover 192.168.1.102
./macos/vsfs discover 192.168.1.102 --reserved-port
```

For a separate NFS profile, use a unique name and HOT folder. The last command runs in the foreground. Use a second terminal for commands while it is mounted.

```sh
./macos/vsfs create "vsFS NFS" \
  --hot "$HOME/Library/Application Support/vsFS/HOT-NFS" \
  --cold "nfs://192.168.1.102/vsEarth/projects/vsFS" \
  --expire 30d --sync-delay 15 --reserved-port
./macos/vsfs --volume "vsFS NFS" doctor
./macos/vsfs --volume "vsFS NFS" serve
```

`mount-on-startup on` and `mount-on-startup off` control the selected volume without registering a login item. Use `peer-id`, `peer-pair ID` and `peer-off` for explicit peer setup on an ejected SMB volume. Use `ha-pair IP:PORT@ID IP:PORT@ID` or `ha-off` on an ejected volume to manage replicas. Never exchange private keys.

Use `sync` to skip the countdown for ready files. The older `push` and `push --include-edits` commands now both sync new files and edits. `evict` clears clean blocks. `unmount` requests a normal eject. `apply` reads the saved limits, expiry and sync delay into a running volume. All commands accept `--config FILE` in place of `--volume NAME`. See `--help` for the full list.

The default profile lives at `~/Library/Application Support/vsFS/config.json`. Additional profiles live in the sibling `Volumes` folder. Removing an extra volume archives its settings and leaves data in place. [config.example.json](config.example.json) documents the settings. `syncDelaySeconds` defaults to 15 and accepts 1 through 3,600. `expirationSeconds` accepts a positive duration up to 3,650 days, `0` for never and `-1` for on eject. Use `allowLocalCold` only for disposable local fixtures.

## Build and verify

The app uses SwiftUI, C++20, SQLite and macOS's filesystem client. The Finder-facing mount uses NFSv3 on a private Unix-domain socket in a per-user session directory. This local transport creates no TCP listener. The separate NAS connection uses the selected SMB folder or native NFS 4.1. No third-party driver, kernel extension, login item or change to system security settings is required.

The build targets macOS 14 or later for the current architecture. The tested host used Apple silicon and macOS 27.2.1. Install Xcode or equivalent command-line tools with Swift, clang++, the macOS SDK and Python 3. Go 1.26 or later and CGO enable the optional Bonjour library. The default build detects Go on PATH. Set `VSFS_PEER=1` to require the library or `VSFS_PEER=0` to skip it. Run from the repository root.

```sh
/bin/bash macos/build.sh /private/tmp/vsFS-local
VSFS_PEER=1 VSFS_SIGNING=development /bin/bash macos/build.sh /private/tmp/vsFS-dev
```

The first command builds an ad hoc local app and ZIP in `/private/tmp/vsFS-local`. Build to a fresh local directory to preserve bundle metadata. Copy the ZIP to network storage if needed. The second uses the installed Apple Development identity and `Certs/vsFS_Mac_Dev.provisionprofile`, verifies the bundle identifier and the registered Mac, embeds the app profile, and checks the signature. The DriverKit profile is unused. A development build is for registered Macs and has not been notarized for public distribution. Keep development profiles, keys and signed development archives private. For a separate Developer ID build and store packaging see [distribution instructions](UPDATES.md#packaging).

The build runs core storage tests. For additional checks, point these commands at the exact binary to test. Mount tests create and eject temporary volumes.

```sh
exe="$HOME/Applications/vsFS.app/Contents/MacOS/vsFS"
/bin/bash macos/Tests/sanitize.sh
/bin/bash macos/Tests/updates.sh
python3 -B macos/Tests/links.py "$exe" --windows-codec
python3 -B macos/Tests/icon.py "$exe"
# Use a build with VSFS_PEER=1 for the peer test.
python3 -B macos/Tests/peers.py "$exe"
python3 -B macos/Tests/authorization.py
python3 -B macos/Tests/mounted.py "$exe"
python3 -B macos/Tests/offline.py "$exe"
/bin/bash macos/Tests/stalls.sh
# With VSFS_PEER=1 and an absolute helper path from peer/build-ha.sh
python3 -B macos/Tests/ha.py "$exe" --helper /absolute/new-output/vsfs-ha-darwin-arm64
python3 -B macos/Tests/autosync.py "$exe"
python3 -B macos/Tests/during_transfer.py "$exe"
python3 -B macos/Tests/volumes.py "$exe"
python3 -B macos/Tests/recovery.py "$exe"
python3 -B macos/Tests/nfs41.py "$exe" --discover
```

The NFS fixture uses synthetic data and binds to loopback only. Omit `--discover` for a random port if TCP 2049 is already in use. The recovery test terminates only its own disposable process.

The following optional tests create and remove a unique temporary subdirectory on the specified NAS. The benchmark measures file reads requested by vsFS. macOS's own caches can influence elapsed times.

```sh
python3 -B macos/Tests/peers.py "$exe" --smb /Volumes/vsEarth/projects/vsFS
python3 -B macos/Tests/icon.py "$exe" --smb /Volumes/vsEarth/projects/vsFS
python3 -B macos/Tests/mounted.py "$exe" --nas /Volumes/vsEarth/projects/vsFS
python3 -B macos/Tests/offline.py "$exe" --nas /Volumes/vsEarth/projects/vsFS
python3 -B macos/Tests/autosync.py "$exe" --nas /Volumes/vsEarth/projects/vsFS
python3 -B macos/Tests/during_transfer.py "$exe" --nas /Volumes/vsEarth/projects/vsFS
python3 -B macos/Tests/benchmark.py "$exe" --nas /Volumes/vsEarth/projects/vsFS --size-mib 64
python3 -B macos/Tests/wifi.py "$exe" --nas /Volumes/vsEarth/projects/vsFS --size-mib 64
```
