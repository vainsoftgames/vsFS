# HOT write delays on the MacBook Neo

**The fix is in 0.3.0 build 5.** We reduced the size and number of writes in flight between macOS and the local vsFS process. Across 45 concurrent-drive saves and 18 saves over a real SMB library, no individual write reached a second. The longest was 44.3 ms. The previous build paused for up to 6.04 seconds in one write. This result is specific to the tested workloads.

## 0.4.0 recovery build

The signed 0.4.0 (7) build was exercised alongside the previous signed 0.3.0 (5) on the same Mac. Across **114 local saves** (66 on 0.4.0), no individual write stalled for a second. The slowest write took 518 ms. Each test used private APFS folders, a long sync delay and digest verification after the save. These are local staging measurements. No server or network speed is implied.

An [initial run](Tests/results/hot-0.4.0-pressure.json) of 18 saves with two new-build volumes showed a 335 ms worst write and 2.60 s median for whole 128 MiB saves. A [48-save comparison](Tests/results/hot-0.4.0-alternating.json) alternated the two versions in ABBA BAAB order, two volumes per build. The 128 MiB medians were 2.59 s and 2.57 s. The 8 MiB medians were 822 ms and 1,704 ms. Times varied considerably across sequential rounds, including the old binary. These measurements prompted a side-by-side check.

For the [paired comparison](Tests/results/hot-0.4.0-paired.json), one volume ran each version. The clients started each save at a barrier with identical random bytes. Thread submission order alternated. Eight rounds at each size yielded 24 matched pairs. The last column is the median of the **within-pair** time differences (0.4.0 minus 0.3.0). Each of the other columns is a separate median. Independent medians can differ from paired results.

| File size and application write size | 0.3.0 save | 0.4.0 save | Median paired difference |
| --- | ---: | ---: | ---: |
| 128 MiB in 1 MiB calls | 648.0 ms | 648.1 ms | +0.08 ms |
| 32 MiB in 64 KiB calls | 146.3 ms | 143.4 ms | −1.72 ms |
| 8 MiB in 4 KiB calls | 205.6 ms | 224.3 ms | +0.15 ms |

Seven of eight small-file pairs finished within 6 ms of each other. The remaining pair took 54.5 ms longer on the new version. This short comparison controls for concurrent load but cannot attribute every delay or predict performance on a different Mac. The earlier multi-second pause between individual writes was absent in all three runs.

```sh
python3 -B macos/Tests/pressure.py "$previous" "$current" --mixed --paired \
  --volumes 2 --rounds 8 --report /private/tmp/vsfs-side-by-side.json
```

Set `previous` and `current` to the executables inside the respective app bundles. Use a fresh report path.

## Where the pause occurred

The first clue came from [comparing SMB and NFS 4.1](NFS-vs-SMB.md). Both protocols could pause while staging a new file. A subsequent run with 0.2.1 reproduced it in one of three mixed SMB rounds. One application write took 6,026.9 ms out of 6,193.6 ms for a 128 MiB save. The final `fsync` took 21.5 ms. vsFS reported zero file bytes read from or uploaded to the NAS during staging.

Two instrumented runs recorded a 6,025 ms and a 6,026 ms gap between consecutive 512 KiB WRITE requests on the **local** Unix-domain socket. In both cases vsFS finished responding to all earlier writes within 22 ms of the previous header. Metadata requests still reached vsFS and finished in under 5 ms. The NFS client counters recorded no new timeout or retry during those writes. The remaining gap was upstream of the storage engine. Reproducing the same problem on three local APFS fixtures removed Wi-Fi, SMB and the NAS from the experiment.

