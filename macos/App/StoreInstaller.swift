import AppKit

/// The update worker is the installed executable in a second process. It can
/// only replace its own standalone bundle, after its parent has quit normally.
enum StoreInstaller {
    static let argument = "--vsfs-install-update"
    static let identifier = "io.vainsoft.vsfs"
    typealias Failure = StoreUpdate.Failure
    enum InstallMode { case automatic, location, blocked }

    static let completed = "--vsfs-update-completed"
    static let failed = "--vsfs-update-failed"

    private static func check(_ app: URL, version: String, replacement: Bool = false) throws {
        let contents = app.appendingPathComponent("Contents")
        let data = try Data(contentsOf: contents.appendingPathComponent("Info.plist"))
        guard
            let info = try PropertyListSerialization.propertyList(from: data, format: nil) as? [String: Any],
            info["CFBundleIdentifier"] as? String == identifier,
            info["CFBundleExecutable"] as? String == "vsFS",
            info["CFBundleShortVersionString"] as? String == version,
            !replacement
                || !FileManager.default.fileExists(
                    atPath: contents.appendingPathComponent("embedded.provisionprofile").path),
            (try app.resourceValues(forKeys: [.isSymbolicLinkKey])).isSymbolicLink != true,
            try run("/usr/bin/codesign", ["--verify", "--deep", "--strict", app.path])
        else { throw Failure.authenticity }
    }

