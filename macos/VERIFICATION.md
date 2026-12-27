# Mac verification, 0.4.1 (11)

**Installed in `~/Applications/vsFS.app` on 27 December 2026 UTC.** The Mac and Windows apps passed all three live recovery tests with the new limits. See [desktop measurements](../docs/Bonjour-Desktop.md) and [three Daybreak fixes](../docs/Daybreak-0.4.1.md).

| Artifact | SHA-256 |
| --- | --- |
| [Mac archive](dist/vsFS-macOS-arm64.zip) · [checksum](dist/vsFS-macOS-arm64.zip.sha256) | `80bd3b20dac470e0de2005b60073dcd497ebc5a4d19f34ed03a392ddc9c96241` |
| Mac executable | `26256bd0d62fe414b03f44a9fc89e6aeeeafacb6fedbaa1f42f58418a61a6e1a` |
| Signed peer library | `68184d456a981b0c3f13b7c5384941d61df0133e53842117166a2b405ba3794c` |

- The full build used Go 1.27.5 and the registered Apple Development profile. The ZIP was extracted and compared with the build output. The new app and nested code passed strict signature and team checks. This local build was not published.
- Build 10 matched its saved ZIP. The app was idle and no handles were open on the mounted drive. A normal quit and atomic bundle exchange preserved the prior build under `~/Library/Application Support/vsFS/Previous/vsFS-0.4.1-build10-macOS-arm64.zip`. The production profile digest did not change.
- The live retest ran the ordinary library and an isolated paired volume in one GUI, using separate HOT paths and a temporary home. After ejecting the test volume the app reopened the ordinary profile on its own. The mounted drive reported 119,951,157,362,688 COLD bytes, a 15-second sync delay, no pending or unindexed data and no pairing. `vsfs://vsFS/` resolved correctly.
- Seven concurrent secondary launches and one forced bundle launch left the same process, session lock and mounted device. The window displayed the mounted drive after a close and relaunch check. The isolated [launch test](Tests/session.py) verified one owner from eight simultaneous launches, seven focus deliveries, URL forwarding, owner exit, the update gap and restored launch. CLI commands and volume workers remain independent.
- All eight storage groups, seven update groups, the launch test and 23 integration checks passed. Integration covered links shared with Windows, local Bonjour, four HA replicas, two mounted volumes, offline restart and both directions of automatic sync. A disposable local COLD outage was detected in 2.11 s. The original mount resumed 2.12 s after COLD returned. The [HA test](Tests/ha.py) measured 15.18 s to reconcile queued changes with a 15 s quiet period.

## Historical results for 0.4.1 (10)

