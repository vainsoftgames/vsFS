import AppKit
import SwiftUI

enum PreferencePane: String, Identifiable, CaseIterable {
    case startup = "Startup"
    case updates = "Updates"
    var id: Self { self }
}

@MainActor final class Updates: ObservableObject {
    enum Action { case checking, downloading, installing }
    let version = StoreUpdate.installed
    let build = Bundle.main.infoDictionary?["CFBundleVersion"] as? String ?? ""
    private let defaults: UserDefaults
    @Published var automatic: Bool {
        didSet {
            defaults.set(automatic, forKey: "CheckForUpdatesOnStartup")
            if !automatic && background { task?.cancel() }
        }
    }
    @Published private(set) var lastChecked: Date?
    @Published private(set) var newer: String?
    @Published private(set) var release: StoreUpdate?
    @Published private(set) var archive: StoreUpdate.Archive?
    @Published private(set) var action: Action?
    @Published private(set) var progress = 0.0
    @Published private(set) var canInstall = false
    @Published var problem: String?
    @Published var summary = "Check the VainSoft App Store for a new version."
    private var task: Task<Void, Never>?
    private var background = false

    init(defaults: UserDefaults = .standard) {
        self.defaults = defaults
        automatic = defaults.object(forKey: "CheckForUpdatesOnStartup") as? Bool ?? true
        if defaults.string(forKey: "CheckedVersion") == version {
            lastChecked = defaults.object(forKey: "LastUpdateCheck") as? Date
            newer = defaults.string(forKey: "NewerVersion")
        }
    }

    func due(now: Date = .now) -> Bool {
        guard automatic else { return false }
        guard defaults.string(forKey: "LastAttemptVersion") == version,
            let previous = defaults.object(forKey: "LastUpdateAttempt") as? Date
        else { return true }
        return now < previous || now.timeIntervalSince(previous) >= 86400
    }

    private func record(_ next: String?) {
        let date = Date()
        lastChecked = date
        newer = next
        defaults.set(version, forKey: "CheckedVersion")
        defaults.set(date, forKey: "LastUpdateCheck")
        defaults.set(next, forKey: "NewerVersion")
    }
    func check(onStartup: Bool = false) {
        guard action == nil && (!onStartup || due()) else { return }
        action = .checking
        defaults.set(Date(), forKey: "LastUpdateAttempt")
        defaults.set(version, forKey: "LastAttemptVersion")
        background = onStartup
        problem = nil
        task = Task {
            defer {
                action = nil
                task = nil
                background = false
            }
            do {
                let update = try await StoreUpdate.check(installed: version)
                try Task.checkCancellation()
                if update?.sha256 != release?.sha256 {
                    archive = nil
                    canInstall = false
                }
                release = update
                record(update?.version)
                summary = update.map { "vsFS \($0.version) is available." } ?? "vsFS is up to date."
            } catch {
                guard !Task.isCancelled else { return }
                if case StoreUpdate.Failure.unpublished = error {
                    release = nil
                    archive = nil
                    canInstall = false
                    record(nil)
                    summary = error.localizedDescription
                } else {
                    problem = error.localizedDescription
                }
            }
        }
    }
    func download(full: Bool) {
        guard action == nil, let release else { return }
        progress = 0
        problem = nil
        action = .downloading
        archive = nil
        canInstall = false
        task = Task {
            defer {
                action = nil
                task = nil
            }
            do {
                let saved = try await release.download(allowPatch: !full) { [self] done in
                    self.progress = Double(done) / Double(release.size)
                }
                try Task.checkCancellation()
                archive = saved
                let mode = try await Task.detached {
                    try StoreInstaller.preflight(
                        release, archive: saved.url, installed: StoreUpdate.installed)
                }.value
                try Task.checkCancellation()
                switch mode {
                case .automatic:
                    canInstall = true
                    summary = "Verified vsFS \(release.version). Ready to install."
                case .blocked: problem = StoreUpdate.Failure.blocked.localizedDescription
                case .location: problem = StoreUpdate.Failure.location.localizedDescription
                }
            } catch {
                if !Task.isCancelled { problem = error.localizedDescription }
            }
        }
    }
    func cancel() {
        if action != .installing { task?.cancel() }
    }
    func install(_ manager: VolumeManager) {
        guard action == nil, canInstall, let archive, let release else { return }
        problem = nil
        action = .installing
        Task {
            do { try await manager.install(release, archive: archive.url) } catch {
                action = nil
                problem = error.localizedDescription
            }
        }
    }
}
