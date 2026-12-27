# vsFS 0.2.1 on MacBook Neo Wi-Fi

For the subsequent fix to intermittent six-second waits, see [HOT write measurements through 0.3.0](HOT-Write-Results.md).

For the COLD storage decision, see [SMB 3.1.1 and NFS 4.1 on UniFi Drive](NFS-vs-SMB.md). The measurements below compare two versions of vsFS over SMB.

The biggest gains on this Mac were for scattered reads and replacement saves. For twelve 4 KiB probes, vsFS requested **7 MiB instead of 48 MiB** from the NAS. The 16 MiB replacement was ready locally after **28 ms on average**. The original moved through the background backup and verification path.

## Measured results

These are arithmetic means of two runs of each signed build with the full workload. The runs alternated 0.2.0 and 0.2.1. The [raw counters and times](Tests/results/wifi.json) include both individual runs. Wi-Fi rates varied and small differences between means should be treated cautiously.

| Operation | 0.2.0 | 0.2.1 |
| --- | ---: | ---: |
| 12 scattered 4 KiB reads, cold | 470 ms | 154 ms |
| Data requested from COLD for those reads | 48 MiB | 7 MiB |
| Same reads after remount | 41 ms | 10 ms |
| Save a replacement 16 MiB file in HOT | 177 ms | 28 ms |
| Data requested from COLD during that save | 16 MiB | 0 B |
| Sync that replacement, including verified backup | 1.49 s | 1.20 s |
| Read 64 MiB, cold | 104 MiB/s | 109 MiB/s |
| Read 64 MiB after remount | 666 MiB/s | 609 MiB/s |
| Stage an in-place change to a warm 64 MiB file | 68 ms | 112 ms |
| Open 16 small files, cold | 136 ms | 136 ms |

**Tradeoffs.** Sequential reads from HOT were about 8% slower in this small sample. Staging the in-place change took about 43 ms longer. The earlier build requested all 64 MiB from SMB for the edit, but macOS already had that file in memory. The tuned build used the existing HOT ranges, avoiding that dependency on the system cache. In both versions a warm sequential read requested zero NAS file payload after a remount. Native memory caching contributes to the rates, so they do not measure raw NVMe speed.

## What changed

- Requests begin with 512 KiB ranges. Independent first reads can run concurrently. When the reader covers at least six of the eight ranges in the preceding 4 MiB window, vsFS can fetch the next window in one fill. Existing partial windows stay in their original layout. The private Mac mount uses three read-ahead requests.
- macOS can restore an unchanged modification time while creating a Finder sidecar immediately before truncation. vsFS skips that no-op. Replacing a large file avoids copying its old contents to the NVMe first.
- An in-place save reuses validated cache ranges of the same NAS revision and fetches any gaps. The status value `reusedForEdit` counts bytes reused during staging. The application rechecks the NAS revision after copying.
- The previous-version backup remains mandatory. The tested SMB connection did not support a filesystem clone or atomic swap. A 16 MiB replacement of a 16 MiB original therefore sent about 32 MiB in the sync phase. Retaining that behavior protects the original. The sync time in the table excludes the normal 15-second idle delay.

## Connection and method

The Mac reported an Apple A18 Pro, 8 GiB memory, 802.11ax on 6 GHz with a 160 MHz channel and a 2,161 Mb/s transmit link rate. Eight probes to the UniFi Drive averaged 1.98 ms with no loss. The NAS has a 10 Gb/s uplink according to its owner. Direct SMB 3.1.1 reads in the four runs ranged from 112 to 134 MiB/s. The end-to-end path includes Wi-Fi, the access point, the network, storage and both SMB endpoints. These measurements cannot isolate a specific hardware bottleneck.

[Tests/wifi.py](Tests/wifi.py) creates fresh random data in a unique folder on the mounted SMB share. It requests `F_NOCACHE` for the initial writes and samples SMB session counters around each operation. The first 64 MiB reads each received about 64 MiB over SMB. The test checks file content, ejects and remounts disposable volumes for warm reads, verifies the previous-version copy and removes the fixture. SMB counters include metadata and other applications sharing the session. vsFS counters measure its own file requests. The temporary test used a 192 MiB cache and a long idle delay to separate the save and publish timings. A separate [automatic sync test](Tests/autosync.py) verified the installed 15-second policy with new files, edits, competing versions, open handles, retry and remount.

To repeat from the project root with the installed app and a mounted SMB folder, run

```sh
python3 -B macos/Tests/wifi.py "$HOME/Applications/vsFS.app/Contents/MacOS/vsFS" \
  --nas /Volumes/vsEarth/projects/vsFS --size-mib 64
```

The test needs about 250 MiB temporarily on the NAS plus local working space. For a clean comparison, avoid other transfers during the run. No Wi-Fi, NAS, SMB security or administrator settings were changed.
