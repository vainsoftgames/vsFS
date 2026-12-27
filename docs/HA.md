# vsFS high availability

**Development build · Opt-in per SMB volume.** The default remains SMB with local HOT storage. No server is provisioned by selecting this option. The [Linux handoff](vsFS-Linux-Handoff.md) records the owner’s local-only test scope.

| Condition | Read path | Save path |
| --- | --- | --- |
| Normal service | Local pending edits, verified HOT ranges, SMB and optionally the paired Bonjour cache | Local HOT, then the verified SMB library after the per-file quiet interval |
| NAS unavailable | Local pending edits and verified HOT ranges, then a previously approved replica version | Durable local pending files. Sync waits for the original SMB source. |
| Just one replica survives | Approved bytes from that server can still be read. New versions wait. | Same local queue |
| No network | Existing local data and remembered directory entries. Missing bytes return an error. | New local files and supported edits remain private and queued. |
| SMB returns | vsFS rechecks the root and uses fresh online metadata | Automatic sync resumes. The newer version wins and a displaced version is preserved. |

**Data limits.** A replica contains selected published files only. It cannot provide an unreplicated range, a newly changed offline version, a lost HOT edit from another device or a guarantee that an approved version is the newest during a partition. Directory metadata can be visible without file contents. Only locally observed contents or versions approved before the outage are eligible. Empty directories are not replicated. Protect the local disk if queued work matters. There is no distributed write leader or cross-machine offline write coordination.

## Mac

1. Save a volume using a dedicated APFS HOT folder and the existing mounted SMB COLD directory. Mount while online once to record the source and capacity. Automatic recovery and HA apply to SMB volumes. A direct NFS 4.1 volume uses its existing mount procedure.
2. With the volume ejected, use **Volume Settings → Add Replicas** to copy the per-library public ID. A server operator must authorize it for the whole selected set on each provider. Only share IDs with trusted machines. No credentials go into a Mac volume profile.
3. Enter two to four server lines in the form `192.168.1.20:9481@PUBLIC_ID`. Use a distinct private IPv4 address and a 64-character lowercase hexadecimal public ID per server. The displayed address is an example. Click **Use Replicas**, then **Save & Mount**. HA uses outbound connections. It does not enable two-way Bonjour sharing.
4. Keep the original SMB share reachable during enrollment. Check the server count and the number of approved files before planning for an outage. `haOnline` measures providers responding to authenticated catalog requests. `haAgreed` counts matching entries. `haApproved` counts persisted approvals for this group, which may exceed the number currently available. A file may have been removed or replaced since approval. `haRead` counts verified payload bytes. `haFailovers` and `haErrors` count alternate chunk successes and failed attempts.
5. To turn off HA, eject and select **Manage Replicas → Remove Replicas**, then save. Also remove the client ID on each server to revoke access. Changing COLD or HOT resets pairing in the editor.

Equivalent commands for an existing ejected profile follow. Replace the example hosts and public IDs. The public-ID command needs the selected folder connected.

```sh
app="$HOME/Applications/vsFS.app/Contents/MacOS/vsFS"
"$app" --volume vsFS peer-id
"$app" --volume vsFS ha-pair "192.168.1.20:9481@$ID_A" "192.168.1.21:9481@$ID_B"
"$app" --volume vsFS status
# After ejecting, use this to disable HA.
"$app" --volume vsFS ha-off
```

## Checking server health

Open **Heartbeat** next to the HA server count on the mounted Mac drive. Each row shows one configured address, state, last authenticated contact, missed attempts and time to the next check. The local `status` command exposes the same values as `haNodes` with `address`, `state`, `lastSeenSeconds`, `retrySeconds` and `failures`. A value of −1 means no usable contact time in this session. An online node can have an older catalog if the NAS is down. Check approved versions separately.

| State | Effect on reads |
| --- | --- |
| Checking | A new session must verify that server before use. |
| Online | Eligible to supply approved chunks matching its catalog. |
| Offline | A failed check or failed transport removes that server. Other authenticated sources can still answer. |
| Stale | At 30 seconds without a fresh check, including time asleep, the read path skips the server until revalidated. |
| Unavailable | No running HA client for this profile. Check configuration and the bundled library. |

The mounted client checks each healthy server in the background about every 15 seconds. The pinned TLS catalog request carries `If-None-Match`. An unchanged catalog returns HTTP 304 without file data. With unchanged membership and digests the client also reuses its in-memory lookup tables. Checks run concurrently. After failure, active clients schedule per-server retries after 5, 10, 20, 40 and then 60 seconds. These intervals are measured from completion. A successful check resets the count. No read waits for a stale node's heartbeat. An outage just after a successful response can still affect the first read. Other eligible providers get a chance after a short delay, sooner on a hard error.

Each portable CLI invocation starts a new session. `status`, `enroll` and `get` request current information. `watch` performs enrollment once per minute. The mounted Mac client and long-running portable exports use the 15-second heartbeat. The optional Bonjour cache has separate socket checks and discovery. It cannot replace a saved HA replica during NAS downtime.

## Ubuntu replica design

These are configuration examples for a future authorized environment. No unit is installed by the build. The supplied `examples/server.example.json` intentionally contains placeholders. Replace each one, remove unused clients and keep the fixture flag absent. Configure hosts independently.

