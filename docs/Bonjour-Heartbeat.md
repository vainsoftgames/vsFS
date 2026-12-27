# Mac and Windows heartbeat recovery

These 0.4.0 results are the baseline for the [0.4.1 Windows recovery tests](Bonjour-Recovery.md).

**27 December 2026 UTC · signed Mac 0.4.0 (7) · native Windows 11 x64 test processes**

The mounted Mac test volume discovered Windows over Wi-Fi using its pinned public ID. All four connections returned after each interruption, with no Mac remount, restart, change of pairing or manually supplied network endpoint. Each recovery was followed by a verified first read of a distinct file from Windows. [Recorded timeline and binary checksums](../macos/Tests/results/bonjour-heartbeat.json)

| Windows event | Confirmed outage | Time to zero Mac connections | Time to authenticated return | First 512 KiB from Windows |
| --- | ---: | ---: | ---: | ---: |
| Abrupt process exit | 65.0 s | 14.71 s | 19.37 s | 35.4 ms |
| Orderly shutdown | 36.1 s | 7.91 s | 17.11 s | 43.1 ms |
| Silent listener, same port | 42.1 s | 5.59 s | 3.63 s | 47.2 ms |

The test driver waited for the connection count to reach zero before opening files during these three outages. All six uncached reads went directly to UniFi SMB. None produced a failed file request to Windows. The Mac opened the first new file from Windows on the first try after each recovery. The first outage outlasted the 45-second Bonjour advertisement lifetime.

## Reads before the next heartbeat

In a [second independent run](../macos/Tests/results/bonjour-heartbeat-active.json), the Mac started a new read while it still showed four connections to a Windows worker that had already stopped or become unresponsive. The restart signals followed the two process exits by 0.36 and 0.63 seconds as observed on the Mac. New, previously untouched files were opened periodically throughout rediscovery. There was no pause for a manual reconnect.

| Event | First read during failure | Windows connection observed | First verified Windows file completed |
| --- | ---: | ---: | ---: |
| Abrupt exit | 29.74 ms via SMB | 16.97 s | 18.23 s |
| Orderly shutdown | 47.45 ms via SMB | 10.72 s | 14.29 s |
| Silent listener | 109.07 ms via SMB | 3.52 s | 4.80 s |

Two peer requests failed internally, one on abrupt exit and one on the silent connection. Both reads completed from SMB with the correct hash. The ordinary source selector had already chosen SMB for the orderly shutdown read. After a silent failure was detected, a fresh SMB read took 19.96 ms. The Mac recovered each time with its original mount, pairing, and four connections.

### What these times mean

- All durations use the Mac's monotonic clock. Disconnect timing starts at the control signal. Recovery timing starts at the restart or resume signal and includes the Windows launch when applicable, discovery, TLS and polling. The NAS continued serving reads during the 19.37 s it took to rediscover Windows.
- In the first run the client was idle until it filtered out every stale connection. In the rapid run the two sides had to show a live connection to the new worker. The new Windows process also had to record sending the file to the Mac. The time of the first completed Windows file includes sampling intervals and the normal adaptive choice between SMB and Windows. Actual times vary with heartbeat timing, discovery, network load and source selection.
- The first two processes ran the ordinary two-way Bonjour implementation. Each replacement had a new process ID and port, the same public key and a fresh TLS session. The third worker used a passive test listener with ordinary authentication and serving logic. It withheld 16 replies in the first run and seven in the second, including attempts to reconnect. It then resumed on the same port. No sleep, reboot or physical network interruption was performed.

## Evidence and limits

All **31 first reads** of distinct 512 KiB files on the Mac matched their SHA-256 digests. Windows reported sending exactly the 4 MiB the Mac attributed to peer reads. SMB supplied the other 11.5 MiB. The median across these reads was 42.33 ms. The slowest read took 109.07 ms. Each run also verified one 512 KiB transfer from Mac HOT to the restarted Windows worker. The Mac had learned that file over SMB during the outage. No SMB file data was read during the reverse transfer.

The Mac used its installed, signed app with the normal source selector, a private test home, fresh HOT directory and a hidden volume backed by a new folder on the actual UniFi SMB share. Windows used 64-bit test binaries built from the shared Go transport. The Windows test runner could not use CurrentUser DPAPI. Both isolated calls to `VsPeerID` returned zero. A temporary Windows identity stayed in memory for each test. The Windows provider checked controlled copies of the same source metadata and populated independent clean objects on local storage. Production DPAPI persistence, a live WinFsp user profile and automatic Windows service startup after a reboot remain outside this test.

