# SMB 3.1.1 and NFS 4.1 on UniFi Drive over Wi-Fi

**Keep the existing SMB connection for this vsFS library.** SMB delivered about 21% more throughput on first reads through vsFS at both file sizes and won 9 of 10 paired reads. NFS wrote files faster directly to the NAS and listed folders much faster. The choice also affects access to the files. **The current SMB account could not read any of the files that vsFS published through NFS.**

This comparison used vsFS 0.2.1 on the MacBook Neo and the same UniFi Drive folder for both protocols. The production profile stayed on SMB. Test data and temporary mounts were removed. No share, permission, Wi-Fi or sync settings were changed.

## What you would see in vsFS

Each cell is the median of six matched pairs for the first workload or four for the larger workload. In each workload, both protocols ran first equally often. Higher MiB/s means greater throughput. Lower elapsed times mean shorter waits.

| Operation | SMB 3.1.1 | NFS 4.1 | SMB finished first |
| --- | ---: | ---: | ---: |
| First read, 96 MiB | **100.9 MiB/s** | 83.3 MiB/s | 6/6 |
| First read, 256 MiB | **106.6 MiB/s** | 88.2 MiB/s | 3/4 |
| Twelve 4 KiB probes in a 96 MiB working range | **163 ms** | 181 ms | 4/6 |
| Twelve 4 KiB probes in a 256 MiB working range | **116 ms** | 179 ms | 3/4 |
| List and check the sizes of 24 files, all pairs | 160 ms | **11.4 ms** | 0/10 |
| Open and read those 24 files, all pairs | 255 ms | 255 ms | 5/10 |

NFS finished the directory check about 14 times as fast. Opening the files afterward was a tie overall. The first-read rates ranged from 97.8 to 114.8 MiB/s over SMB and 76.5 to 94.0 over NFS for 96 MiB. At 256 MiB the ranges were 87.9 to 115.6 and 85.8 to 89.1 MiB/s, respectively.

After ejecting and remounting the test volumes, all 20 repeat reads fetched **zero file bytes from COLD**. HOT and the macOS cache served them. Their median rates were 659 and 685 MiB/s for 96 MiB, and 677 and 720 MiB/s for 256 MiB, in SMB and NFS order.

## Saves and verified sync

A save first stages bytes in HOT. After the idle timer, vsFS publishes the file, checks its contents and seeds the cache. A replacement also saves and verifies the previous version. The tests triggered **Sync Now** to separate those costs. All times below exclude the normal 15-second idle interval.

| File and timed work | SMB 3.1.1 | NFS 4.1 | SMB finished first |
| --- | ---: | ---: | ---: |
| 32 MiB new file, sync only | **1.21 s** | 1.38 s | 4/6 |
| 32 MiB new file, staging + sync | **1.25 s** | 1.41 s | 4/6 |
| 16 MiB replacement, sync with backup | 1.36 s | 1.38 s | 2/6 |
| 16 MiB replacement, staging + sync | 1.39 s | 1.40 s | 2/6 |
| 128 MiB new file, sync only | **2.64 s** | 3.94 s | 4/4 |
| 128 MiB new file, staging + sync | 8.77 s | **4.14 s** | 1/4 |
| 64 MiB replacement, sync with backup | **3.47 s** | 3.83 s | 4/4 |
| 64 MiB replacement, staging + sync | **3.59 s** | 5.00 s | 4/4 |

**Why the large new-file result reverses.** Staging paused for about six seconds on three of four SMB trials and one of four NFS trials with 128 MiB new files. There was one similar pause on a 64 MiB NFS replacement. No upload occurred during these pauses. The combined rows use the median of each pair’s actual staging and sync time added together. The pauses are included. A [later investigation](HOT-Write-Results.md) reproduced the wait with local APFS alone, traced the pause to the local write path and retested a fix on SMB. These original timings are preserved here for comparison.

In a separate staging check, 24 more 128 MiB saves through vsFS took 94–166 ms with no six-second stalls. Eight used local APFS for both folders, eight also remounted and read a 256 MiB cached file, and eight did the same with SMB as COLD. The SMB control had a median of 119 ms. Those controls never published the staged files and did not recreate the full two-protocol workload. See [staging timings](Tests/results/staging.json) and [the control script](Tests/staging.py).

**Wi-Fi traffic during verification.** A 128 MiB new-file sync sent about 134 MiB over SMB and 136 MiB over NFS. During the same operation the Mac received about **1.8 MiB on SMB versus 269.5 MiB on NFS**. For a 32 MiB upload, those receive counts were 0.44 and 67.4 MiB. [vsFS checks the temporary and final file](Sources/Publish.cpp). The results are consistent with macOS reusing cached data for the SMB checks and transferring the payload twice for the NFS checks. The extra reads help explain why NFS’s faster direct writes did not produce faster verified transfers. Counters include other traffic and protocol overhead. These tests do not measure the NAS’s physical disk writes.

