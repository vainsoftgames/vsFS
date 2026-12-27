import Foundation

struct SettingsError: LocalizedError {
    let message: String
    init(_ message: String) { self.message = message }
    var errorDescription: String? { message }
}

struct Settings: Codable, Equatable, Sendable {
    var schemaVersion = 1
    var hotPath = "~/Library/Application Support/vsFS/HOT"
    var coldPath = "/Volumes/vsEarth/projects/vsFS"
    var mountPath = "~/vsFS"
    var cacheMiB: Int64 = 2048
    var reserveMiB: Int64 = 4096
    // Retain compatibility with early single-volume development settings.
    var retentionDays: Int32?
    var expirationSeconds: Int64? = 30 * 86400
    var syncDelaySeconds: Int64? = 15
    var delay: Int64 { syncDelaySeconds ?? 15 }
    var expiry: Int64 { expirationSeconds ?? Int64(retentionDays ?? 30) * 86400 }
    var name: String { (mountPath as NSString).lastPathComponent }
    var nfsReservedPort: Bool?
    var mountOnStartup: Bool?
    var supportsStartup: Bool { !(isNFS && nfsReservedPort == true) }
    var startsAutomatically: Bool { mountOnStartup == true && supportsStartup }
    var peerID: String?
    var replicas: [String]?
    var paired: String? {
        guard !isNFS, let pin = peerID, pin.utf8.count == 64,
            pin.utf8.allSatisfy({
                (48...57).contains($0) || (97...102).contains($0) || (65...70).contains($0)
            })
        else { return nil }
        return pin.lowercased()
    }
    func publicID() throws -> String {
        try validate()
        guard !isNFS, let raw = vsfs_peer_id(Self.expand(hotPath), Self.expand(coldPath)) else {
            throw SettingsError(
                "Connect the SMB folder and check that this build includes the Bonjour library.")
        }
        defer { vsfs_free(raw) }
        return String(cString: raw)
    }
    var isNFS: Bool { coldPath.hasPrefix("nfs://") }
    var expirationDescription: String {
        if expiry == -1 { return "Until eject" }
        if expiry == 0 { return "No idle expiry" }
        for (multiple, unit) in [(Int64(86400), "day"), (3600, "hour"), (60, "minute"), (1, "second")]
        where expiry % multiple == 0 {
            return "\(expiry/multiple)-\(unit) cache"
        }
        return "Manual cache"
    }
    var allowLocalCold = false
    var hidden = false

    static var defaultURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("Library/Application Support/vsFS/config.json")
    }
    static func expand(_ path: String) -> String {
        path.hasPrefix("~") ? (path as NSString).expandingTildeInPath : path
    }
    static func load(_ url: URL, defaults: Bool) throws -> Settings {
        guard FileManager.default.fileExists(atPath: url.path) else {
            if defaults { return Settings() }
            throw SettingsError("Configuration missing at \(url.path). Run init first.")
        }
        let data = try Data(contentsOf: url)
        let settings = try JSONDecoder().decode(Settings.self, from: data)
        try settings.validate()
        return settings
    }
    func validate() throws {
        guard schemaVersion == 1 else { throw SettingsError("Unsupported vsFS configuration version.") }
        guard (4...68_719_476_736).contains(cacheMiB), (1...68_719_476_736).contains(reserveMiB),
            (-1...315_360_000).contains(expiry)
        else {
            throw SettingsError("Use at least 4 MiB of cache, 1 MiB of reserve and a valid expiration time.")
        }
        guard (1...3600).contains(delay) else {
            throw SettingsError("Choose 1 to 3,600 seconds of idle time before sync.")
        }
        try Self.validateName(name)
        if let replicas {
            guard !isNFS else { throw SettingsError("HA replicas require SMB storage.") }
            try Self.validateReplicas(replicas, fixture: allowLocalCold)
        }
        if isNFS {
            guard !coldPath.contains("\0") && coldPath.dropFirst(6).split(separator: "/").count > 1 else {
                throw SettingsError("Enter an NFS IP and an export path such as /vsEarth.")
            }
            if let error = vsfs_check_export(coldPath, allowLocalCold ? 1 : 0) {
                defer { vsfs_free(error) }
                throw SettingsError(String(cString: error))
            }
        }
        let paths = (isNFS ? [hotPath, mountPath] : [hotPath, coldPath, mountPath]).map(Self.expand)
        for path in paths {
            guard path.hasPrefix("/"), path != "/", !path.contains("\0"),
                !path.split(separator: "/").contains(where: { $0 == ".." || $0 == "." })
            else {
                throw SettingsError("Choose absolute folders without path traversal.")
            }
        }
        for a in paths.indices {
            for b in paths.indices where a != b {
                let left = URL(fileURLWithPath: paths[a], isDirectory: true).standardizedFileURL.path
                    .lowercased()
                let right = URL(fileURLWithPath: paths[b], isDirectory: true).standardizedFileURL.path
                    .lowercased()
                guard !(left + "/").hasPrefix(right + "/") else {
                    throw SettingsError("The drive, HOT and COLD must be separate folders.")
                }
            }
        }
    }
    static func validateName(_ s: String) throws {
        let invalid = CharacterSet(charactersIn: "\\/:,").union(.controlCharacters)
        guard !s.isEmpty, !s.hasPrefix("."), s != "..", s.utf8.count <= 120,
            s.trimmingCharacters(in: .whitespacesAndNewlines) == s, s.rangeOfCharacter(from: invalid) == nil
        else {
            throw SettingsError("Use a volume name without slashes, commas, colons or a leading dot.")
        }
    }
    func save(to url: URL, replace: Bool = true) throws {
        try validate()
        try FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(),
            withIntermediateDirectories: true,
            attributes: [.posixPermissions: 0o700])
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys, .withoutEscapingSlashes]
        let bytes = try encoder.encode(self) + Data([10])
        try bytes.write(to: url, options: replace ? [.atomic] : [.withoutOverwriting])
    }
    func run(_ command: String) throws -> Data {
        try validate()
        guard
            let raw = vsfs_run(
                command, Self.expand(hotPath), Self.expand(coldPath), Self.expand(mountPath),
                cacheMiB << 20, reserveMiB << 20, expiry,
                allowLocalCold ? 1 : 0, hidden ? 1 : 0, nfsReservedPort == true ? 1 : 0, delay, paired ?? "",
                (replicas ?? []).sorted().joined(separator: "\n"))
        else {
            throw SettingsError("Could not allocate a vsFS response.")
        }
        defer { vsfs_free(raw) }
        return Data(bytes: raw, count: strlen(raw))
    }
    func request(_ command: String) throws -> Snapshot {
        try JSONDecoder().decode(Snapshot.self, from: run(command))
    }
}

