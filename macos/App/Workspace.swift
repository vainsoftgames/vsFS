import SwiftUI

struct VSFSApp: App {
    @NSApplicationDelegateAdaptor(AppDelegate.self) var app
    private var manager: VolumeManager { app.model }
    var body: some Scene {
        Window("vsFS", id: "drive") {
            VolumeWindow(manager: manager)
                .onAppear { manager.start() }
        }
        .defaultSize(width: 992, height: 614)
        .windowResizability(.contentMinSize)
        .windowStyle(.hiddenTitleBar)
        .commands {
            CommandGroup(after: .appInfo) {
                Button("Updates…") { manager.preferences(.updates) }
                Button("Startup…") { manager.preferences(.startup) }
            }
            CommandGroup(after: .pasteboard) {
                Button("Copy vsFS Link") { manager.copyLink(manager.current) }
                Button("Copy Link to Item…") { manager.copyLink(manager.current, chooseItem: true) }
            }
            CommandGroup(replacing: .newItem) {
                Button("New Volume…") {
                    manager.current.showWindow()
                    manager.edit()
                }
                .keyboardShortcut("n")
            }
            CommandGroup(replacing: .appSettings) {
                Button("Volume Settings…") {
                    manager.current.showWindow()
                    manager.edit(manager.current)
                }
                .keyboardShortcut(",")
            }
        }
        MenuBarExtra("vsFS", systemImage: "square.stack.3d.up.fill") { Tray(manager: manager) }
    }
}
struct VolumeWindow: View {
    @Environment(\.openWindow) private var openWindow
    @ObservedObject var manager: VolumeManager
    var body: some View {
        HStack(spacing: 0) {
            VStack(alignment: .leading, spacing: 0) {
                HStack(spacing: 6) {
                    Image(nsImage: NSApplication.shared.applicationIconImage).resizable().frame(
                        width: 44, height: 44)
                    Text("vsFS").font(.system(size: 20, weight: .bold))
                }.padding(.horizontal, 12).padding(.top, 30).padding(.bottom, 18)
                Text("Volumes").font(.system(size: 12, weight: .semibold)).foregroundStyle(.secondary)
                    .padding(.horizontal, 19).padding(.bottom, 4)
                List(selection: $manager.selected) {
                    ForEach(manager.volumes) { model in
                        VolumeLabel(drive: model).tag(model.id)
                    }
                }.listStyle(.sidebar).scrollContentBackground(.hidden)
                Divider()
                PreferencesShortcut(manager: manager, updates: manager.updates)
                Button {
                    manager.edit()
                } label: {
                    Label("New Volume", systemImage: "plus.circle")
                        .font(.system(size: 13, weight: .medium)).frame(
                            maxWidth: .infinity, alignment: .leading
                        )
                        .contentShape(Rectangle())
                }.buttonStyle(.plain).padding(.horizontal, 18).padding(.top, 6).padding(.bottom, 15)
            }.frame(width: 194).background(.thinMaterial)
            Divider()
            Dashboard(drive: manager.current, manager: manager).id(manager.selected)
        }
        .onAppear {
            let open = openWindow
            manager.reopenWindow = { open(id: "drive") }
        }
        .disabled(manager.installing)
        .sheet(item: $manager.pane) { first in
            AppPreferences(manager: manager, login: manager.login, updates: manager.updates, first: first)
        }
        .sheet(item: $manager.editor) { form in StorageSettings(manager: manager, form: form) }
        .alert(
            "Mount this vsFS drive?",
            isPresented: Binding(
                get: { manager.requestedLink != nil }, set: { if !$0 { manager.requestedLink = nil } }),
            presenting: manager.requestedLink
        ) { link in
            Button("Mount & Show in Finder") { manager.mountAndReveal(link) }
            Button("Cancel", role: .cancel) {}
        } message: { link in
            Text("This link points to the saved drive “\(link.name)”. Files will be selected in Finder.")
        }
        .alert("Remove this volume from vsFS?", isPresented: $manager.removing) {
            Button("Remove Volume", role: .destructive) { manager.archive(manager.current) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Only the saved configuration will be archived. HOT and COLD files stay in place.")
        }
    }
}
struct VolumeLabel: View {
    @ObservedObject var drive: DriveModel
    var body: some View {
        HStack(spacing: 8) {
            Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 25, height: 25)
                .saturation(drive.mounted ? 1 : 0.25).opacity(drive.mounted ? 1 : 0.7)
            VStack(alignment: .leading, spacing: 2) {
                Text(drive.name).fontWeight(.medium).lineLimit(1).truncationMode(.middle)
                Text(
                    drive.startup.deadline != nil
                        ? "Waiting for storage" : (drive.offline ? "Offline" : (drive.settings.isNFS ? "NFS 4.1" : "Mounted folder"))
                ).font(.caption).foregroundStyle(
                    .secondary)
            }
            Spacer(minLength: 1)
            if drive.busy {
                ProgressView().controlSize(.mini)
            } else if drive.mounted {
                Circle().fill(drive.offline ? Color.orange : Color.green).frame(width: 7, height: 7)
            }
        }.padding(.vertical, 6).help(drive.settings.coldPath)
    }
}
struct Tray: View {
    @ObservedObject var manager: VolumeManager
    @Environment(\.openWindow) var openWindow
    func show() {
        openWindow(id: "drive")
        NSApp.activate(ignoringOtherApps: true)
    }
    var body: some View {
        Button("Show vsFS") { show() }
        Button("New Volume…") {
            show()
            manager.edit()
        }
        Divider()
        ForEach(manager.volumes) { drive in
            TrayVolume(drive: drive) {
                manager.selected = drive.id
                show()
            }
        }
        Divider()
        Button("Updates…") {
            show()
            manager.preferences(.updates)
        }
        Button("Startup…") {
            show()
            manager.preferences(.startup)
        }
        Divider()
        Button("Quit vsFS") { NSApp.terminate(nil) }.keyboardShortcut("q")
    }
}
struct TrayVolume: View {
    @ObservedObject var drive: DriveModel
    let show: () -> Void
    var body: some View {
        Menu {
            Text(drive.operation?.rawValue ?? drive.statusLabel)
            if !drive.state.changes.isEmpty {
                Text("\(drive.state.changes.count) pending • \(capacity(drive.state.pendingBytes ?? 0))")
            }
            Divider()
            Button("Show Volume") { show() }
            if drive.mounted {
                Text(drive.offline ? "Sync paused until reconnect" : "Automatic sync after \(drive.settings.delay)s idle")
                if let summary = drive.replicaSummary { Text(summary) }
                Button("Open in Finder") { drive.reveal() }
                Button("Sync Now") {
                    drive.sync()
                }.disabled(drive.offline || drive.busy || drive.state.changes.isEmpty)
                Button("Eject Drive") { drive.unmount() }.disabled(drive.busy)
            } else {
                Button("Mount Drive") {
                    show()
                    drive.mount()
                }.disabled(!drive.canMount)
            }
        } label: {
            Label(drive.name, systemImage: drive.mounted ? "externaldrive.fill" : "externaldrive")
        }
    }
}