**Installed and verified on 27 December 2026 UTC.** The [Mac and Windows recovery report](../docs/Bonjour-Recovery.md) covers the earlier tests with Windows test providers. See the [Windows desktop installation](../docs/bonjour-windows-results.md#windows-initiator-installation--27-december-2026) for the WinFsp backend.

| Artifact | SHA-256 |
| --- | --- |
| [Mac archive](dist/0.4.1-build10/vsFS-macOS-arm64.zip) · [checksum](dist/0.4.1-build10/vsFS-macOS-arm64.zip.sha256) | `a26c9c61e160abf236c6831b13f31a91603f0384e2c26ff7b7bb4fa132875ec5` |
| Mac executable | `64db45cdc6c751a79d04e44908b3fb31b17c43f41e4f635f26fe7afdf920d83d` |
| Bundled peer library | `ff4b7f42975bc4d10702e590ec894b2e04e4d0e063e475e9060e3d18a8486630` |

- Verified the Apple Development signature, embedded library and SHA-256 after fresh extraction. The extracted files match the build output. The app is for registered Macs. No public update was published.
- All seven storage test groups passed. Two disposable local volumes passed the signed integration test for pairing, reads in both directions, restored content, pending edits, corrupt or changed content, fallback and unpairing.
- The Mac race suite passed 26 top-level peer tests including local multicast. It also passed 13 tests in the separate replica package. That package's opt-in, real-time timer test was skipped. Ten recovery cases in the Go suite passed 12 more repetitions under the race detector. Tests use pinned TLS and a controlled clock to check the 1.75-second silence timer and 300 ms and 600 ms retries after two interrupted transfers. The live tests use elapsed time on the Mac.
- Rebuilding from the shared source produced the same Go build ID as the Mac library in the archive, and identical Windows DLLs, C headers, native suite and four Windows test executables. The [offline tests](Tests/test_check_heartbeat.py) verified that the replay checker rejected 15 invalid reports, including an exact five-second boundary. A separate collection check rejected the stopped run.
- After the lab runs, the installed 0.4.0 app matched its archived copy. The drive was idle, with no pending files, active fills, syncs or open handles. The app quit normally and ejected the volume. An atomic exchange installed 0.4.1 in `~/Applications/vsFS.app`. Both nested signatures, the team and the file hashes passed verification. The rollback ZIP is in `~/Library/Application Support/vsFS/Previous/vsFS-0.4.0-build7-macOS-arm64.zip`.
- The new GUI remounted the existing drive. Its saved profile matched byte for byte. UniFi SMB was online with 119,951,157,362,688 bytes of COLD capacity, 15-second sync and no outstanding writes. A second instance mounted and ejected a disposable volume on the same SMB share while the original drive stayed mounted.
- **Local GUI check.** Two independent instances of the installed Mac app ran with isolated profiles on loopback. The receiving volume stayed mounted through two full restarts of the other app. The connections returned in 2.986 and 1.639 seconds. Verified 512 KiB peer reads completed in 3.086 and 1.732 seconds from launch. The OS reported that each GUI owned its HOT database and loaded the bundled peer library. These times measure local Mac behavior only.

## Historical results for 0.4.0 (7)

**Previously installed locally, 27 December 2026 UTC.** Apple silicon MacBook Neo with the registered Mac development profile. No public update was published. The Linux servers and the Windows installation were unchanged during the 0.4.0 tests.

### Installed build

| Check | Result |
| --- | --- |
| [Development archive](dist/0.4.0/vsFS-macOS-arm64.zip) | SHA-256 `9659a0bdd961d3d2cdfc38478b0b2752afe51e3933152c1ccc32977bdf5f1a8b`. Matching [checksum](dist/0.4.0/vsFS-macOS-arm64.zip.sha256), fresh extraction, byte comparison with the installed app and nested signature checks passed. |
| Installed executable | SHA-256 `dc74403233a7846dc6d0ce71f797c428e1af11b0f5f2c34555e46798aba14b9a`. Apple Development, bundle `io.vainsoft.vsfs`, team `EZA8YAV34W`. |
| Bundled Go library | SHA-256 `5720ef9f379cab86058c8f4caf18520afa2056cb019e846b074688b29c89c2b5`. Bonjour and HA both off on the existing profile. |
| Upgrade | No open files or pending work. Normal eject, atomic bundle exchange, launch, remount. The saved profile compared byte-for-byte with its pre-upgrade digest. The prior 0.3.0 ZIP matched the previous installation and was retained under the local `Previous` folder. |
| Drive | The saved SMB path `/Volumes/vsEarth/projects/vsFS` was online. `canResumeOffline=true`, 119,951,157,362,688 COLD bytes total, 1 MiB clean HOT, 2 GiB limit, 4 GiB reserve, 30-day expiry, 15-second sync. No pending or unindexed data. `vsfs://vsFS/` resolved to the mounted folder. Per-volume startup stayed off. |

Earlier in the session, the prior SMB mount had stopped responding. Reconnecting in Finder changed the reported host from a Bonjour name to the NAS address. After verifying the source against known file identities and cached content, a backup of the HOT index was saved before rebinding it. That was a one-time repair. Ongoing recovery checks the recorded source and folder identity. A changed source is never silently adopted.

### Verification scope

- **[HA and heartbeat](../docs/HA-Verification.md)** passed the four-provider mount test, real-time per-server backoff and the offline read from a surviving provider in a disposable Ubuntu ARM64 guest. After signing, the portable recovery CLI and replica service received additional fixes for approval metadata, filename matching, Linux storage and in-flight reads. The same signed app passed the final four-provider test with the extracted helper and the Ubuntu guest test with the matching ARM64 binary. All 26 Linux assertions passed. The standalone Windows recovery client was cross-built. There was no deployment to the owner's servers. See [the guide](../docs/HA.md) for what remains available during a partition.
- **SMB and local storage** passed all seven core groups with strict warnings and again under AddressSanitizer and UndefinedBehaviorSanitizer. Five artificial stall and recovery checks passed. The 7-second blocked lookup switched to the local path after 2.01 s. A delayed result could not undo the later recovery.
- **Signed integration tests** passed normal mounting, offline restart, portable links using the Windows codec, multiple volumes, interrupted publication, two-way local Bonjour reads, Finder artwork, automatic sync in both directions and edits arriving during publication. The tests used disposable paths.
- **NFS 4.1** passed discovery and two loopback mount runs, including capacity, cold and warm reads, automatic creation and edit, and preservation of the previous file. A first check sampled the directory between local adoption and removal of the temporary publisher lock. The final test waits for both an empty queue and an idle publisher, then checks exact directory contents after both uploads. The helper syntax and argument tests used no administrator permission.
- **[HOT writes](HOT-Write-Results.md#040-recovery-build)** covered 114 saves across two signed versions. No individual write reached a second. Matching 128 MiB saves completed in a median of 648 ms on each version.
- **[Windows HOT vs SMB](Bonjour-vs-SMB.md)** used a separate controlled two-machine experiment with actual data on the Windows NVMe, a temporary test identity, version-matched Windows metadata and SMB verification on the Mac. SMB won 29 of 30 direct comparisons. All 120 measured reads matched the source. The subsequent [Mac and Windows heartbeat tests](../docs/Bonjour-Heartbeat.md) passed all six interruption cases with 31 verified first reads. The two internal peer failures fell back to SMB in the same read. The Windows test identity stayed in memory. Interactive Windows pairing with CurrentUser DPAPI remains unverified.
- **Startup and updates** passed the isolated signed update feed, full archive, real BSDIFF40 patch, fallback, wrong version and signature rejection, rollback, mount deferral during blocked work, startup with SMB offline and automatic reconnection. No login item was enabled.

[Commands](README.md#build-and-verify) · [Setup](README.md) · [Linux handoff](../docs/vsFS-Linux-Handoff.md)

---

## Historical results for 0.3.0 (5)

Tested on 27 December 2026 UTC on an Apple silicon MacBook Neo running macOS 27.2.1. This previous Apple Development build included Bonjour. A build without Go served as a regression fixture. Neither was published.

### Previous application

| Check | Observed result |
| --- | --- |
| Prior development ZIP | SHA-256 `62e912658550a59c6600d09d0d2404f2c319e6e257bee074eb1a6c4b0bca98a5`. Extracted app matched the installed app. Strict nested code signature verification passed. |
| Installed executable | SHA-256 `3a21b13aaee5dd1370a0d00663aa2e572184507287d22cd75d26108d77b3b75e`. Team `EZA8YAV34W`. The signed 0.2.1 rollback archive matched the previous app before replacement. |
| Link launch | Mac Launch Services selected the installed copy. Opening `vsfs://vsFS/` launched it from a cold start and displayed a mount prompt. The original drive was remounted with its saved profile unchanged. The Finder service was registered. |
| Mount | SMB 3.1.1 COLD, APFS HOT, 119,951,157,362,688 bytes total, 2 GiB clean cache, 4 GiB free-space reserve, 30-day clean expiry, 15-second sync delay. The private socket mount negotiated 512 KiB reads and 256 KiB writes. |
| Artwork | The volume icon bytes matched the app icon. Both NSWorkspace and the effective file icon had mean channel difference 0 at the comparison size. An isolated mount and remount confirmed the icon remains read-only and creates no NAS file. |
| Startup and updates | Launch at login and per-volume mounting were off. Update checks were on. Both the live Updates panel and the console client showed no published Mac release. The active drive had no pending changes after upgrade. |

### Earlier checks

Commands are in [the setup guide](README.md#build-and-verify). All live write tests used dedicated disposable data. The installed library retained its original SMB configuration.

- **Storage and recovery** passed the core tests, address and undefined-behavior sanitizer run, concurrent fills, read-after-remount, failed writes, partial transfers, busy eject, 1,750-entry pagination, independent volumes, automatic expiry, restart and interrupted publication recovery.
- **SMB sync** published two independent saves 15.84 and 15.56 seconds after their last writes. Additional checks passed for open handles, changes during transfer, newest-file selection in each direction, preserved displaced copies, verified backups and a remount.
- **[Performance](HOT-Write-Results.md)** measured 45 concurrent local saves and 18 new or replacement saves across nine Wi-Fi rounds with the installed binary. No individual write reached one second. The separate [SMB and NFS comparison](NFS-vs-SMB.md) used 0.2.1.
- **NFS 4.1** passed kernel mount, discovery, capacity, read, remount, upload, edit and backup checks using a local fixture. Previous live UniFi tests confirmed the need for a reserved client port on this server. The main library stayed on SMB.
- **[Portable links](../docs/vsfs-links.md)** passed a mounted Mac test against the Windows encoder and parser for non-ASCII names, spaces, number signs, plus signs, literal percent escapes and malformed links. Both the signed and no-Go Mac builds passed. The Win32 storage imports were stubbed in this test. It did not register Windows defaults.
- **[Peer cache](../docs/bonjour-handoff.md)** passed ten Go tests with the race detector, including DNS-SD loopback, both object layouts, certificate pinning, timeout handling, integrity and device records. Two temporary Mac clients using local-only Bonjour over a disposable SMB library exchanged 512 KiB in each direction. A mixed stream received 4.5 MiB from its peer and the balance from SMB. Pending and changed files, corruption, an unavailable peer and unpairing were exercised. See [Windows scope](../docs/bonjour-windows-results.md). See the later [controlled two-machine test](Bonjour-vs-SMB.md) for separate measurements.
- **[Updater](UPDATES.md)** passed the isolated feed, signed ZIP, actual BSDIFF40 patch, fallback, download preservation, bundle validation, reversible exchange, refusal with pending changes and failed-preparation remount checks. The packaging script rejected both development and ad hoc apps. Developer ID identity detection passed. No login item was enabled, no reboot performed and no application submitted, notarized, published or updated from a public release.

The development ZIP and its checksum live in the private build output directory excluded from version control. Preserve the publisher key separately before moving the release process to another machine.
