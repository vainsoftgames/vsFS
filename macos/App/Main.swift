import Foundation

@main
struct Entry {
    static let usage = """
        vsFS for macOS  •  HOT on local APFS, COLD on SMB or NFS 4.1

        vsfs [--config FILE | --volume NAME] COMMAND

          discover IP [--reserved-port]
                               List NFS 4.1 root folders and advertised exports
          volumes              List saved volume names and their configuration paths
          link [RELATIVE-PATH] Print a portable vsfs:// link for a saved drive or item
          resolve URL          Resolve an existing item on a mounted vsFS drive
          check-updates        Query VainSoft for Mac updates without downloading
          mount-on-startup on|off
                               Mount the saved volume at app launch or leave it ejected
          create NAME --hot FOLDER --cold FOLDER_OR_NFS_URL [--expire 30d] [--sync-delay 15] [--reserved-port]
                               Save a named volume mounted at ~/NAME
                               Expiry accepts s/m/h/d, never, or unmount
                               A reserved NFS client port requires macOS authorization

          init                 Write a new JSON configuration without replacing one
          peer-id              Print this volume's public pairing ID without sharing files
          peer-pair ID         Trust one device on the next mount of an ejected SMB volume
          peer-off             Remove the saved pairing from an ejected volume
          ha-pair IP:PORT@ID … Set 2 to 4 trusted replicas on an ejected SMB volume
          ha-off               Disable HA replicas on an ejected volume
          doctor               Check the NAS, local storage and mount folder
          serve                Mount in the foreground until unmounted or interrupted
          status               Report usage, cache activity and pending files as JSON
          pending              Show unsynced items, even after an unmount
          sync                 Sync current saves now (normally automatic after 15 idle seconds)
          apply                Apply saved HOT, expiration and sync settings while mounted
          evict                Clear unused clean blocks only
          unmount              Request a normal unmount, refusing a busy drive

        Default settings: \(Settings.defaultURL.path)
        """