The native Windows suite passed 13 tests in each run. Its optional loopback multicast test was deliberately disabled. The signed Mac library was exercised over the real LAN. The separate Mac Go suite passed 16 tests with the race detector, including loopback Bonjour. Both hosts passed the simulated one-hour stale-connection check. Both Windows supervisors exited successfully. The production desktop profiles, services, firewall and login settings were unchanged.

## Repeat the test

Use two authorized development machines on the same private LAN. Use an already mounted SMB test library, a separate Windows project share with an existing `.tools` directory, and a trusted checkout. The normal desktop profile, network configuration and startup settings are outside the test. Only disposable files should go in the new directories. The Windows helper serves one Mac public ID and accepts no arbitrary filenames. Never package the test binaries with the app.

1. From the project root on macOS, create an empty, private local test profile and new synthetic files on both shares. Set `EXE` to the absolute path of the signed Mac executable. This run used Python 3.15.2. The Windows and Mac addresses check that the expected interface and subnet are in use. They are never passed to the Mac client as discovery results.

```sh
python3 -B macos/Tests/heartbeat_lan.py prepare "$EXE" "$SMB_TEST_LIBRARY" "$MOUNTED_WINDOWS_PROJECT/.tools" "$WINDOWS_IPV4" "$MAC_IPV4"
```

2. Save the printed `LOCAL`, `STAGE` and `MANIFEST` values in shell variables. The first two are directories. The last is the input SHA-256. From a trusted local checkout with Go 1.26 or newer, build both tests. Keep the binaries in the new, marker-owned directory only.

```sh
(
  set -e
  cd peer
  export CGO_ENABLED=0 GOOS=windows GOARCH=amd64
  go test -c -mod=readonly -trimpath -buildvcs=false -o "$STAGE/peer-verify.exe" .
  go test -c -mod=readonly -trimpath -buildvcs=false -tags vsfs_lanbench \
    -ldflags "-X vsfs.local/peer.pulseDigest=$MANIFEST" -o "$STAGE/pulse.exe" .
)
shasum -a 256 "$STAGE/peer-verify.exe" "$STAGE/pulse.exe" "$STAGE/input/fixture.json"
```

3. Verify the three digests separately on Windows before executing. Run from the matching **local** Windows directory. Leave `VSFS_TEST_MDNS` unset in the test shell. The integrated test uses real LAN discovery. The separate loopback multicast test is optional.

```powershell
Get-FileHash -Algorithm SHA256 -Path .\peer-verify.exe, .\pulse.exe, .\input\fixture.json
.\peer-verify.exe -test.v -test.timeout=2m
if ($LASTEXITCODE -ne 0) { throw "Native checks failed" }
.\pulse.exe '-test.run=^TestWindowsHeartbeatLab$' -test.v -test.timeout=22m -pulse-lab
```

4. Compare the temporary Windows public ID printed on Windows with `ready.json`. Pass the independently verified ID to the Mac command below. The Windows supervisor retains a randomly generated test key in memory and supplies it to its children through a local pipe. No private key is published or copied to the Mac.

```sh
python3 -B macos/Tests/heartbeat_lan.py run "$LOCAL" "$WINDOWS_PUBLIC_ID"
```

For the second mode, repeat preparation and build with a fresh manifest, then append `--active` to the Mac `run` command. The two modes use the same Windows helper. Every run needs its own staging directory.

5. Wait for the Mac to unmount the disposable drive and for the Windows parent to finish. The first worker deliberately exits with code 23. The supervisor must exit with code zero and record three completions in `finished.json`. Check the Mac `timeline.jsonl` and the three Windows worker reports. To end a test early, create an empty `STOP` file only in the new staging directory and wait for shutdown. Keep the evidence needed for review. Confirm matching ownership markers and inspect for unexpected files before clearing the isolated folders. A new run needs fresh directories and a fresh identity.

[Mac driver](../macos/Tests/heartbeat_lan.py) · [Windows helper](../peer/heartbeat_lab_windows_test.go) · [Protocol](bonjour-handoff.md) · [Earlier throughput comparison](../macos/Bonjour-vs-SMB.md)
