# Mac verification, 0.3.0 (5)

Tested on 27 December 2026 UTC on an Apple silicon MacBook Neo running macOS 27.2.1. The installed Apple Development build includes Bonjour. The separate build without Go is for regression testing. Neither is a VainSoft App Store release.

## Installed application

| Check | Observed result |
| --- | --- |
| [Private development ZIP](dist/vsFS-macOS-arm64.zip) | SHA-256 `62e912658550a59c6600d09d0d2404f2c319e6e257bee074eb1a6c4b0bca98a5`. Extracted app matched the installed app. Strict nested code signature verification passed. |
| Installed executable | SHA-256 `3a21b13aaee5dd1370a0d00663aa2e572184507287d22cd75d26108d77b3b75e`. Team `EZA8YAV34W`. The signed 0.2.1 rollback archive matched the previous app before replacement. |
| Link launch | Mac Launch Services selected the installed copy. Opening `vsfs://vsFS/` launched it from a cold start and displayed a mount prompt. The original drive was remounted with its saved profile unchanged. The Finder service was registered. |
| Mount | SMB 3.1.1 COLD, APFS HOT, 119,951,157,362,688 bytes total, 2 GiB clean cache, 4 GiB free-space reserve, 30-day clean expiry, 15-second sync delay. The private socket mount negotiated 512 KiB reads and 256 KiB writes. |
| Artwork | The volume icon bytes matched the app icon. Both NSWorkspace and the effective file icon had mean channel difference 0 at the comparison size. An isolated mount and remount confirmed the icon remains read-only and creates no NAS file. |
| Startup and updates | Launch at login and per-volume mounting were off. Update checks were on. Both the live Updates panel and the console client showed no published Mac release. The active drive had no pending changes after upgrade. |

## Repeatable checks

Commands are in [the setup guide](README.md#build-and-verify). All live write tests used dedicated disposable data. The installed library retained its original SMB configuration.

- **Storage and recovery** passed the core tests, address and undefined-behavior sanitizer run, concurrent fills, read-after-remount, failed writes, partial transfers, busy eject, 1,750-entry pagination, independent volumes, automatic expiry, restart and interrupted publication recovery.
- **SMB sync** published two independent saves 15.84 and 15.56 seconds after their last writes. Additional checks passed for open handles, changes during transfer, newest-file selection in each direction, preserved displaced copies, verified backups and a remount.
- **[Performance](HOT-Write-Results.md)** measured 45 concurrent local saves and 18 new or replacement saves across nine Wi-Fi rounds with the installed binary. No individual write reached one second. The separate [SMB and NFS comparison](NFS-vs-SMB.md) used 0.2.1.
- **NFS 4.1** passed kernel mount, discovery, capacity, read, remount, upload, edit and backup checks using a local fixture. Previous live UniFi tests confirmed the need for a reserved client port on this server. The main library stayed on SMB.
- **[Portable links](../docs/vsfs-links.md)** passed a mounted Mac test against the Windows encoder and parser for non-ASCII names, spaces, number signs, plus signs, literal percent escapes and malformed links. Both the signed and no-Go Mac builds passed. The Win32 storage imports were stubbed in this test. It did not register Windows defaults.
- **[Peer cache](../docs/bonjour-handoff.md)** passed ten Go tests with the race detector, including DNS-SD loopback, both object layouts, certificate pinning, timeout handling, integrity and device records. Two temporary Mac clients using local-only Bonjour over a disposable SMB library exchanged 512 KiB in each direction. A mixed stream received 4.5 MiB from its peer and the balance from SMB. Pending and changed files, corruption, an unavailable peer and unpairing were exercised. See [Windows scope](../docs/bonjour-windows-results.md). A live two-computer production transfer remains unverified.
- **[Updater](UPDATES.md)** passed the isolated feed, signed ZIP, actual BSDIFF40 patch, fallback, download preservation, bundle validation, reversible exchange, refusal with pending changes and failed-preparation remount checks. The packaging script rejected both development and ad hoc apps. Developer ID identity detection passed. No login item was enabled, no reboot performed and no application submitted, notarized, published or updated from a public release.

The development ZIP and its checksum live in the private build output directory excluded from version control. Preserve the publisher key separately before moving the release process to another machine.
