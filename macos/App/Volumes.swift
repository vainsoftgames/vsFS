import Foundation
import SwiftUI

extension DriveModel: Identifiable {}

@MainActor final class VolumeManager: ObservableObject {
    @Published private(set) var volumes: [DriveModel]
    @Published var selected: URL
    @Published var editor: VolumeEditor?
    @Published var removing = false
    let updates = Updates()
    let login = LoginItem()
    @Published var pane: PreferencePane?
    @Published private(set) var installing = false
    private var installedAndQuitting = false
    private var started = false
    private(set) var quitting = false
    @Published var requestedLink: DriveLink?
    var current: DriveModel { volumes.first { $0.id == selected } ?? volumes[0] }

    #if VSFS_UPDATE_TESTS
        init(testDrive: DriveModel) {
            volumes = [testDrive]
            selected = testDrive.id
        }
    #endif
    init() {
        var result = [DriveModel()]
        do {
            if FileManager.default.fileExists(atPath: Profiles.root.path) {
                let files = try FileManager.default.contentsOfDirectory(
                    at: Profiles.root, includingPropertiesForKeys: nil)
                let extra = files.filter { $0.pathExtension == "json" }.map { DriveModel(url: $0) }
                result += extra.sorted { $0.name.localizedStandardCompare($1.name) == .orderedAscending }
            }
        } catch { result[0].report(error.localizedDescription, error: true) }
        volumes = result
        selected = result[0].id
    }
    var reopenWindow: (() -> Void)?
    func start() {
        guard !started else { return }
        started = true
        let arguments = Array(CommandLine.arguments.dropFirst())
        let resumed = arguments.first == StoreInstaller.completed || arguments.first == StoreInstaller.failed
        let ids = resumed ? Set(arguments.dropFirst()) : []
        for drive in volumes { drive.begin(onLaunch: true, restoring: ids.contains(drive.restartID)) }
        if arguments.first == StoreInstaller.failed {
            updates.problem = "The new build could not start. Your previous version was restored."
            pane = .updates
        } else {
            updates.check(onStartup: true)
        }
    }
    func preferences(_ tab: PreferencePane) {
        guard editor == nil && !installing && !quitting && requestedLink == nil else { return }
        current.showWindow()
        pane = tab
        if tab == .updates { updates.check() }
    }
    func edit(_ drive: DriveModel? = nil) {
        guard !installing && !quitting && pane == nil && requestedLink == nil else { return }
        if let drive, drive.busy || (drive.serving && !drive.mounted) { return }
        editor = VolumeEditor(drive: drive, defaultSettings: current.settings)
    }
    func save(_ form: VolumeEditor, mount: Bool) throws {
        let settings = try form.settings()
        if form.cacheOnly, let target = form.existing {
            try target.applyCache(settings)
            editor = nil
            return
        }
        try Profiles.check(settings, excluding: form.existing?.id)
        let target: DriveModel
        if let drive = form.existing {
            let changed =
                settings.hotPath != drive.settings.hotPath || settings.coldPath != drive.settings.coldPath
            guard !changed || !drive.protectedData else {
                throw SettingsError(
                    "This volume has pending files. Create a separate volume to change storage.")
            }
            if settings.coldPath != drive.settings.coldPath
                && Settings.expand(settings.hotPath) == Settings.expand(drive.settings.hotPath)
                && FileManager.default.fileExists(
                    atPath: Settings.expand(settings.hotPath) + "/.vsfs-mac/index.sqlite")
            {
                throw SettingsError(
                    "This HOT folder is bound to the previous library. Choose another HOT folder for the new COLD source."
                )
            }
            try drive.save(settings)
            target = drive
        } else {
            let url = Profiles.newURL()
            try settings.save(to: url, replace: false)
            target = DriveModel(url: url)
            volumes.append(target)
            target.begin()
        }
        editor = nil
        selected = target.id
        if mount { target.mount() } else { target.report("Saved \(target.name).") }
    }
    func archive(_ drive: DriveModel) {
        guard
            drive.id != Settings.defaultURL && !drive.mounted && !drive.serving && !drive.busy
                && !drive.protectedData
        else {
            drive.report("Eject the volume and sync changes before removing its settings.", error: true)
            return
        }
        do {
            let archive = Profiles.root.appendingPathComponent("Archived", isDirectory: true)
            try FileManager.default.createDirectory(at: archive, withIntermediateDirectories: true)
            try FileManager.default.moveItem(
                at: drive.id, to: archive.appendingPathComponent(drive.id.lastPathComponent))
            drive.end()
            volumes.removeAll { $0.id == drive.id }
            selected = volumes[0].id
        } catch { drive.report(error.localizedDescription, error: true) }
    }
    // Downloading never interrupts I/O. For a user-confirmed installation,
    // check again after a normal eject to catch saves racing the first check.
    static func safeToRestart(_ state: Snapshot) -> Bool {
        state.ok && state.coldOnline != false && state.pending?.isEmpty == true && state.unindexed == 0
            && (state.syncing ?? "").isEmpty && (state.activeFills ?? 0) == 0
    }
    func install(_ release: StoreUpdate, archive: URL) async throws {
        guard !installing, !quitting, editor == nil, !volumes.contains(where: { $0.busy }) else {
            throw SettingsError("Wait for storage operations to finish before installing.")
        }
        installing = true
        for volume in volumes { volume.suspending = true }
        var ejected = [DriveModel]()
        do {
            var owned = [DriveModel]()
            for drive in volumes {
                let settings = drive.settings
                let status = try await Task.detached { try settings.request("status") }.value
                guard status.coldOnline != false else {
                    throw SettingsError("Wait for \(drive.name) to reconnect before installing.")
                }
                guard Self.safeToRestart(status) else {
                    throw SettingsError("Wait for \(drive.name) to finish syncing before installing.")
                }
                guard status.connected == drive.serving else {
                    throw SettingsError("Eject \(drive.name) in the process that mounted it before updating.")
                }
                if status.connected {
                    guard settings.supportsStartup else {
                        throw SettingsError(
                            "Manually eject \(drive.name) before updating. It requires NFS authorization.")
                    }
                    owned.append(drive)
                }
            }
            for drive in owned {
                let settings = drive.settings
                let state = try await Task.detached { try settings.request("unmount") }.value
                guard state.ok else { throw SettingsError(state.message) }
                ejected.append(drive)
                for _ in 0..<400 where drive.serving { try await Task.sleep(for: .milliseconds(50)) }
                let final = try await Task.detached { try settings.request("status") }.value
                guard !drive.serving && !final.connected && Self.safeToRestart(final) else {
                    throw SettingsError("A save arrived during eject. Let \(drive.name) sync and try again.")
                }
            }
            let ids = ejected.map(\.restartID)
            try await Task.detached {
                try StoreInstaller.prepare(release, archive: archive, remount: ids)
            }.value
            installedAndQuitting = true
            NSApp.terminate(nil)
        } catch {
            installing = false
            for drive in volumes { drive.suspending = false }
            for drive in ejected { drive.resumeMount() }
            throw error
        }
    }
    func shouldQuit() -> NSApplication.TerminateReply {
        if installedAndQuitting { return .terminateNow }
        if installing { return .terminateCancel }
        if quitting { return .terminateLater }
        if let busy = volumes.first(where: { $0.busy }) {
            selected = busy.id
            busy.showWindow()
            busy.report("Wait for the current operation before quitting.", error: true)
            return .terminateCancel
        }
        let owned = volumes.filter { $0.serving }
        if owned.isEmpty { return .terminateNow }
        quitting = true
        for volume in volumes { volume.suspending = true }
        Task {
            for drive in owned where drive.serving {
                let settings = drive.settings
                do {
                    let result = try await Task.detached { try settings.request("unmount") }.value
                    if !result.ok { throw SettingsError(result.message) }
                    while drive.serving { try? await Task.sleep(for: .milliseconds(50)) }
                } catch {
                    quitting = false
                    for volume in volumes { volume.suspending = false }
                    selected = drive.id
                    drive.report(error.localizedDescription, error: true)
                    drive.showWindow()
                    NSApp.reply(toApplicationShouldTerminate: false)
                    return
                }
            }
            NSApp.reply(toApplicationShouldTerminate: true)
        }
        return .terminateLater
    }
}

