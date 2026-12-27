# Faster Mac and Windows peer recovery

For the subsequent signed-in WinFsp tests on builds 10 and 11, see [desktop recovery](Bonjour-Desktop.md). The results below use separate providers.

**27 December 2026 UTC · vsFS 0.4.1 (10) · MacBook Neo on Wi-Fi · Windows 11 on Ethernet · UniFi Drive over SMB**

**All 12 recoveries took less than five seconds** across four live runs of build 10. Median reconnection was **1.7045 s**. The slowest reconnection took **2.542 s**, the slowest verified Windows file **4.320 s**, and the slowest confirmation of all four connections **4.777 s**. Each run kept its original Mac mount and pairing. The Mac recovered automatically without a manual address or reconnect.

## Results in seconds

Each recovery timer starts when the Mac requests that Windows restart or resume. **Online** means an authenticated connection. **File** is the first verified 512 KiB Windows read, including any earlier attempts that went to SMB. **All four** is confirmation of the complete connection pool. Active tests also wait for Windows to report its counters. A file can arrive before Windows confirms that a connection is online.

### Regular recovery

The [0.4.0 baseline](Bonjour-Heartbeat.md) used two-way Bonjour. In the new runs Windows initiated connections to the Mac. The normal idle test kept Windows offline for 130 seconds after abrupt exit, twice as long as the baseline. Orderly shutdown and silence lasted 36 and 42 seconds in both idle tests.

| Windows event | 0.4.0 online | 0.4.1 online | File | All four |
| --- | ---: | ---: | ---: | ---: |
| Abrupt exit, idle | 19.372 | 2.327 | 2.686 | 2.346 |
| Orderly shutdown, idle | 17.106 | 1.670 | 1.783 | 1.687 |
| Peer stops replying, idle | 3.626 | 2.349 | 2.646 | 2.368 |
| Abrupt exit during reads | 16.971 | 1.647 | 1.214 | 1.647 |
| Orderly shutdown during reads | 10.723 | 2.035 | 2.253 | 2.691 |
| Peer stops replying during reads | 3.519 | 1.947 | 2.018 | 3.052 |

The two longest idle waits fell by **88%** for abrupt exit and **90.2%** for orderly shutdown in the regular run. Measured from the request to take Windows offline, the Mac excluded it in 0.592 / 2.848 / 1.613 seconds for abrupt exit, orderly shutdown and silence, respectively. These times include worker shutdown and observation delays.

### Interrupted transfers

We repeated both runs with a 65-second abrupt outage in the idle test. When replies resumed after silence, Windows deliberately cut two consecutive file transfers short. The last column includes the time needed to replace both interrupted connections.

| Windows event | Online | File | All four |
| --- | ---: | ---: | ---: |
| Abrupt exit, idle | 1.739 | 1.913 | 1.754 |
| Orderly shutdown, idle | 1.667 | 1.785 | 1.683 |
| Peer stops replying, idle | 0.786 | 2.258 | 2.469 |
| Abrupt exit during reads | 1.597 | 1.162 | 1.597 |
| Orderly shutdown during reads | 1.418 | 1.507 | 1.937 |
| Peer stops replying during reads | 2.542 | 4.320 | 4.777 |

SMB completed both interrupted reads in each trial. The last column times the next verified Windows file from the second SMB fallback.

| After silence | First fallback | Second fallback | Next Windows file |
| --- | ---: | ---: | ---: |
| Idle | 16.65 ms | 17.59 ms | 0.910 s |
| Active | 18.01 ms | 17.37 ms | 1.131 s |

### Content and fallback

The Mac verified 56 distinct 512 KiB first reads against their SHA-256 digests. It accepted 8 MiB from Windows and 20 MiB from SMB. Windows also verified 2 MiB from Mac HOT, one 512 KiB transfer in each run. All 20 reads explicitly scheduled during outages completed via SMB. Their median was 13.665 ms and the longest took 111.21 ms. The Mac recorded 10 failed peer requests, including the four deliberate payload interruptions. Five occurred during outages and one occurred on the initial connection of the long-outage run. Each failed request fell back to SMB. Every test read returned the expected bytes.

## What changed

When the last authenticated connection disappears, vsFS immediately schedules discovery of the paired Bonjour service. The previous retry delay could reach 18 seconds plus the time spent listening for an answer. Now a disconnected client starts a targeted question at most once per second for the first two minutes and once every two seconds thereafter. The extra queries stop while connected. An advertisement can suggest a new address or port, but it cannot start serving files until a pinned TLS handshake and heartbeat succeed.