struct PendingItem: Decodable, Identifiable, Sendable {
    let path, kind, problem, hotFile: String
    let size: Int64
    var wait: Int64?
    var open, incomplete: Bool?
    var id: String { hotFile }
}
struct ReplicaNode: Decodable, Identifiable, Sendable {
    let address, state: String
    let lastSeenSeconds, retrySeconds, failures: Int64
    var id: String { address }
}

struct Snapshot: Decodable, Sendable {
    var haNodes: [ReplicaNode]?
    let ok: Bool
    let message: String
    var mounted: Bool?
    var hotPath, coldPath, mountPath: String?
    var coldFree, coldTotal: Int64?
    var hotFree, hotTotal, cacheBytes, cacheBlocks, hits, fills, coldRead, hotRead: Int64?
    var activeFills, bypasses, uploaded, staged, pendingBytes, progress, goal, conflicts: Int64?
    var unindexed, expirationSeconds, cacheLimit, reserve: Int64?
    var syncing, direction, lastSync, lastPath: String?
    var syncDelaySeconds, lastSyncTime, published, pulled, archived, refreshed: Int64?
    var coldOnline, canResumeOffline: Bool?
    var coldState, reconnectURL: String?
    var reconnects: Int?
    var haActive: Bool?
    var haConfigured, haOnline, haAgreed, haApproved, haRead, haFailovers, haErrors: Int64?
    var peerActive: Bool?
    var peerConnections, peerRead, peerServed, peerMisses, peerSkipped, peerFailures: Int64?
    var pending: [PendingItem]?
    var connected: Bool { mounted == true }
    var changes: [PendingItem] { pending ?? [] }
}

struct ShareOption: Codable, Identifiable, Sendable {
    let path: String
    let visible: Bool
    var clientListed: Bool?
    var hint: String {
        if clientListed == false { return "Other IPs" }
        if clientListed == true { return "This Mac listed" }
        return visible ? "NFS 4.1" : "Advertised"
    }
    var id: String { path }
}
struct Discovery: Decodable, Sendable {
    let ok: Bool
    let message: String
    var host, client: String?
    var shares: [ShareOption]?
    static func data(_ address: String, reserved: Bool = false) throws -> Data {
        guard !address.contains("\0"), let raw = vsfs_discover(address, reserved ? 1 : 0) else {
            throw SettingsError("Invalid NFS address")
        }
        defer { vsfs_free(raw) }
        return Data(bytes: raw, count: strlen(raw))
    }
    static func lookup(_ address: String, reserved: Bool = false) throws -> Discovery {
        try JSONDecoder().decode(Discovery.self, from: data(address, reserved: reserved))
    }
}
struct Profiles {
    static var root: URL {
        Settings.defaultURL.deletingLastPathComponent().appendingPathComponent("Volumes", isDirectory: true)
    }
    static func all() throws -> [(URL, Settings)] {
        var urls = [Settings.defaultURL]
        if FileManager.default.fileExists(atPath: root.path) {
            let files = try FileManager.default.contentsOfDirectory(at: root, includingPropertiesForKeys: nil)
            urls += files.filter { $0.pathExtension == "json" }.sorted {
                $0.lastPathComponent < $1.lastPathComponent
            }
        }
        return try urls.map { ($0, try Settings.load($0, defaults: $0 == Settings.defaultURL)) }
    }
    static func address(named name: String) throws -> URL {
        let matches = try all().filter { $0.1.name.caseInsensitiveCompare(name) == .orderedSame }
        guard matches.count == 1 else { throw SettingsError("No unique saved volume named \(name).") }
        return matches[0].0
    }
    static func check(_ settings: Settings, excluding url: URL?) throws {
        try settings.validate()
        func local(_ p: String) -> String {
            URL(fileURLWithPath: Settings.expand(p), isDirectory: true).standardizedFileURL
                .resolvingSymlinksInPath().path.lowercased() + "/"
        }
        for (file, other) in try all() where file != url {
            guard other.name.caseInsensitiveCompare(settings.name) != .orderedSame else {
                throw SettingsError("That volume name is already in use.")
            }
            for a in [settings.hotPath, settings.mountPath].map(local) {
                for b in [other.hotPath, other.mountPath].map(local) where a.hasPrefix(b) || b.hasPrefix(a) {
                    throw SettingsError("Use a separate HOT folder and mount location for each volume.")
                }
            }
        }
    }
    static func newURL() -> URL {
        root.appendingPathComponent(UUID().uuidString + ".json")
    }
}