@MainActor final class VolumeEditor: ObservableObject, Identifiable {
    enum Source: String {
        case folder = "Mounted folder"
        case nfs = "NFS 4.1"
    }
    enum Unit: Int64, Identifiable, CaseIterable {
        case seconds = 1
        case minutes = 60
        case hours = 3600
        case days = 86400
        case eject = -1
        case never = 0
        var id: Int64 { rawValue }
        var label: String {
            switch self {
            case .seconds: "Seconds"
            case .minutes: "Minutes"
            case .hours: "Hours"
            case .days: "Days"
            case .eject: "On eject"
            case .never: "Never"
            }
        }
    }
    let existing: DriveModel?
    let cacheOnly: Bool
    @Published var name: String
    @Published var mountParent: String
    @Published var hot: String
    @Published var folder: String
    @Published var peerID: String?
    @Published var replicas: [String]?
    @Published var delay: String
    @Published var cache: String
    @Published var reserve: String
    @Published var count: String
    @Published var unit: Unit
    @Published var source: Source
    @Published var address: String
    @Published var exportPath: String
    @Published var reservedPort: Bool
    @Published var mountOnStartup: Bool
    @Published var issue: String?
    @Published var lookup: Discovery?
    @Published var finding = false
    @Published var checking = false
    @Published var checked: String?
    var automaticHot: String {
        "~/Library/Application Support/vsFS/HOT-" + name
    }
    var mountPath: String {
        (mountParent as NSString).appendingPathComponent(name)
    }
    init(drive: DriveModel?, defaultSettings: Settings) {
        existing = drive
        cacheOnly = drive?.mounted == true
        let s = drive?.settings ?? defaultSettings
        let title = drive == nil ? "New Volume" : s.name
        name = title
        mountParent = drive == nil ? "~" : (s.mountPath as NSString).deletingLastPathComponent
        hot = drive == nil ? "~/Library/Application Support/vsFS/HOT-" + title : s.hotPath
        peerID = drive == nil ? nil : s.paired
        replicas = drive == nil ? nil : s.replicas
        delay = String(s.delay)
        cache = String(s.cacheMiB)
        reserve = String(s.reserveMiB)
        source = s.isNFS ? .nfs : .folder
        reservedPort = s.nfsReservedPort ?? false
        mountOnStartup = drive != nil && s.startsAutomatically
        folder = s.isNFS ? "" : s.coldPath
        let remote = s.coldPath.dropFirst(6).split(separator: "/", maxSplits: 1)
        address =
            s.isNFS && !remote.isEmpty
            ? String(remote[0]).trimmingCharacters(in: CharacterSet(charactersIn: "[]"))
            : UserDefaults.standard.string(forKey: "LastNFSServer") ?? "192.168.1.102"
        exportPath = s.isNFS && remote.count == 2 ? "/" + String(remote[1]) : ""
        let expiry = s.expiry
        let u: Unit =
            expiry < 1
            ? (expiry == 0 ? Unit.never : Unit.eject)
            : ([Unit.days, .hours, .minutes, .seconds].first(where: { expiry % $0.rawValue == 0 })
                ?? Unit.days)
        unit = u
        count = u.rawValue > 0 ? String(expiry / u.rawValue) : "30"
    }
    func settings() throws -> Settings {
        try Settings.validateName(name)
        guard let budget = Int64(cache), let minimum = Int64(reserve) else {
            throw SettingsError("Enter the cache limit and reserve as whole MiB.")
        }
        guard let wait = Int64(delay), (1...3600).contains(wait) else {
            throw SettingsError("Enter 1 to 3,600 idle seconds before sync.")
        }
        var expiry = unit.rawValue
        if expiry > 0 {
            guard let n = Int64(count), n > 0, n <= 315_360_000 / expiry else {
                throw SettingsError("Choose an expiration between one second and 3,650 days.")
            }
            expiry *= n
        }
        var cold = folder
        if source == .nfs {
            let ip = address.trimmingCharacters(in: .whitespacesAndNewlines).trimmingCharacters(
                in: CharacterSet(charactersIn: "[]"))
            var ipv4 = in_addr()
            var ipv6 = in6_addr()
            guard inet_pton(AF_INET, ip, &ipv4) == 1 || inet_pton(AF_INET6, ip, &ipv6) == 1 else {
                throw SettingsError("Enter a valid NFS server IP.")
            }
            let path = exportPath.trimmingCharacters(in: CharacterSet(charactersIn: "/"))
            guard !path.isEmpty else { throw SettingsError("Choose a share or enter an export path.") }
            cold = "nfs://" + (ip.contains(":") ? "[\(ip)]" : ip) + "/" + path
        }
        var s = existing?.settings ?? Settings()
        if !cacheOnly {
            s.peerID = source == .folder ? peerID : nil
            s.replicas = source == .folder ? replicas : nil
            s.hotPath = hot
            s.coldPath = cold
            s.nfsReservedPort = source == .nfs ? reservedPort : nil
            s.mountPath = mountPath
        }
        s.mountOnStartup = mountOnStartup && s.supportsStartup
        s.syncDelaySeconds = wait
        s.expirationSeconds = expiry
        s.retentionDays = nil
        s.cacheMiB = budget
        s.reserveMiB = minimum
        try s.validate()
        return s
    }
    func discover() {
        let ip = address.trimmingCharacters(in: .whitespacesAndNewlines)
        let useReservedPort = reservedPort
        finding = true
        issue = nil
        lookup = nil
        checked = nil
        Task {
            defer { finding = false }
            do {
                let found = try await Task.detached(priority: .userInitiated) {
                    try Discovery.lookup(ip, reserved: useReservedPort)
                }.value
                guard address.trimmingCharacters(in: .whitespacesAndNewlines) == ip else { return }
                lookup = found
                if let host = found.host { UserDefaults.standard.set(host, forKey: "LastNFSServer") }
            } catch { issue = error.localizedDescription }
        }
    }
    func check() {
        issue = nil
        checked = nil
        checking = true
        Task {
            defer { checking = false }
            do {
                let s = try settings()
                try Profiles.check(s, excluding: existing?.id)
                let result = try await Task.detached(priority: .userInitiated) { try s.request("doctor") }
                    .value
                guard (try? settings()) == s else { return }
                if result.ok {
                    checked = result.message + (result.coldTotal.map { "  •  " + capacity($0) } ?? "")
                } else {
                    issue = result.message
                }
            } catch { issue = error.localizedDescription }
        }
    }
}