    static func main() {
        var args = Array(CommandLine.arguments.dropFirst())
        #if !CLI_ONLY
            if args.first == StoreInstaller.argument {
                Task { @MainActor in
                    await StoreInstaller.worker()
                    exit(0)
                }
                RunLoop.main.run()
                return
            }
            if args == ["check-updates"] {
                Task {
                    do {
                        var result: [String: Any] = [
                            "installed": StoreUpdate.installed, "target": "mac-arm64",
                        ]
                        do {
                            if let next = try await StoreUpdate.check() {
                                result["status"] = "available"
                                result["version"] = next.version
                                result["release_notes"] = next.release_notes
                                result["size"] = next.size
                                result["patchSize"] = next.patch?.size
                            } else {
                                result["status"] = "current"
                            }
                        } catch StoreUpdate.Failure.unpublished { result["status"] = "unpublished" }
                        let bytes = try JSONSerialization.data(withJSONObject: result, options: [.sortedKeys])
                        print(String(decoding: bytes, as: UTF8.self))
                        exit(0)
                    } catch {
                        FileHandle.standardError.write(
                            Data(("vsfs: " + error.localizedDescription + "\n").utf8))
                        exit(1)
                    }
                }
                dispatchMain()
            }
            if args.isEmpty || args.first?.hasPrefix("-psn") == true || args.first?.hasPrefix("-NS") == true
                || args.first == StoreInstaller.completed || args.first == StoreInstaller.failed
            {
                do {
                    let restoring = args.first == StoreInstaller.completed || args.first == StoreInstaller.failed
                    guard try DesktopSession.enter(restoring: restoring) else { return }
                } catch {
                    FileHandle.standardError.write(Data("vsFS could not start or reach its desktop session. \(error.localizedDescription)\n".utf8))
                    exit(1)
                }
                VSFSApp.main()
                return
            }
        #endif
        do {
            var url = Settings.defaultURL
            var custom = false
            if args.first == "--volume" {
                guard args.count >= 3 else { throw SettingsError(usage) }
                url = try Profiles.address(named: args[1])
                args.removeFirst(2)
                custom = url != Settings.defaultURL
            } else if args.first == "--config" {
                guard args.count >= 3 else { throw SettingsError(usage) }
                url = URL(fileURLWithPath: Settings.expand(args[1]))
                args.removeFirst(2)
                custom = true
            }
            guard var command = args.first else {
                print(usage)
                return
            }
            if ["-h", "--help", "help"].contains(command) {
                print(usage)
                return
            }
            let reserved =
                ["create", "discover"].contains(command) && args.last == "--reserved-port"
                && !args.count.isMultiple(of: 2)
            if reserved { args.removeLast() }
            if command == "discover", args.count == 2 {
                let reply = try Discovery.data(args[1], reserved: reserved)
                print(String(decoding: reply, as: UTF8.self))
                if try !JSONDecoder().decode(Discovery.self, from: reply).ok { exit(1) }
                return
            }
            if command == "link", args.count <= 2 {
                let saved = try Settings.load(url, defaults: false)
                let items =
                    args.count == 2
                    ? args[1].split(separator: "/", omittingEmptySubsequences: false).map(String.init) : []
                print(try DriveLink(name: saved.name, items: items).string)
                return
            }
            if command == "resolve", args.count == 2 {
                let link = try DriveLink(parsing: args[1])
                let target = custom ? url : try Profiles.address(named: link.name)
                let saved = try Settings.load(target, defaults: false)
                print(try link.resolve(saved).url.path)
                return
            }
            if command == "volumes", args.count == 1 {
                let list = try Profiles.all().map { (file, c) in
                    [
                        "name": c.name, "config": file.path, "hotPath": c.hotPath,
                        "coldPath": c.coldPath, "mountPath": c.mountPath, "expiry": c.expirationDescription,
                        "syncDelaySeconds": String(c.delay), "mountOnStartup": String(c.startsAutomatically),
                    ]
                }
                let data = try JSONSerialization.data(
                    withJSONObject: list, options: [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes])
                print(String(decoding: data, as: UTF8.self))
                return
            }
            if command == "create", args.count >= 6, args.count.isMultiple(of: 2) {
                var new = Settings()
                try Settings.validateName(args[1])
                new.mountPath = "~/" + args[1]
                var seen = Set<String>()
                for i in stride(from: 2, to: args.count, by: 2) {
                    guard seen.insert(args[i]).inserted else { throw SettingsError(usage) }
                    let value = args[i + 1]
                    switch args[i] {
                    case "--hot": new.hotPath = value
                    case "--cold": new.coldPath = value
                    case "--sync-delay":
                        guard let wait = Int64(value), (1...3600).contains(wait) else {
                            throw SettingsError("Enter 1 to 3,600 idle seconds before sync.")
                        }
                        new.syncDelaySeconds = wait
                    case "--expire":
                        if value == "never" {
                            new.expirationSeconds = 0
                        } else if value == "unmount" {
                            new.expirationSeconds = -1
                        } else {
                            let units: [Character: Int64] = ["s": 1, "m": 60, "h": 3600, "d": 86400]
                            guard let amount = Int64(value.dropLast()), let unit = value.last,
                                let mult = units[unit], amount > 0, amount <= 315_360_000 / mult
                            else { throw SettingsError("Use 10m, 1h, 30d, never or unmount for expiration.") }
                            new.expirationSeconds = amount * mult
                        }
                    default: throw SettingsError(usage)
                    }
                }
                guard seen.contains("--hot") && seen.contains("--cold") else { throw SettingsError(usage) }
                if reserved {
                    guard new.isNFS else { throw SettingsError("A reserved port applies to NFS URLs only.") }
                    new.nfsReservedPort = true
                }
                let target = custom ? url : Profiles.newURL()
                if !custom { try Profiles.check(new, excluding: nil) }
                try new.save(to: target, replace: false)
                print(target.path)
                return
            }
            if command == "mount-on-startup", args.count == 2, ["on", "off"].contains(args[1]) {
                var profile = try Settings.load(url, defaults: false)
                guard args[1] == "off" || profile.supportsStartup else {
                    throw SettingsError("Reserved-port NFS requires a manual mount.")
                }
                profile.mountOnStartup = args[1] == "on"
                try profile.save(to: url)
                print("Mount on startup is " + args[1] + ".")
                return
            }
            if command == "ha-pair" || command == "ha-off" {
                guard command == "ha-pair" ? (3...5).contains(args.count) : args.count == 1 else {
                    throw SettingsError(usage)
                }
                var profile = try Settings.load(url, defaults: false)
                guard try !profile.request("status").connected else {
                    throw SettingsError("Eject this volume before changing its HA replicas.")
                }
                if command == "ha-pair" {
                    let entries = args.dropFirst().map { $0.lowercased() }.sorted()
                    try Settings.validateReplicas(entries, fixture: profile.allowLocalCold,
                                                  localID: profile.publicID())
                    profile.replicas = entries
                } else {
                    profile.replicas = nil
                }
                try profile.save(to: url)
                print(command == "ha-off" ? "HA replicas disabled." : "Replicas saved. Mount to connect.")
                return
            }
            if ["peer-id", "peer-pair", "peer-off"].contains(command) {
                guard args.count == (command == "peer-pair" ? 2 : 1) else { throw SettingsError(usage) }
                var profile = try Settings.load(url, defaults: false)
                if command == "peer-id" {
                    print(try profile.publicID())
                    return
                }
                guard try !profile.request("status").connected else {
                    throw SettingsError("Eject this volume before changing its paired device.")
                }
                profile.peerID = command == "peer-off" ? nil : args[1].lowercased()
                if command == "peer-pair" {
                    guard let pin = profile.paired, pin != (try profile.publicID()) else {
                        throw SettingsError(
                            "Enter the other device’s 64-character public ID for this SMB library.")
                    }
                }
                try profile.save(to: url)
                print(command == "peer-off" ? "Peer cache disabled." : "Paired ID saved. Mount to connect.")
                return
            }
            if args == ["push", "--include-edits"] || args == ["sync"] {
                command = "push"
            } else if args.count != 1
                || ![
                    "init", "doctor", "status", "pending", "push", "serve", "mount", "apply", "evict",
                    "unmount",
                ].contains(command)
            {
                throw SettingsError(usage)
            }
            if command == "init" {
                try Settings().save(to: url, replace: false)
                print(url.path)
                return
            }
            let config = try Settings.load(url, defaults: !custom)
            let bytes = try config.run(command == "mount" ? "serve" : command)
            let result = try JSONDecoder().decode(Snapshot.self, from: bytes)
            if command == "pending" && result.ok {
                let json = try JSONSerialization.jsonObject(with: bytes) as? [String: Any]
                let list = json?["pending"] as? [[String: Any]] ?? []
                let data = try JSONSerialization.data(
                    withJSONObject: list, options: [.sortedKeys, .withoutEscapingSlashes])
                print(String(decoding: data, as: UTF8.self))
            } else {
                print(String(decoding: bytes, as: UTF8.self))
            }
            if !result.ok { exit(1) }
        } catch {
            FileHandle.standardError.write(Data(("vsfs: " + error.localizedDescription + "\n").utf8))
            exit(1)
        }
    }
}
