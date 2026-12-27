import SwiftUI

struct PreferencesShortcut: View {
    @ObservedObject var manager: VolumeManager
    @ObservedObject var updates: Updates

    var body: some View {
        Button {
            manager.preferences(updates.newer == nil ? .startup : .updates)
        } label: {
            HStack {
                Label(
                    updates.newer == nil ? "Settings" : "Update Available",
                    systemImage: updates.newer == nil ? "gearshape" : "arrow.down.circle.fill")
                Spacer()
            }
            .contentShape(Rectangle())
        }
        .buttonStyle(.plain).font(.system(size: 13, weight: .medium))
        .padding(.horizontal, 18).padding(.top, 14).padding(.bottom, 6)
    }
}

private struct StartupRow: View {
    @ObservedObject var drive: DriveModel
    @Binding var problem: String?
    var body: some View {
        Toggle(
            isOn: Binding(
                get: { drive.settings.startsAutomatically },
                set: { enabled in
                    do {
                        try drive.setMountOnStartup(enabled)
                        problem = nil
                    } catch { problem = error.localizedDescription }
                })
        ) {
            HStack {
                Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 24, height: 24)
                Text(drive.name).lineLimit(1).truncationMode(.middle)
                Spacer()
                if !drive.settings.supportsStartup {
                    Text("Requires manual NFS authorization").foregroundStyle(.secondary).font(.caption)
                } else {
                    Text(drive.settings.isNFS ? "NFS 4.1" : "Mounted folder").foregroundStyle(.secondary)
                }
            }
        }.disabled(!drive.settings.supportsStartup || drive.busy)
    }
}

struct AppPreferences: View {
    @ObservedObject var manager: VolumeManager
    @ObservedObject var login: LoginItem
    @ObservedObject var updates: Updates
    let first: PreferencePane
    @State private var selection: PreferencePane?
    @State private var issue: String?
    @State private var confirm = false
    @Environment(\.dismiss) private var dismiss

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(spacing: 12) {
                Image(nsImage: NSApp.applicationIconImage).resizable().frame(width: 48, height: 48)
                VStack(alignment: .leading, spacing: 1) {
                    Text("vsFS").font(.title2.bold())
                    Text("Version \(updates.version) (\(updates.build))").foregroundStyle(.secondary).font(
                        .callout)
                }
                Spacer()
                Picker(
                    "Settings",
                    selection: Binding(
                        get: { selection ?? first }, set: { selection = $0 }
                    )
                ) {
                    ForEach(PreferencePane.allCases) { Text($0.rawValue).tag($0) }
                }.labelsHidden().pickerStyle(.segmented).frame(width: 185)
                    .disabled(manager.installing)
            }
            Divider()
            Group {
                if (selection ?? first) == .startup { startup } else { updatePane }
            }
            .frame(maxWidth: .infinity, maxHeight: .infinity, alignment: .topLeading)
            Divider()
            HStack {
                if (selection ?? first) == .updates {
                    Button("Check for Updates") { updates.check() }.disabled(updates.action != nil)
                }
                Spacer()
                Button("Done") { dismiss() }.keyboardShortcut(.defaultAction).disabled(manager.installing)
            }
        }
        .padding(22).frame(width: 542, height: 472)
        .interactiveDismissDisabled(manager.installing)
        .onAppear { login.refresh() }
        .onChange(of: selection) { _, tab in
            if tab == .updates && updates.release == nil { updates.check() }
        }
        .onReceive(NotificationCenter.default.publisher(for: NSApplication.didBecomeActiveNotification)) {
            _ in
            login.refresh()
        }
        .alert("Install the update and restart vsFS?", isPresented: $confirm) {
            Button("Cancel", role: .cancel) {}
            Button("Install & Restart") { updates.install(manager) }
        } message: {
            Text(
                "vsFS will eject clean drives and reconnect them after restart. If a drive is busy or has unsynced files, installation will stop."
            )
        }
    }

    private var startup: some View {
        VStack(alignment: .leading, spacing: 12) {
            Toggle("Launch vsFS at login", isOn: Binding(get: { login.registered }, set: { login.set($0) }))
                .font(.headline)
            if login.status == .requiresApproval {
                HStack {
                    Text("macOS needs your approval.").foregroundStyle(.orange)
                    Button("Open Login Items") { login.openSettings() }
                }
            }
            if let problem = login.problem { Text(problem).font(.caption).foregroundStyle(.orange) }
            Divider().padding(.vertical, 2)
            Text("Mount when vsFS opens").font(.headline)
            Text(
                "Choose drives to mount automatically. vsFS waits up to five minutes for your local disk and mounted NAS folder."
            )
            .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(manager.volumes) { drive in StartupRow(drive: drive, problem: $issue) }
                }.padding(.vertical, 4)
            }
            if let issue { Text(issue).font(.callout).foregroundStyle(.orange) }
        }
    }

    private var updatePane: some View {
        VStack(alignment: .leading, spacing: 10) {
            Toggle("Check for updates on startup", isOn: $updates.automatic)
                .disabled(manager.installing)
            Text("Checks the VainSoft App Store up to once a day. You decide when to download and install.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            Divider()
            HStack {
                if updates.action == .checking || updates.action == .installing {
                    ProgressView().controlSize(.small)
                }
                Text(
                    updates.action == .checking
                        ? "Checking for updates…"
                        : updates.action == .installing ? "Preparing to restart…" : updates.summary
                )
                .font(.headline).fixedSize(horizontal: false, vertical: true)
            }
            if let error = updates.problem {
                Text(error).font(.callout).foregroundStyle(.orange).textSelection(.enabled)
                    .fixedSize(horizontal: false, vertical: true)
            }
            if let release = updates.release {
                ScrollView {
                    Text(
                        verbatim: release.release_notes.isEmpty ? "No release notes." : release.release_notes
                    )
                    .font(.callout).frame(maxWidth: .infinity, alignment: .leading)
                    .textSelection(.enabled)
                }
                if updates.action == .downloading {
                    HStack {
                        ProgressView(value: updates.progress)
                        Button("Cancel") { updates.cancel() }
                    }
                } else if let archive = updates.archive {
                    HStack {
                        Button("Show in Finder") {
                            NSWorkspace.shared.activateFileViewerSelecting([archive.url])
                        }
                        if updates.canInstall {
                            Button("Install & Restart…") { confirm = true }.buttonStyle(.borderedProminent)
                        } else {
                            Button("Verify Again") { updates.download(full: true) }
                        }
                    }.disabled(updates.action != nil)
                } else {
                    HStack {
                        if let patch = release.patch {
                            Button("Update · \(capacity(Int64(patch.size))) patch if available") {
                                updates.download(full: false)
                            }.buttonStyle(.borderedProminent)
                        }
                        Button("Full Download · \(capacity(Int64(release.size)))") {
                            updates.download(full: true)
                        }
                    }.disabled(updates.action != nil)
                }
            } else {
                Spacer()
            }
            if let checked = updates.lastChecked {
                Text("Last checked \(checked.formatted(date: .abbreviated, time: .shortened))")
                    .font(.caption).foregroundStyle(.secondary)
            }
        }
    }
}