On a healthy peer, one idle stream gets a heartbeat 450 ms after the previous check. A round of four takes about 1.8 seconds plus network time. Each check has a 650 ms deadline. If one fails, the other idle streams are checked concurrently. A stream in use belongs to its reader. Heartbeats carry no file contents or paths. The 30-second maximum age for a confirmed reply still protects reads after a long sleep or a clock change.

A new authenticated session clears the old connection's timing penalty while retaining SMB measurements, cache misses and the quarantine for an integrity failure. If the peer is slower, the adaptive selector can still use SMB. The Windows initiator offers reverse streams on its next maintenance tick because it has no inbound listener. Peers that can initiate in both directions still wait 650 ms before offering reverse streams. A reverse handshake that times out retries after one second. A peer that rejects the reverse protocol gets a longer pause.

A single failed read still falls back to SMB immediately. If a different stream answers a heartbeat **started after the failure**, the next ordinary read becomes eligible 300 ms after the failure. A second interrupted read can use the same rule after 600 ms. The third failure keeps the full three-second pause on that session. For an unmeasured link, the first eligible retry after each of those two fresh checks can use up to 125 ms for a 512 KiB transfer. Other small reads retain their normal deadlines. An older in-flight read or ping cannot rearm the early retry. The one-minute integrity quarantine still takes precedence.

The Mac now advertises on the selected private interface with the same DNS-SD responder used on Windows. Native macOS resolution continues to run, and native registration remains available for loopback and when the shared responder cannot start. Normal opt-in pairing, digest verification, SMB as the authority for writes, and the separate Linux HA heartbeat are unchanged.


## What the timings include

The clock starts on the Mac **before** it writes the Windows start or resume request. Windows scheduling, startup, discovery, authentication and observation intervals all count. Both machines retain the same logical pairing within each run. No discovery address, port or endpoint is supplied to the app. Each Windows replacement has a new process ID and a fresh client port. A muted worker remains alive and withholds responses until told to resume. A whole-PC boot or a router reconnect would add its own delay.

In idle runs, the Mac waits for the last live connection to disappear and reads two new files during each outage. In active runs, the first read races the failed connection. More previously unread files are opened during discovery. The Mac uses its normal source selection policy in both cases. During idle tests it waits for all four connections before requesting a file. Active tests continue opening files without waiting for the connection count to recover.

Both connection modes support transfers in either direction. The comparison covers the complete configurations. It cannot isolate the contribution of a particular timer or predict a worst case on a different LAN. SMB remained online during these tests.

## Earlier attempts and limits

Before build 10, builds 8 and 9 completed eight runs. All 24 reconnections took less than five seconds. Two first-file checks ran over five seconds, which led to the changes in how vsFS handles interrupted transfers. Those runs and the incomplete attempts below are separate from the build 10 results.

- Two [preliminary listener attempts](../macos/Tests/results/bonjour-recovery-setup.json) did not establish a paired session. Windows reported that incoming connections to the temporary executables were blocked. The second test also detected a change in backing state and unmounted. The successful tests used Windows-initiated connections. We added no firewall exception.
- The first build 8 pair passed [idle](../macos/Tests/results/bonjour-recovery-0.4.1.json) and [active](../macos/Tests/results/bonjour-recovery-0.4.1-active.json) runs. The next build 8 pair passed every connection check, but one [idle](../macos/Tests/results/bonjour-recovery-0.4.1-b8.json) file missed the budget. All four streams were available at 2.391 seconds, SMB completed the failed peer read in 100.83 ms, and the next verified Windows file arrived at **6.038 seconds**. The app had a three-second pause after any socket failure. The test also waited 3.25 seconds before trying another file. Build 9 added a conditional 300 ms retry and let the test sample new opens 350 ms apart after a failure. The [build 8 active run](../macos/Tests/results/bonjour-recovery-0.4.1-b8-active.json) is preserved too.
- One [interrupted build 9 run](../macos/Tests/results/bonjour-recovery-interrupted.json) recovered from both process exits, then Windows denied a rename of the temporary worker status file. The lab stopped before testing the silent peer. Its parent logged a pass after receiving the stop signal, but the third worker had failed. The collector rejects stopped labs, errors in child logs and missing completions. We repeated the case with a fresh fixture and identity. The revised Windows supervisor now treats a stop signal as a failed run. The comparison uses complete pairs only.
- The build 9 [regular idle](../macos/Tests/results/bonjour-recovery-0.4.1-b9-final.json), [regular active](../macos/Tests/results/bonjour-recovery-0.4.1-b9-final-active.json) and [single-interruption idle](../macos/Tests/results/bonjour-recovery-0.4.1-b9-fault.json) runs passed the budget. All three reconnections in the [single-interruption active run](../macos/Tests/results/bonjour-recovery-0.4.1-b9-fault-active.json) also passed. During abrupt restart the Mac reconnected in 1.801 seconds, then two consecutive file requests fell back to SMB. The next verified Windows file took **8.428 seconds** from restart, including the three-second pause and sampling intervals. The final build adds one more bounded opportunity after a fresh heartbeat. The new stress tests deliberately interrupt two transfers on each return from silence.
- The signed app ran from a fresh extraction. Each test used a temporary private home, clean HOT and hidden Mac volume backed by new synthetic data on UniFi SMB. Native Windows test processes used local cache objects with matching SMB reference metadata and one temporary in-memory key per run. They used the production Go transport with a test-only response gate. Windows independently checked both development DLL hashes, loaded them separately and resolved all six exports. The tests did not cover the installed WinFsp desktop client, persistent DPAPI credentials, a physical reboot or a NAS outage.