## Direct transfers without vsFS

| Native macOS operation | SMB 3.1.1 | NFS 4.1 | SMB finished first |
| --- | ---: | ---: | ---: |
| Read 96 MiB | 132.5 MiB/s | 130.2 MiB/s | 4/6 |
| Read 256 MiB | 140.5 MiB/s | 131.6 MiB/s | 3/4 |
| Write and flush 96 MiB | 52.9 MiB/s | **94.4 MiB/s** | 0/6 |
| Write and flush 256 MiB | 92.6 MiB/s | **115.1 MiB/s** | 0/4 |

Direct reads were close at 96 MiB. NFS won all ten direct writes. The native write test creates, writes, flushes and closes one file. It does not include vsFS staging, verified publication, version backup or cache seeding.

## Access across protocols

Each protocol could read back and verify its own new files, edits and backups. When the same test files were opened from the other mount, the result was asymmetric.

| How vsFS published the data | New files readable by the other mount | Replacements | Backups |
| --- | ---: | ---: | ---: |
| SMB to NFS reader | 10/10 | 10/10 | 10/10 |
| NFS to SMB reader | 0/10 | 0/10 | 0/10 |

The two connections created files with different owner IDs on this NAS. vsFS creates private files with mode `0600`. The SMB account received permission errors on all 30 attempts to read NFS-published files. An initial setup attempt also found that SMB could not create a file in an NFS-created directory. This is specific to the current access configuration. If both protocols need to share a writable library, align the effective NAS identities and access rules first, then repeat the read-back checks on disposable data. No permissions were relaxed for the benchmark.

## Test conditions and repeatability

- The Mac reported macOS 27.2.1, Apple A18 Pro, 8 GiB RAM, 802.11ax at 6 GHz, a 160 MHz channel and a 2,161 Mb/s transmit link rate. Six preliminary pings averaged 2.67 ms with no packet loss. The NAS has a 10 Gb/s uplink. Wi-Fi and NAS activity can vary.
- The existing SMB 3.1.1 session and a temporary native NFS 4.1 TCP mount both reached `192.168.1.102` over `en0`. NFS used a reserved port, AUTH_SYS and 256 KiB reads and writes. Both used a unique test directory under `/Volumes/vsEarth/projects/vsFS`. A shared random marker verified that the two paths reached the same folder.
- Each pair used identical random payloads and fresh files in SMB-created directories. To avoid reading back the writer’s Mac cache, the other protocol prepared each first-read file. All first reads received at least the payload size over Wi-Fi. The NAS could still serve data from memory. The timed reads include hashing. Results apply to this Mac and workload in one session.
- Operations ran serially in alternating protocol order. Each protocol used the installed signed vsFS executable, a separate local APFS HOT folder and a disposable hidden volume. SHA-256 checks covered the native and mounted streams, the new file, the replacement and the retained original. The temporary volume used a long idle timer so a background publish would not race the timed sync. External read-back checks were outside the sync timer.
- The [raw comparison](Tests/results/transports.json) includes times, Wi-Fi byte counts, SMB session byte counts, NFSv4 operation counts and vsFS byte counters. SMB and NFS counters cover different scopes. The `visibleToPeer` fields record cross-protocol access. Each rate is the median of individual run rates. No successful pair was dropped.

To repeat with [the benchmark script](Tests/transports.py), point `NFS_FOLDER` at a writable, already mounted **native NFS 4.1** view of the exact same test folder as `SMB_FOLDER`. The script needs a fresh report path, up to about 2 GiB of temporary NAS space and local working space. Run from the project root with the other large transfers paused.

```sh
exe="$HOME/Applications/vsFS.app/Contents/MacOS/vsFS"
SMB_FOLDER="/Volumes/vsEarth/projects/vsFS"
: "${NFS_FOLDER:?Set NFS_FOLDER to the matching native NFS 4.1 directory}"
python3 -B macos/Tests/transports.py "$exe" --smb "$SMB_FOLDER" --nfs "$NFS_FOLDER" \
  --server 192.168.1.102 --size-mib 96 --edit-mib 16 --pairs 6 --first SMB \
  --report "$HOME/vsfs-96.json"
python3 -B macos/Tests/transports.py "$exe" --smb "$SMB_FOLDER" --nfs "$NFS_FOLDER" \
  --server 192.168.1.102 --size-mib 256 --edit-mib 64 --pairs 4 --first NFS \
  --report "$HOME/vsfs-256.json"
```
