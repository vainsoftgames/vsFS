import AppKit
import SwiftUI

extension VolumeManager {
    private func volume(for link: DriveLink) throws -> DriveModel {
        let candidates = volumes.filter {
            link.matches($0.settings) && FileManager.default.fileExists(atPath: $0.id.path)
        }
        guard candidates.count == 1, let drive = candidates.first,
            let current = try? Settings.load(drive.id, defaults: false),
            current.hotPath == drive.settings.hotPath, current.coldPath == drive.settings.coldPath,
            current.mountPath == drive.settings.mountPath
        else {
            throw SettingsError("No unique saved vsFS volume matches “\(link.name)”.")
        }
        return drive
    }

    func openLink(_ url: URL) {
        guard !installing && !quitting else { return }
        do {
            let link = try DriveLink(parsing: url.absoluteString)
            let drive = try volume(for: link)
            guard requestedLink == nil, editor == nil, pane == nil else {
                throw SettingsError("Close the current dialog, then open the vsFS link again.")
            }
            selected = drive.id
            if !drive.mounted && !drive.serving {
                // A link itself cannot connect a server or approve an NFS prompt.
                drive.showWindow()
                requestedLink = link
            } else {
                reveal(link, drive)
            }
        } catch {
            current.showWindow()
            current.report(error.localizedDescription, error: true)
        }
    }

    func mountAndReveal(_ link: DriveLink) {
        guard !installing && !quitting else { return }
        do {
            let drive = try volume(for: link)
            if drive.canMount { drive.mount() }
            reveal(link, drive)
        } catch { current.report(error.localizedDescription, error: true) }
    }

    private func reveal(_ link: DriveLink, _ drive: DriveModel) {
        let config = drive.settings
        Task {
            for _ in 0..<300 {
                if drive.mounted || !drive.serving { break }
                try? await Task.sleep(for: .milliseconds(100))
            }
            do {
                if !drive.mounted && drive.notice?.error == true { return }
                let item = try await Task.detached(priority: .userInitiated) { try link.resolve(config) }
                    .value
                guard !installing && !quitting && drive.mounted && drive.settings == config else { return }
                // Never pass a file or a package to the default application.
                if item.directory && !NSWorkspace.shared.isFilePackage(atPath: item.url.path) {
                    if NSWorkspace.shared.selectFile(nil, inFileViewerRootedAtPath: item.url.path) { return }
                }
                NSWorkspace.shared.activateFileViewerSelecting([item.url])
            } catch {
                drive.showWindow()
                drive.report(error.localizedDescription, error: true)
            }
        }
    }

    func copyLink(_ drive: DriveModel, chooseItem: Bool = false) {
        do {
            let link = try DriveLink(name: drive.name)
            guard try volume(for: link).id == drive.id else { throw DriveLink.invalid }
            if chooseItem {
                guard drive.mounted else { throw SettingsError("Mount this drive to choose an item.") }
                let picker = NSOpenPanel()
                picker.directoryURL = URL(fileURLWithPath: drive.path, isDirectory: true)
                picker.canChooseDirectories = true
                picker.canChooseFiles = true
                picker.allowsMultipleSelection = false
                picker.prompt = "Copy Link"
                picker.message = "Choose a file or folder on \(drive.name)."
                guard picker.runModal() == .OK, let file = picker.url else { return }
                let item = try DriveLink(settings: drive.settings, root: drive.path, file: file)
                try copy([item.string])
            } else {
                try copy([link.string])
            }
            drive.report("vsFS link copied.")
        } catch { drive.report(error.localizedDescription, error: true) }
    }

    func copySelection(_ selection: [URL]) throws {
        guard !selection.isEmpty && selection.count <= 256 && !installing else { throw DriveLink.invalid }
        let links = try selection.map { file -> String in
            let matching = volumes.compactMap { drive -> DriveLink? in
                guard drive.mounted else { return nil }
                return try? DriveLink(settings: drive.settings, root: drive.path, file: file)
            }
            guard matching.count == 1, let link = matching.first else {
                throw SettingsError("Select files or folders on a mounted vsFS drive.")
            }
            return link.string
        }
        try copy(links)
    }

    private func copy(_ strings: [String]) throws {
        let board = NSPasteboard.general
        board.clearContents()
        guard board.setString(strings.joined(separator: "\n"), forType: .string) else {
            throw SettingsError("Couldn’t copy the vsFS link.")
        }
    }
}

extension AppDelegate {
    func application(_ application: NSApplication, open urls: [URL]) {
        guard let url = urls.first else { return }
        model.openLink(url)
    }

    @objc func copyVSFSLink(
        _ pasteboard: NSPasteboard, userData: String?,
        error: AutoreleasingUnsafeMutablePointer<NSString?>
    ) {
        let files =
            pasteboard.readObjects(
                forClasses: [NSURL.self],
                options: [.urlReadingFileURLsOnly: true]) as? [URL] ?? []
        do { try model.copySelection(files) } catch let problem {
            error.pointee = problem.localizedDescription as NSString
        }
    }
}