## Verify the results

From the project root, the [checker](../macos/Tests/check_heartbeat.py) replays all four build 10 reports offline. It requires each recovery, verified Windows file and four-connection pool to take **less than** five seconds. It also checks the interrupted transfers, SMB fallback, unique file digests, source counters, process identities and exit sequence. The [offline regression tests](../macos/Tests/test_check_heartbeat.py) check 15 invalid variations, including two that take exactly five seconds.

```sh
python3 -B macos/Tests/check_heartbeat.py
python3 -B macos/Tests/test_check_heartbeat.py -v
```

| Build 10 reports | Idle | Active |
| --- | --- | --- |
| Regular | [130-second outage](../macos/Tests/results/bonjour-recovery-0.4.1-final.json) | [Reads during restarts](../macos/Tests/results/bonjour-recovery-0.4.1-final-active.json) |
| Two Windows payloads interrupted after a silent period | [65-second outage](../macos/Tests/results/bonjour-recovery-0.4.1-fault.json) | [Reads during restarts](../macos/Tests/results/bonjour-recovery-0.4.1-fault-active.json) |

## Repeat the live test

Use the [two-machine setup and shutdown steps](Bonjour-Heartbeat.md#repeat-the-test) with fresh test directories, a separate manifest per run and the [signed development build](../macos/VERIFICATION.md). Keep the peer test log from the same checkout, with `MAC_LOG` set to a new local path. Use this command from the project root.

```sh
(cd peer && VSFS_TEST_MDNS=1 go test -mod=readonly -race -count=1 -v .) > "$MAC_LOG"
```

For Windows-initiated connections, replace the helper build in step 2 with this command inside the same subshell in `peer`.

```sh
go test -c -mod=readonly -trimpath -buildvcs=false -tags vsfs_initiator,vsfs_lanbench \
  -ldflags "-X vsfs.local/peer.pulseDigest=$MANIFEST" -o "$STAGE/pulse.exe" .
cp heartbeat_lab_windows_test.go "$STAGE/"
```

Keep the independent hash checks and Windows native tests. Capture the verbose Windows suite output in `native.log` and the following supervisor output in `pulse.log`, both UTF-8, in the temporary staging folder. Use this supervisor command in step 3.

```powershell
.\pulse.exe '-test.run=^TestWindowsHeartbeatLab$' -test.v -test.timeout=22m -pulse-lab -pulse-client
```

Confirm the Windows public ID independently and verify `clientOnly` in `ready.json`. Append `--long-outage` to the Mac `run` command for the regular idle trial. Use `--active` for the regular active trial. Use `--drop-first-two` for the interrupted idle trial and `--active --drop-first-two` for the interrupted active trial. Let the Mac driver read the status files while each worker is running. Wait for the parent to finish and the Mac drive to unmount before collecting results.

Use the [collector](../macos/Tests/collect_heartbeat.py) once per run while both temporary folders still exist. Set `REPORT` to a new path, with a common stem for each pair such as `trial.json` and `trial-active.json`. Use a different stem for the pair with the interruption. The collector validates the ownership markers, manifest, test logs, child exits and worker counters. It saves the report before checking the time limit, preserving slow measurements. To replay a pair, specify its idle path.

```sh
python3 -B macos/Tests/collect_heartbeat.py "$LOCAL" "$MAC_LOG" "$REPORT"
python3 -B macos/Tests/check_heartbeat.py trial.json
```

[Windows integration](bonjour-handoff.md) · [Mac driver](../macos/Tests/heartbeat_lan.py) · [Windows helper](../peer/heartbeat_lab_windows_test.go) · [Build and test record](../macos/VERIFICATION.md)
