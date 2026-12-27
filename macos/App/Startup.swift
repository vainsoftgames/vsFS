import Foundation
import ServiceManagement
import SwiftUI

// Keep login registration, automatic mounts and update checks independent.
// Login Items in System Settings remains the source of truth.
@MainActor final class LoginItem: ObservableObject {
    @Published private(set) var status = SMAppService.mainApp.status
    @Published var problem: String?
    var registered: Bool { status == .enabled || status == .requiresApproval }
    func refresh() { status = SMAppService.mainApp.status }
    func set(_ enabled: Bool) {
        refresh()
        guard enabled != registered else { return }
        problem = nil
        do {
            if enabled { try SMAppService.mainApp.register() } else { try SMAppService.mainApp.unregister() }
        } catch { problem = error.localizedDescription }
        refresh()
    }
    func openSettings() { SMAppService.openSystemSettingsLoginItems() }
}

struct StartupPlan {
    enum Step { case wait, mount, expired, finished }
    private(set) var deadline: Date?

    mutating func schedule(_ config: Settings, restoring: Bool = false, now: Date = .now) {
        deadline =
            config.supportsStartup && (config.startsAutomatically || restoring)
            ? now.addingTimeInterval(300) : nil
    }
    mutating func cancel() { deadline = nil }
    mutating func advance(connected: Bool, ready: Bool, now: Date = .now) -> Step {
        guard let until = deadline else { return .finished }
        if connected {
            cancel()
            return .finished
        }
        if now >= until {
            cancel()
            return .expired
        }
        guard ready else { return .wait }
        cancel()
        return .mount
    }
    static func storageReady(_ settings: Settings, knownOffline: Bool = false) -> Bool {
        for path in [settings.hotPath, settings.mountPath].map(Settings.expand)
        where path.hasPrefix("/Volumes/") {
            let components = path.split(separator: "/")
            guard components.count > 1 else { return false }
            let disk = URL(fileURLWithPath: "/Volumes/" + components[1], isDirectory: true)
            let info = try? disk.resourceValues(forKeys: [.isVolumeKey, .volumeIsLocalKey])
            guard info?.isVolume == true, info?.volumeIsLocal == true else { return false }
        }
        if settings.isNFS || knownOffline { return true }
        guard let volume = try? StorageVolume.read(settings.coldPath) else { return false }
        return settings.allowLocalCold || !volume.local
    }
}
