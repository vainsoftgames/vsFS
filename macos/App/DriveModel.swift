import AppKit
import SwiftUI

func capacity(_ bytes: Int64) -> String {
    let units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"]
    var value = Double(max(0, bytes))
    var i = 0
    while value >= 1024 && i < units.count - 1 {
        value /= 1024
        i += 1
    }
    let fraction = value < 100 && value.rounded() != value ? 1 : 0
    return value.formatted(.number.precision(.fractionLength(0...fraction))) + " " + units[i]
}

struct StorageVolume: Sendable {
    let free, total: Int64
    let local: Bool
    static func read(_ path: String) throws -> StorageVolume {
        let url = URL(fileURLWithPath: Settings.expand(path), isDirectory: true)
        let info = try url.resourceValues(forKeys: [
            .volumeIsLocalKey, .volumeAvailableCapacityKey,
            .volumeTotalCapacityKey, .isDirectoryKey,
        ])
        guard info.isDirectory == true, let free = info.volumeAvailableCapacity,
            let total = info.volumeTotalCapacity
        else {
            throw SettingsError("Folder unavailable")
        }
        return StorageVolume(free: Int64(free), total: Int64(total), local: info.volumeIsLocal == true)
    }
}

@MainActor final class DriveModel: ObservableObject {
    enum Operation: String {
        case mounting = "Mounting drive…"
        case unmounting = "Ejecting drive…"
        case pushing = "Syncing changes…"
        case checking = "Checking storage…"
        case applying = "Applying cache and sync settings…"
        case clearing = "Clearing cache…"
    }
    struct Notice: Identifiable {
        var id = UUID()
        let message: String
        let error: Bool
    }
    @Published private(set) var settings: Settings
    @Published private(set) var state = Snapshot(ok: true, message: "")
    @Published private(set) var volume: StorageVolume?
    @Published private(set) var operation: Operation?
    @Published var notice: Notice?
    @Published var confirmEviction = false
    @Published private(set) var startup = StartupPlan()
    private var checkingStartup = false
    var suspending = false
    var restartID: String {
        StoreUpdate.digest(
            Data(
                [configurationURL.path, settings.hotPath, settings.coldPath, settings.mountPath]
                    .joined(separator: "\0").utf8))
    }
    private var refreshing = false
    private var networkCheck = false
    private var lastProbe: Date = .distantPast
    private var timer: Timer?
    private var configurationError = false
    private(set) var serving = false
    private var connectedOnce = false
    private var revision = 0
    let configurationURL: URL
    var name: String { settings.name }
    nonisolated var id: URL { configurationURL }
    var mounted: Bool { state.connected }
    var busy: Bool { operation != nil || !(state.syncing ?? "").isEmpty }
    var protectedData: Bool { state.pending == nil || !state.changes.isEmpty || (state.unindexed ?? 0) > 0 }
    var canMount: Bool { !suspending && !configurationError && !busy && !serving && !mounted }
    var path: String { state.mountPath ?? Settings.expand(settings.mountPath) }
    var offline: Bool { mounted && state.coldOnline == false }
    var coldReady: Bool { !offline && volume.map { !$0.local || settings.allowLocalCold } == true }
    var statusLabel: String { offline ? "Offline" : (mounted ? "Mounted" : "Unmounted") }
    var replicaSummary: String? {
        guard let replicas = settings.replicas else { return nil }
        if !mounted { return "\(replicas.count) HA replicas configured" }
        if state.haActive != true { return "HA replicas unavailable" }
        return "HA · \(state.haOnline ?? 0)/\(replicas.count) servers online"
    }
    var offlineExplanation: String {
        switch state.coldState {
        case "differentLibrary": return "A different folder is mounted. Reconnect the original NAS folder to resume sync."
        case "signIn": return "Sign in to the NAS in Finder. Your changes are saved on HOT."
        default:
            if (state.haOnline ?? 0) > 0 && (state.haApproved ?? 0) > 0 {
                return "Open cached and verified replica files. Changes wait on HOT until the NAS reconnects."
            }
            return "Sync will resume when the NAS reconnects. Your changes are saved on HOT."
        }
    }
    var reconnectTarget: URL? {
        guard offline, let raw = state.reconnectURL, let url = URL(string: raw),
            url.scheme == "smb", url.host != nil, url.user == nil, url.password == nil,
            url.port == nil, url.query == nil, url.fragment == nil
        else { return nil }
        return url
    }

