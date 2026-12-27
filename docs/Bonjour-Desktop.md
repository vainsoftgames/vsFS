# Live Mac and Windows desktop recovery

**27 December 2026 UTC · MacBook Neo on Wi-Fi · Windows 11 on Ethernet · UniFi Drive over SMB**

**Build 11 met the five-second target on all three restarts.** After the Windows backend restarted, the Mac found the same paired Windows desktop automatically. It authenticated a connection within 0.61 s, restored all four connections within 0.61 s and verified the first 512 KiB Windows HOT file within 3.05 s. No manual reconnect, new pairing or Mac remount was needed between rounds.

## Measured seconds

The Mac starts a monotonic timer immediately before writing the start signal. That includes Windows noticing the signal, starting the production backend, mounting WinFsp, warming five previously unused files through the drive and the return transfer. The first two columns measure earlier milestones. **Warm** is when the Mac saw the Windows receipt. **File** is when the Mac verified the SHA-256 and the peer byte counter. **Excluded** starts a separate clock on the subsequent stop request and ends when the Mac sees no active connection.

| Mac build | Previous outage | Online | All four | Warm | File | Excluded |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| 11 | Initial mount | 0.508 | 0.508 | 3.095 | 3.279 | 0.495 |
| 11 | 65.08 s | 0.500 | 0.501 | 2.923 | 2.991 | 0.394 |
| 11 | 1.03 s | 0.607 | 0.607 | 2.970 | 3.043 | 0.137 |
| 11 | 4.03 s | 0.437 | 0.515 | 2.981 | 3.047 | 0.310 |
| 10 | Initial mount | 0.438 | 0.511 | 2.911 | 2.997 | 0.213 |
| 10 | 65.19 s | 0.414 | 0.494 | 2.504 | 2.576 | 0.304 |
| 10 | 1.08 s | 0.434 | 0.434 | 2.144 | 2.232 | 0.304 |
| 10 | 4.05 s | 0.525 | 0.525 | 2.780 | 2.912 | 0.197 |

The median restart-to-file time increased from 2.576 s to 3.043 s. Most of the difference appeared before the warm receipt. With just three restarts per build, these observations cannot isolate a cause. On build 11 the individual Windows peer reads took 35–42 ms, and the offline SMB reads took 20–27 ms. The test used different small files in a fixed order, so these observations cannot establish which source offers higher throughput. See the [transfer benchmark](../macos/Bonjour-vs-SMB.md) for that question.

## What ran

- The installed signed Mac app managed the test mount. In build 11 its single GUI also managed the ordinary SMB library using the same HOT, COLD and mount paths. Only the test drive was paired. The original saved profile was unchanged.
- On the signed-in Windows desktop, an isolated instance of the real Tk drive manager mounted and stopped the production WinFsp backend through its normal drive methods. It loaded the pinned initiator DLL. Windows used a temporary CurrentUser DPAPI identity and reopened it successfully. No permanent peer pairing was added. The test suppressed tray and upload activity.
- Each run kept the same Mac GUI, test mount and Windows GUI. It used four distinct Windows backend processes. One initial idle interval exceeded 32 seconds. Each Windows backend exited cleanly. The tests exercised backend restarts, not a PC reboot, pulled cable or loss of the NAS. The [earlier lab runs](Bonjour-Recovery.md) separately cover abrupt exit and silent connections.
- In each run Windows warmed 20 new files. The Mac verified four peer reads totaling 2 MiB and six SMB reads totaling 3 MiB while the peer was offline. Each offline read skipped the peer. The Mac recorded no failed peer requests or peer misses. Windows also verified a 512 KiB read from the Mac. The Windows warm-up misses were expected on new entries.
- The two builds used independent synthetic data and temporary identities. The first run predated the Mac single-instance guard. The earlier ordinary GUI was no longer running when checked after that run. It was restored from the saved profile. The cause was not established. The test GUI and test mount stayed up in both runs.

## Replay

The [build 11 record](../macos/Tests/results/bonjour-desktop-0.4.1-11.json) and [build 10 record](../macos/Tests/results/bonjour-desktop-0.4.1-10.json) omit device keys, public IDs, filenames from the user's library and host paths. The [offline checker](../macos/Tests/check_desktop_recovery.py) verifies build pins, event ordering, timers, distinct worker processes, byte counters, file hashes and the strict five-second cutoff. Run from the project root.

```sh
python3 -B macos/Tests/check_desktop_recovery.py
python3 -B macos/Tests/check_desktop_recovery.py macos/Tests/results/bonjour-desktop-0.4.1-10.json
```

[Mac package](../macos/VERIFICATION.md) · [Windows installation](bonjour-windows-results.md) · [Daybreak changes](Daybreak-0.4.1.md)