The evidence points to pressure on macOS’s local NFS client and socket buffers. On this Mac the [async write limit](https://github.com/apple-oss-distributions/NFS/blob/main/kext/nfs_bio.c#L2500-L2535) was 128. Multiplying by 512 KiB gives a theoretical 64 MiB window per drive. The [NFS client can request 16 KiB clusters](https://github.com/apple-oss-distributions/NFS/blob/main/kext/nfsm_subs.h#L136-L157). With 65,536 nominal 2 KiB clusters, [XNU’s one-third sizing rule](https://github.com/apple-oss-distributions/xnu/blob/main/bsd/kern/uipc_mbuf.c#L1040-L1078) corresponds to about 42.7 MiB in that class. The observed allocation reached 2,731 clusters. During the sampled pauses only 3–28 remained in use. These system-wide samples show a high-water mark. They cannot prove which kernel wait caused the six-second interval or that all buffers were simultaneously busy.

Increasing the server queue to 128 worsened the problem in a diagnostic run. All four local saves paused for at least five seconds. The [fix in Service.cpp](Sources/Service.cpp) caps the queue at eight instead of 32 and requests 256 KiB writes, keeping six workers and 512 KiB reads. This limits the backlog while preserving flushes, hashes, backups and sync timing. No global kernel, SMB or NAS settings changed. See the [diagnostic measurements](Tests/results/hot-diagnostic.json).

## Reproduction under load

Three independent local volumes each received the same random data at a barrier. Five rounds per size give 15 saves per row. Times include open, all writes, flush and close. Each save was read back, SHA-256 checked and removed before publication. The pressure test measured zero COLD reads and uploads.

| Workload | Original 0.2.1 | Fix only 0.2.2 | Installed 0.3.0 |
| --- | ---: | ---: | ---: |
| 128 MiB, 1 MiB calls, median total | 20,370 ms | 300 ms | 433 ms |
| Slowest 128 MiB save | 28,448 ms | 326 ms | 603 ms |
| Slowest individual write | 6,043 ms | 36.6 ms | 44.3 ms |
| Large saves with an individual write ≥ 1 s | 14 / 15 | 0 / 15 | 0 / 15 |
| 32 MiB, 64 KiB calls, median total | 67 ms | 76 ms | 126 ms |
| 8 MiB, 4 KiB calls, median total | 120 ms | 145 ms | 194 ms |

The [original and fix-only trials](Tests/results/hot-pressure.json) show a tradeoff. Small saves took longer, especially with 4 KiB calls. The [0.3.0 validation](Tests/results/hot-0.3.0-pressure.json) ran later with different system load. Use it to check for stalls. It cannot isolate the cost of each new feature.

## Wi-Fi and SMB 3.1.1

The MacBook Neo used Wi-Fi and an APFS HOT directory. UniFi Drive had a 10 Gb/s wired uplink. Each trial used disposable files in the existing SMB library. Tests ran cold reads, scattered reads, directory scans and small opens, remounted the test drive, read the cached stream, then saved and synced a new file and a replacement. The timer for local saves excludes publication. Sync was triggered explicitly to measure work separately from the normal 15-second idle interval.

| Median, 0.3.0 build 5 | [4 rounds, 96 MiB read](Tests/results/hot-0.3.0-smb96.json) | [5 rounds, 256 MiB read](Tests/results/hot-0.3.0-smb256.json) |
| --- | ---: | ---: |
| First read | 107.9 MiB/s | 91.2 MiB/s |
| Warm read after remount | 508.4 MiB/s | 438.3 MiB/s |
| COLD file data requested on warm read | 0 B | 0 B |
| New / replacement sizes | 32 / 16 MiB | 128 / 64 MiB |
| Stage new file | 64.7 ms | 248.2 ms |
| Sync new file | 1.39 s | 3.26 s |
| Stage replacement | 47.6 ms | 117.9 ms |
| Sync replacement with verified backup | 1.56 s | 3.83 s |
| Worst individual write across all trials | 26.1 ms | 18.3 ms |

All nine runs verified the payloads and retained originals, cleared pending work and left no test locks or temporary uploads. There were no new NFS retries or timeouts during staging. Warm rates include the Mac’s own caching. In these single-binary JSON reports, `baseline` identifies the only binary tested. Version, build and executable digest are recorded in each report.

In [six alternating SMB pairs](Tests/results/hot-paired.json), neither 0.2.1 nor 0.2.2 stalled. The 128 MiB local median went from 142.7 to 147.7 ms. The 64 MiB replacement median went from 62.9 to 71.0 ms. This is why a repeated local pressure workload was important. The improvement was in worst-case waits.

## Repeat the checks

Use a fresh output directory. The SMB test creates and removes its own unique subfolder. It requires write access and spare space. The pressure test uses isolated local volumes. The threshold below applies to any single application write. For paired runs, pass the older executable first and use `--compare "$exe"` with hotbench, or give both positional executable paths to pressure.

```sh
exe="$HOME/Applications/vsFS.app/Contents/MacOS/vsFS"
out="$(mktemp -d /private/tmp/vsfs-report-XXXXXXXX)"
python3 -B macos/Tests/pressure.py "$exe" --volumes 3 --rounds 5 --mixed \
    --limit-ms 1000 --report "$out/pressure.json"
python3 -B macos/Tests/hotbench.py "$exe" --smb /Volumes/vsEarth/projects/vsFS \
    --size 96 --rounds 4 --limit-ms 1000 --report "$out/wifi96.json"
python3 -B macos/Tests/hotbench.py "$exe" --smb /Volumes/vsEarth/projects/vsFS \
    --size 256 --rounds 5 --limit-ms 1000 --report "$out/wifi256.json"
```