    init(url: URL = Settings.defaultURL) {
        configurationURL = url
        do { settings = try Settings.load(url, defaults: url == Settings.defaultURL) } catch {
            settings = Settings()
            configurationError = true
            notice = Notice(
                message: "Settings could not be loaded. \(error.localizedDescription)", error: true)
        }
    }
    func begin(onLaunch: Bool = false, restoring: Bool = false) {
        guard timer == nil else { return }
        if onLaunch && !configurationError { startup.schedule(settings, restoring: restoring) }
        refresh()
        timer = Timer.scheduledTimer(withTimeInterval: 2, repeats: true) { [weak self] _ in
            Task { @MainActor in self?.refresh() }
        }
    }
    // Only consider a startup mount after a successful local status check.
    // Recheck the saved revision after awaiting external disks or SMB.
    private func checkStartup() {
        guard startup.deadline != nil, !checkingStartup, !suspending else { return }
        if mounted || serving {
            startup.cancel()
            return
        }
        guard canMount else { return }
        let config = settings
        let version = revision
        checkingStartup = true
        Task {
            defer { checkingStartup = false }
            let known = state.canResumeOffline == true
            let ready = await Task.detached(priority: .utility) {
                StartupPlan.storageReady(config, knownOffline: known)
            }.value
            guard version == revision && !suspending && canMount else { return }
            switch startup.advance(connected: mounted, ready: ready) {
            case .mount: mount()
            case .expired:
                report("Startup mount timed out. Connect HOT and COLD, then choose Mount Drive.", error: true)
            case .wait, .finished: break
            }
        }
    }
    func setMountOnStartup(_ enabled: Bool) throws {
        guard !configurationError && !suspending && (!enabled || settings.supportsStartup) else {
            throw SettingsError("Open Volume Settings to review this drive.")
        }
        var saved = try Settings.load(configurationURL, defaults: configurationURL == Settings.defaultURL)
        guard saved.mountPath == settings.mountPath, saved.coldPath == settings.coldPath,
            saved.hotPath == settings.hotPath, !enabled || saved.supportsStartup
        else {
            throw SettingsError("The volume settings changed. Reopen vsFS and try again.")
        }
        saved.mountOnStartup = enabled
        try saved.save(to: configurationURL)
        settings.mountOnStartup = enabled
        if !enabled { startup.cancel() }
    }
    func resumeMount() {
        startup.schedule(settings, restoring: true)
        refresh()
    }
    func end() {
        startup.cancel()
        timer?.invalidate()
        timer = nil
    }
    func save(_ config: Settings) throws {
        guard !mounted && !busy else { throw SettingsError("Eject the drive before changing storage.") }
        try config.save(to: configurationURL)
        settings = config
        startup.cancel()
        configurationError = false
        state = Snapshot(ok: true, message: "")
        volume = nil
        revision += 1
        lastProbe = .distantPast
        notice = nil
        refresh()
    }
    func applyCache(_ config: Settings) throws {
        guard
            mounted && !busy && config.coldPath == settings.coldPath && config.mountPath == settings.mountPath
                && config.hotPath == settings.hotPath
        else {
            throw SettingsError("The volume changed. Reopen its settings to try again.")
        }
        try config.save(to: configurationURL)
        settings = config
        revision += 1
        command("apply", .applying)
    }
    func report(_ message: String, error: Bool = false) {
        let next = Notice(message: message, error: error)
        notice = next
        if !error {
            Task {
                try? await Task.sleep(for: .seconds(7))
                if notice?.id == next.id { notice = nil }
            }
        }
    }
    func refresh() {
        guard !configurationError else { return }
        let config = settings
        let version = revision
        if !mounted && !settings.isNFS && !networkCheck && -lastProbe.timeIntervalSinceNow > 12 {
            networkCheck = true
            Task {
                let value = await Task.detached(priority: .utility) {
                    try? StorageVolume.read(config.coldPath)
                }.value
                networkCheck = false
                if version == revision && !mounted {
                    volume = value
                    lastProbe = Date()
                }
            }
        }
        guard !refreshing else { return }
        refreshing = true
        Task {
            defer { refreshing = false }
            do {
                let snapshot = try await Task.detached(priority: .utility) { try config.request("status") }
                    .value
                guard revision == version else { return }
                if snapshot.ok {
                    if operation == .mounting && snapshot.connected { operation = nil }
                    if snapshot.connected { connectedOnce = true }
                    if snapshot.connected != state.connected { lastProbe = .distantPast }
                    if config.isNFS || snapshot.connected {
                        if let free = snapshot.coldFree, let total = snapshot.coldTotal {
                            volume = StorageVolume(free: free, total: total, local: false)
                        } else if !snapshot.connected {
                            volume = nil
                        }
                    }
                    state = snapshot
                    checkStartup()
                    if snapshot.connected && operation != .applying, let bytes = snapshot.cacheLimit,
                        let reserve = snapshot.reserve, let expiry = snapshot.expirationSeconds,
                        bytes != settings.cacheMiB << 20 || reserve != settings.reserveMiB << 20
                            || expiry != settings.expiry
                            || (snapshot.syncDelaySeconds ?? 15) != settings.delay
                    {
                        settings.cacheMiB = bytes >> 20
                        settings.reserveMiB = reserve >> 20
                        settings.expirationSeconds = expiry
                        settings.syncDelaySeconds = snapshot.syncDelaySeconds ?? 15
                    }
                } else if operation == nil {
                    report(snapshot.message, error: true)
                }
            } catch {
                if operation == nil && revision == version { report(error.localizedDescription, error: true) }
            }
        }
    }
    func mount() {
        guard canMount else { return }
        startup.cancel()
        let config = settings
        do {
            if !FileManager.default.fileExists(atPath: configurationURL.path) {
                try config.save(to: configurationURL, replace: false)
            }
        } catch {
            report(error.localizedDescription, error: true)
            return
        }
        operation = .mounting
        notice = nil
        serving = true
        connectedOnce = false
        Task {
            do {
                let result = try await Task.detached(priority: .userInitiated) {
                    try config.request("app-mount")
                }.value
                if !result.ok {
                    report(result.message, error: true)
                } else if connectedOnce {
                    report("Drive ejected. Pending files stay in HOT.")
                }
            } catch { report(error.localizedDescription, error: true) }
            serving = false
            if operation == .mounting { operation = nil }
            refresh()
        }
        Task {
            // Observe the mount helper's actual readiness, not just a launched task.
            while operation == .mounting {
                try? await Task.sleep(for: .milliseconds(250))
                refresh()
            }
        }
    }
    func command(_ action: String, _ task: Operation) {
        guard !busy && !suspending else { return }
        operation = task
        notice = nil
        let config = settings
        Task {
            defer {
                operation = nil
                refresh()
            }
            do {
                let result = try await Task.detached(priority: .userInitiated) {
                    try config.request(action)
                }.value
                if result.mounted != nil { state = result }
                if task == .applying && !result.ok {
                    report(result.message + " Saved settings will apply on the next mount.", error: true)
                } else if !result.ok || task != .unmounting {
                    report(result.message, error: !result.ok)
                }
            } catch {
                report(error.localizedDescription, error: true)
            }
        }
    }
    func unmount() { command("unmount", .unmounting) }
    func sync() {
        command("push", .pushing)
    }
    func reveal() {
        guard mounted else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path, isDirectory: true))
    }
    func showWindow() {
        NSApp.unhide(nil)
        NSApp.activate(ignoringOtherApps: true)
        if let window = NSApp.windows.first(where: {
            $0.identifier?.rawValue == "drive" || $0.title == "vsFS"
        }) {
            if window.isMiniaturized { window.deminiaturize(nil) }
            window.makeKeyAndOrderFront(nil)
        }
    }
    func export(_ item: PendingItem) {
        let panel = NSSavePanel()
        panel.nameFieldStringValue = (item.path as NSString).lastPathComponent
        panel.prompt = "Save Copy"
        panel.canCreateDirectories = true
        guard panel.runModal() == .OK, let url = panel.url else { return }
        let roots = [settings.hotPath, settings.coldPath, settings.mountPath].filter {
            !$0.hasPrefix("nfs://")
        }.map {
            URL(fileURLWithPath: Settings.expand($0), isDirectory: true).resolvingSymlinksInPath().path
                .lowercased() + "/"
        }
        guard !roots.contains(where: { url.resolvingSymlinksInPath().path.lowercased().hasPrefix($0) }) else {
            report("Save a recovery copy outside HOT, COLD and the mounted drive.", error: true)
            return
        }
        Task {
            do {
                try await Task.detached(priority: .userInitiated) {
                    try FileManager.default.copyItem(at: URL(fileURLWithPath: item.hotFile), to: url)
                }.value
                NSWorkspace.shared.activateFileViewerSelecting([url])
            } catch { report(error.localizedDescription, error: true) }
        }
    }
}

@MainActor final class AppDelegate: NSObject, NSApplicationDelegate {
    let model = VolumeManager()
    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.servicesProvider = self
        model.start()
        DesktopSession.ready { [weak self] url in
            guard let self else { return }
            self.reveal()
            if let url { self.model.openLink(url) }
        }
    }

    private func reveal() {
        model.reopenWindow?()
        model.current.showWindow()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        reveal()
        return false
    }
    func applicationShouldTerminate(_ sender: NSApplication) -> NSApplication.TerminateReply {
        model.shouldQuit()
    }
    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool { false }
}