- `cold` is the exact **already mounted**, read-only CIFS directory for the same library. Do not use the development checkout or a plain local mountpoint. Keep a stable share name, server inode numbers, mount path and folder identity. The service never mounts SMB or handles SMB passwords. A missing or changed origin leaves the last committed snapshot available.
- `include` lists one to 1,024 non-overlapping relative files or folders, with forward slashes and NFC names. Use matching selections on at least two hosts. The provider and the portable client resolve Unicode components to a unique native spelling. Ambiguous normalized names block the operation. Select ordinary content. Hidden files, links, private version histories, staging paths and unsupported names are ineligible. A missing explicit selector, unreadable file or invalid directory can block a full refresh. Remove an obsolete selector intentionally before refreshing. Removing a selector and restarting the service hides the old scope immediately.
- `store` is a dedicated, initially empty private directory on a separate local disk. Supported Linux formats include ext4, XFS and btrfs. Use persistent local volumes for replica data, keys and saved client approvals. Linux rejects a container overlay outside fixture mode. For containers, mount a supported local volume into the service. A second process cannot open the same store. Never use HOT, the checkout, the share or another server's store. The private key belongs in a different directory or alongside the store, outside it. Use absolute paths without links. On Unix both parent directories for keys and the store itself must be owned by the service account with mode 0700. Key files must be private.
- `limitMiB` caps local chunk bytes. `reserveMiB` leaves disk headroom. Budget enough for the committed and incoming changed chunks simultaneously. Extra space is needed for metadata. `pollSeconds` (5–86,400) is the interval after each refresh. It is independent of the desktop's default 15-second quiet period. Start with a small selection and stagger the two hosts' first copies.
- `listen` must specify one private LAN IPv4 address and port 1024–65535. Each host needs a unique key. Only explicitly allowed client IDs can retrieve its manifest or any of its permitted chunks. A server cannot distinguish different SMB ACLs within the selection. Treat all clients on that allowlist as authorized for the full set. Use separate provider instances and identities for different groups.
- The service keeps its last complete catalog while SMB reads stall or the NAS is down. Sync checks the source and file revisions before commit. Every served chunk is verified locally and again by the client. If a chunk fails verification, use another valid copy and request repair on the next healthy refresh. Do not use a damaged or outdated replica as a writable master.

### Service lifecycle

Use `vsfs-ha keygen /absolute/private/identity.key` once per new service account in its private directory. The output is the public ID. `id` prints the existing public ID. Exchange only those public values. Keep the machine key and local manifest out of shared storage. Verify keys through a trusted channel.

Use `vsfs-ha sync /absolute/server.json` for a one-time refresh with the service stopped. `vsfs-ha serve /absolute/server.json` runs the read-only listener and periodic refresh. If the first refresh cannot complete, there is no usable generation yet. Once the first commit succeeds, the service can restart during an outage. The sample `examples/vsfs-ha.service` assumes a dedicated unprivileged user, a read-only CIFS mount, an existing private key and a prepared local store. It intentionally has no startup dependency on availability of the remote mount.

**Rollback.** First disable HA on the clients. Stop the applicable service and restrict access to its local data and key. Keep the existing desktop profiles and queued HOT files. A server should retain its private data until the owner decides whether to retire it. Replacing a server key requires an independent store and fresh client approval. Restore service only after verifying the correct source.

## Portable recovery client

The static Windows x64 helper and the Linux and Mac CLIs use the same protocol. Each CLI uses a separate private key and private index. On Windows use a fixed local disk within the current user profile, a regular logged-in account with CurrentUser DPAPI, and a full UNC directory for COLD. Use `examples/client.windows.example.json` or `examples/client.example.json`. Do not use a mapped drive letter or a directory junction. JSON paths are literal.

| Command | Behavior |
| --- | --- |
| `vsfs-ha keygen KEY` / `vsfs-ha id KEY` | Create once or show the public client ID for provider allowlists. |
| `vsfs-ha status CLIENT.json` | Refresh provider counts and per-server health under `Nodes`. Each invocation has fresh transfer counters. |
| `vsfs-ha enroll CLIENT.json` | While online, verify readable SMB files against matching provider manifests and persist approvals. |
| `vsfs-ha watch CLIENT.json` | Repeat enrollment every 60 seconds in the foreground. Stop with Ctrl-C. |
| `vsfs-ha list CLIENT.json` | Read the local authorization index without contacting the NAS. |
| `vsfs-ha get CLIENT.json 'Folder/file.ext' NEW_ABSOLUTE_LOCAL_PATH` | Recover an approved version while SMB is down. Use an existing private output directory and a new file on a filesystem supporting hard links. Existing files are never overwritten. |

Before creating an output, the helper compares the exact saved token, path, size and modification time with the current authenticated manifest. An older majority cannot displace a previously approved survivor that still matches the original file. If provider membership or the catalog changes during enrollment, the prior index is retained for the next attempt.

The helper provides file recovery. Windows WinFsp mount integration, Linux desktop mounting and unattended installation require separate platform work. The Mac mount implements the durable offline write queue. Providers accept reads only. The helpers never write recovery data back to SMB.

## Build and test

Run from a disposable local copy of the repository. Use Go 1.26 or later with the locked module dependencies. Pick a new output path. No package, service or customer data is installed by the build.

```sh
/bin/bash peer/build-ha.sh /absolute/new-output
(cd peer && go test -count=1 -race -mod=readonly ./replica ./cmd/vsfs-ha)
```

On an ARM Mac, test a local app that includes the Go library with the following command.

```sh
python3 -B macos/Tests/ha.py /absolute/vsFS.app/Contents/MacOS/vsFS \
  --helper /absolute/new-output/vsfs-ha-darwin-arm64
```

The fixture uses temporary identities, loopback connections, synthetic files and isolated folders. It purposely damages one test object and temporarily moves its disposable COLD folder. The tests require no production address or credential. Development package checksums verify byte integrity. Confirm provenance independently before running any prebuilt binary.