    private static func run(_ path: String, _ arguments: [String]) throws -> Bool {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: path)
        process.arguments = arguments
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        try process.run()
        process.waitUntilExit()
        return process.terminationStatus == 0
    }

    private static func writable(_ app: URL) throws -> Bool {
        let files = FileManager.default
        let link = try app.resourceValues(forKeys: [.isSymbolicLinkKey]).isSymbolicLink
        return app.pathExtension == "app" && !app.path.contains("/AppTranslocation/") && link != true
            && files.isWritableFile(atPath: app.deletingLastPathComponent().path)
            && files.isWritableFile(atPath: app.path)
    }

    /// Check the downloaded app before offering a restart. Never write beside
    /// the running copy until the user actually requests an installation.
    static func preflight(_ release: StoreUpdate, archive: URL, installed: String) throws -> InstallMode {
        let candidate = try extract(
            archive: archive, hash: release.sha256, version: release.version,
            installed: installed, parent: FileManager.default.temporaryDirectory, size: release.size)
        defer { try? FileManager.default.removeItem(at: candidate.deletingLastPathComponent()) }
        guard Bundle.main.bundleIdentifier == identifier else { return .location }
        guard try approved(candidate) else { return .blocked }
        guard try writable(Bundle.main.bundleURL) else { return .location }
        return .automatic
    }

    /// The worker always validates a fresh snapshot and checks macOS approval
    /// independently, even after a successful preflight.
    static func stage(archive: URL, hash: String, version: String, app: URL, installed: String) throws -> URL
    {
        guard try writable(app) else { throw Failure.location }
        try check(app, version: installed)
        return try extract(
            archive: archive, hash: hash, version: version, installed: installed,
            parent: app.deletingLastPathComponent())
    }

    private static func extract(
        archive: URL, hash: String, version: String, installed: String, parent: URL, size: Int? = nil
    ) throws -> URL {
        let files = FileManager.default
        guard
            try StoreUpdate.components(installed).lexicographicallyPrecedes(StoreUpdate.components(version)),
            let bytes = StoreUpdate.snapshot(archive, expected: hash, bytes: size)
        else { throw Failure.changed }
        guard ArchiveTrust.authentic(bytes) else { throw Failure.authenticity }
        let folder = parent.appendingPathComponent(".vsFS-update-" + UUID().uuidString)
        try files.createDirectory(
            at: folder, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        do {
            let zip = folder.appendingPathComponent("release.zip")
            try bytes.write(to: zip, options: .withoutOverwriting)
            // Preserve the original download's quarantine for the system extractor.
            if let properties = try archive.resourceValues(forKeys: [.quarantinePropertiesKey])
                .quarantineProperties
            {
                try (zip as NSURL).setResourceValue(properties, forKey: .quarantinePropertiesKey)
            }
            guard try run("/usr/bin/ditto", ["-x", "-k", zip.path, folder.path]) else {
                throw Failure.install
            }
            try files.removeItem(at: zip)
            let next = folder.appendingPathComponent("vsFS.app")
            let top = try files.contentsOfDirectory(atPath: folder.path)
            guard top == ["vsFS.app"] else { throw Failure.install }
            try check(next, version: version, replacement: true)
            return next
        } catch {
            try? files.removeItem(at: folder)
            throw error
        }
    }

    static func swap(_ app: URL, _ candidate: URL) throws {
        guard renamex_np(app.path, candidate.path, UInt32(RENAME_SWAP)) == 0 else { throw Failure.install }
    }

    static func approved(_ app: URL) throws -> Bool {
        let rule =
            #"anchor apple generic and identifier "io.vainsoft.vsfs" and certificate leaf[subject.OU] = "EZA8YAV34W" and certificate 1[field.1.2.840.113635.100.6.2.6] exists and certificate leaf[field.1.2.840.113635.100.6.1.13] exists"#
        return try run("/usr/sbin/spctl", ["--assess", "--type", "execute", app.path])
            && run("/usr/bin/codesign", ["--verify", "--strict", "-R=" + rule, app.path])
    }

    static func prepare(_ release: StoreUpdate, archive: URL, remount: [String]) throws {
        guard Bundle.main.bundleIdentifier == identifier, let executable = Bundle.main.executableURL else {
            throw Failure.location
        }
        let process = Process()
        let status = Pipe()
        process.executableURL = executable
        process.arguments = [argument, archive.path, release.sha256, release.version] + remount
        process.standardInput = FileHandle.nullDevice
        process.standardOutput = status
        try process.run()
        defer { try? status.fileHandleForReading.close() }
        let reply = try status.fileHandleForReading.read(upToCount: 1)?.first
        switch reply {
        case 1: return
        case 2: throw Failure.changed
        case 3: throw Failure.authenticity
        case 4: throw Failure.location
        case 5: throw Failure.blocked
        default: throw Failure.install
        }
    }

    @MainActor static func worker() async {
        let args = CommandLine.arguments
        let pid = getppid()
        let app = Bundle.main.bundleURL
        let remount = Array(args.dropFirst(5))
        guard args.count >= 5, args[1] == argument, Bundle.main.bundleIdentifier == identifier, pid > 1,
            remount.allSatisfy({ $0.utf8.count == 64 && $0.allSatisfy(\.isHexDigit) }),
            let parent = NSRunningApplication(processIdentifier: pid),
            parent.executableURL?.standardizedFileURL == Bundle.main.executableURL?.standardizedFileURL,
            let installed = Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String,
            let identity = try? app.resourceValues(forKeys: [.fileResourceIdentifierKey])
                .fileResourceIdentifier
        else { return }
        let candidate: URL
        do {
            candidate = try stage(
                archive: URL(fileURLWithPath: args[2]), hash: args[3], version: args[4],
                app: app, installed: installed)
        } catch {
            let byte: UInt8
            switch error {
            case Failure.changed: byte = 2
            case Failure.authenticity: byte = 3
            case Failure.location: byte = 4
            default: byte = 0
            }
            try? FileHandle.standardOutput.write(contentsOf: Data([byte]))
            return
        }
        let folder = candidate.deletingLastPathComponent()
        var handedOff = false
        defer { if !handedOff { try? FileManager.default.removeItem(at: folder) } }
        do {
            // A ZIP signature identifies our publisher. macOS independently
            // decides whether the replacement may run. Never clear quarantine.
            guard try approved(candidate) else {
                try? FileHandle.standardOutput.write(contentsOf: Data([5]))
                return
            }
            guard getppid() == pid else { return }
            let gate = try DesktopSession.updateGate()
            defer { close(gate) }
            try FileHandle.standardOutput.write(contentsOf: Data([1]))
            try FileHandle.standardOutput.close()
            for _ in 0..<600 {
                if getppid() != pid { break }
                try await Task.sleep(for: .milliseconds(100))
            }
            guard getppid() != pid,
                let current = try app.resourceValues(forKeys: [.fileResourceIdentifierKey])
                    .fileResourceIdentifier,
                current.isEqual(identity)
            else { return }
            guard (try? approved(candidate)) == true else {
                let config = NSWorkspace.OpenConfiguration()
                config.createsNewApplicationInstance = true
                config.arguments = [failed] + remount
                _ = try? await NSWorkspace.shared.openApplication(at: app, configuration: config)
                return
            }
            handedOff = true
            await replace(app, with: candidate, installed: installed, version: args[4], remount: remount)
        } catch { return }
    }

    @MainActor static func replace(
        _ app: URL, with candidate: URL, installed: String, version: String, remount: [String]
    ) async {
        var clean = true
        defer { if clean { try? FileManager.default.removeItem(at: candidate.deletingLastPathComponent()) } }
        do {
            try check(app, version: installed)
            try check(candidate, version: version, replacement: true)
            guard try approved(candidate) else { throw Failure.blocked }
            try swap(app, candidate)
            clean = false
            let config = NSWorkspace.OpenConfiguration()
            config.createsNewApplicationInstance = true
            config.promptsUserIfNeeded = false
            config.arguments = [completed] + remount
            do {
                let launched = try await NSWorkspace.shared.openApplication(at: app, configuration: config)
                for _ in 0..<100 {
                    if launched.isFinishedLaunching || launched.isTerminated { break }
                    try await Task.sleep(for: .milliseconds(100))
                }
                guard launched.isFinishedLaunching, !launched.isTerminated else { throw Failure.install }
                clean = true
            } catch {
                try swap(app, candidate)
                clean = true
                throw error
            }
        } catch {
            if clean {
                let config = NSWorkspace.OpenConfiguration()
                config.createsNewApplicationInstance = true
                config.arguments = [failed] + remount
                _ = try? await NSWorkspace.shared.openApplication(at: app, configuration: config)
            } else {
                // A failed rollback must leave the old copy recoverable.
                NSWorkspace.shared.activateFileViewerSelecting([candidate])
            }
        }
    }
}
