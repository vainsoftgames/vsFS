import AppKit
import SwiftUI

private let warm = Color(red: 0.91, green: 0.39, blue: 0.12)
private let cool = Color(red: 0.12, green: 0.51, blue: 0.90)
private let hairline = Color.primary.opacity(0.10)

private struct Surface: ViewModifier {
    func body(content: Content) -> some View {
        content
            .background(
                Color(nsColor: .controlBackgroundColor).opacity(0.8),
                in: RoundedRectangle(cornerRadius: 15, style: .continuous)
            )
            .overlay(RoundedRectangle(cornerRadius: 15, style: .continuous).stroke(hairline, lineWidth: 1))
    }
}
private struct Location: View {
    var role: String
    var title: String
    var icon: String
    var color: Color
    var path: String
    var headline: String
    var caption: String
    var fraction: Double
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack(spacing: 9) {
                Image(systemName: icon)
                    .font(.system(size: 17, weight: .semibold))
                    .foregroundStyle(color)
                    .frame(width: 34, height: 34)
                    .background(color.opacity(0.12), in: RoundedRectangle(cornerRadius: 10))
                VStack(alignment: .leading, spacing: 1) {
                    Text(role).font(.system(size: 10, weight: .bold)).tracking(1.2).foregroundStyle(color)
                    Text(title).font(.system(size: 14, weight: .semibold))
                }
                Spacer()
            }
            Text(path).font(.callout).foregroundStyle(.secondary).lineLimit(1).truncationMode(.middle)
                .textSelection(.enabled).help(Settings.expand(path))
            GeometryReader { geo in
                ZStack(alignment: .leading) {
                    Capsule().fill(.primary.opacity(0.085))
                    Capsule().fill(color.gradient)
                        .frame(width: geo.size.width * max(0, min(1, fraction)))
                }
            }.frame(height: 6)
            HStack(spacing: 6) {
                Text(headline).fontWeight(.medium)
                Spacer(minLength: 2)
                Text(caption).foregroundStyle(.secondary)
            }.font(.system(size: 11.5)).monospacedDigit().lineLimit(1).minimumScaleFactor(0.8)
        }
        .padding(.horizontal, 17).padding(.vertical, 16)
        .frame(maxWidth: .infinity, alignment: .leading)
        .modifier(Surface())
    }
}
private struct Meter: View {
    var label: String
    var icon: String
    var value: Int64
    var help: String
    var body: some View {
        HStack(spacing: 8) {
            Image(systemName: icon).font(.system(size: 13, weight: .medium)).foregroundStyle(.secondary)
            Text(label).foregroundStyle(.secondary)
            Text(capacity(value)).monospacedDigit().fontWeight(.semibold)
        }.font(.callout).frame(maxWidth: .infinity).help(help)
    }
}
private struct PendingRow: View {
    let item: PendingItem
    let mounted, offline: Bool
    let syncing: Bool
    var progress: String {
        if !mounted { return "On next mount" }
        if item.incomplete == true { return "Incomplete save" }
        if offline { return "Saved on HOT" }
        if syncing { return "Syncing…" }
        if item.open == true { return "In use" }
        if let wait = item.wait, wait > 0 {
            return item.problem.isEmpty ? "Sync in \(wait)s" : "Retry in \(wait)s"
        }
        return "Queued"
    }
    let export: () -> Void
    var body: some View {
        HStack(spacing: 11) {
            Image(systemName: item.kind == "folder" ? "folder.fill" : "doc.fill")
                .foregroundStyle(item.kind == "folder" ? cool : .secondary).font(.title3)
                .frame(width: 24)
            VStack(alignment: .leading, spacing: 2) {
                Text(item.path).fontWeight(.medium).lineLimit(1).truncationMode(.middle)
                if !item.problem.isEmpty {
                    Text(item.problem).font(.caption).lineLimit(2).foregroundStyle(.orange).help(item.problem)
                }
            }
            Spacer()
            Text(progress).monospacedDigit()
                .foregroundStyle(item.kind == "edit" ? warm : cool)
                .font(.caption).fontWeight(.medium)
            Text(item.kind == "folder" ? "Folder" : capacity(item.size))
                .foregroundStyle(.secondary).monospacedDigit().frame(width: 76, alignment: .trailing)
            if item.kind != "folder" {
                Button(action: export) { Image(systemName: "square.and.arrow.up").frame(width: 25) }
                    .buttonStyle(.borderless).help("Save a local recovery copy")
                    .accessibilityLabel("Save a copy of \(item.path)")
            } else {
                Color.clear.frame(width: 25, height: 1)
            }
        }.padding(.horizontal, 16).padding(.vertical, 10)
    }
}

struct Dashboard: View {
    @ObservedObject var drive: DriveModel
    @ObservedObject var manager: VolumeManager
    @State private var showHeartbeat = false
    var data: Snapshot { drive.state }
    var config: Settings { drive.settings }
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            header
            HStack(spacing: 14) {
                Location(
                    role: "HOT", title: "Local cache", icon: "bolt.fill", color: warm,
                    path: config.hotPath,
                    headline:
                        "\(capacity(data.cacheBytes ?? 0)) of \(capacity(config.cacheMiB << 20)) cached",
                    caption: "\(capacity(data.hotFree ?? 0)) free",
                    fraction: Double(data.cacheBytes ?? 0) / Double(config.cacheMiB << 20)
                )
                .help("HOT holds disposable cache blocks and protected pending changes on local APFS.")
                coldCard
            }
            HStack(spacing: 0) {
                Meter(
                    label: "HOT reads", icon: "bolt.horizontal", value: data.hotRead ?? 0,
                    help: "Bytes served from local storage in this session. macOS also caches data in memory."
                )
                Divider().frame(height: 16)
                Meter(
                    label: "NAS reads", icon: "arrow.down.circle", value: data.coldRead ?? 0,
                    help:
                        "File data requested from COLD for reads, staging and refresh. macOS may serve some from memory."
                )
                Divider().frame(height: 16)
                Meter(
                    label: "Uploaded", icon: "arrow.up.circle", value: data.uploaded ?? 0,
                    help: "Payload bytes sent to NAS upload files during this mount.")
            }.padding(.vertical, 2)
            if config.paired != nil {
                HStack {
                    let linked = (data.peerConnections ?? 0) > 0
                    Label(
                        !drive.mounted
                            ? "Peer paired"
                            : drive.offline ? "Peer transfers paused"
                            : linked
                                ? "Peer connected"
                                : data.peerActive == true
                                    ? "Looking for paired device" : "Peer unavailable · using NAS",
                        systemImage: "network"
                    )
                    .foregroundStyle(linked ? Color.green : Color.secondary)
                    Spacer()
                    Text(
                        "\(capacity(data.peerRead ?? 0)) received   ·   \(capacity(data.peerServed ?? 0)) served"
                    )
                    .monospacedDigit()
                }.font(.callout)
            }
            if let summary = drive.replicaSummary {
                HStack {
                    Label(summary, systemImage: "server.rack")
                        .foregroundStyle(!drive.mounted ? Color.secondary
                            : (data.haOnline ?? 0) >= 2 && data.haOnline == data.haConfigured ? Color.green : Color.orange)
                    Spacer()
                    if drive.mounted {
                        Text("\(data.haApproved ?? 0) approved   ·   \(capacity(data.haRead ?? 0)) received")
                            .monospacedDigit()
                        if data.haNodes?.isEmpty == false {
                            Button("Heartbeat") { showHeartbeat = true }
                                .popover(isPresented: $showHeartbeat) { ReplicaHealthView(drive: drive) }
                        }
                    }
                }
                .font(.callout)
                .help("New files need two matching replicas and NAS access. A single server can provide a previously approved copy.")
            }
            if let count = data.unindexed, count > 0 {
                HStack {
                    Label(
                        "\(count) unindexed HOT items were preserved for recovery.",
                        systemImage: "exclamationmark.triangle.fill"
                    )
                    .foregroundStyle(.orange)
                    Spacer()
                    Button("Show Folder") {
                        NSWorkspace.shared.open(
                            URL(
                                fileURLWithPath: Settings.expand(config.hotPath) + "/.vsfs-mac/pending",
                                isDirectory: true))
                    }
                }.font(.callout)
            }
            queue
            footer
        }
        .padding(.top, 22).padding(.horizontal, 23).padding(.bottom, 17)
        .frame(minWidth: 724, minHeight: 566)
        .background(Color(nsColor: .windowBackgroundColor))
        .alert("Clear the local read cache?", isPresented: $drive.confirmEviction) {
            Button("Clear Cache") { drive.command("evict", .clearing) }
            Button("Cancel", role: .cancel) {}
        } message: {
            Text("Pending files and NAS originals stay in place. Future reads may fetch these blocks again.")
        }
    }

    @ViewBuilder var coldCard: some View {
        let vol = drive.volume
        let available = drive.coldReady
        let free = drive.offline ? (data.coldFree ?? 0) : (vol?.free ?? 0)
        let total = drive.offline ? (data.coldTotal ?? 0) : (vol?.total ?? 0)
        Location(
            role: "COLD", title: config.isNFS ? "NFS 4.1 library" : "NAS library",
            icon: "externaldrive.connected.to.line.below.fill", color: cool,
            path: config.coldPath,
            headline: drive.offline ? "NAS offline" : available
                ? "\(capacity(total-free)) of \(capacity(total)) used"
                : (config.isNFS ? "Connect on mount" : "Share unavailable"),
            caption: drive.offline ? "Last seen · \(capacity(free)) free" : available ? "\(capacity(free)) free" : (config.isNFS ? "NFS 4.1" : "Check Finder"),
            fraction: (available || drive.offline) && total > 0 ? Double(total - free) / Double(total) : 0
        )
        .help(
            config.isNFS
                ? "vsFS connects to this export over NFS 4.1 when you mount the volume."
                : "Connect COLD once to set up offline use. While offline, the drive shows the last known capacity.")
    }
    var header: some View {
        HStack(spacing: 13) {
            VStack(alignment: .leading, spacing: 4) {
                HStack(spacing: 10) {
                    Text(drive.name).font(.system(size: 24, weight: .bold)).lineLimit(1).truncationMode(
                        .middle)
                    HStack(spacing: 5) {
                        Circle().fill(drive.offline ? Color.orange : (drive.mounted ? Color.green : Color.secondary.opacity(0.6)))
                            .frame(width: 7, height: 7)
                        Text(drive.statusLabel)
                            .font(.system(size: 12, weight: .medium)).foregroundStyle(.secondary)
                    }
                }
                HStack(spacing: 7) {
                    Text(drive.path).font(.callout).foregroundStyle(.secondary).lineLimit(1)
                        .truncationMode(.middle).textSelection(.enabled).help(drive.path)
                    Button {
                        manager.copyLink(drive)
                    } label: {
                        Image(systemName: "link")
                    }
                    .buttonStyle(.plain).foregroundStyle(.secondary)
                    .accessibilityLabel("Copy vsFS Link")
                    .help("Copy " + ((try? DriveLink(name: drive.name).string) ?? "vsFS link"))
                }
            }
            Spacer(minLength: 6)
            if drive.mounted {
                Button {
                    manager.edit(drive)
                } label: {
                    Image(systemName: "slider.horizontal.3")
                }
                .controlSize(.large).disabled(drive.busy)
                .help("Adjust cache and sync settings").accessibilityLabel("Cache & Sync")
                Button("Open in Finder", systemImage: "folder") { drive.reveal() }
                    .buttonStyle(.borderedProminent).controlSize(.large)
                Button("Eject", systemImage: "eject.fill") { drive.unmount() }
                    .controlSize(.large).disabled(drive.busy)
            } else {
                Button("Storage…", systemImage: "slider.horizontal.3") { manager.edit(drive) }
                    .controlSize(.large).disabled(drive.busy)
                Button("Mount Drive", systemImage: "externaldrive.fill") { drive.mount() }
                    .buttonStyle(.borderedProminent).controlSize(.large).disabled(!drive.canMount)
                    .keyboardShortcut(.defaultAction)
            }
        }
    }
    var queue: some View {
        VStack(spacing: 0) {
            HStack(spacing: 8) {
                Text("Pending changes").font(.system(size: 14, weight: .semibold))
                if !data.changes.isEmpty {
                    Text("\(data.changes.count)").font(.caption).fontWeight(.semibold)
                        .padding(.horizontal, 6).padding(.vertical, 2)
                        .background(.primary.opacity(0.08), in: Capsule())
                    Text(capacity(data.pendingBytes ?? 0)).font(.caption).foregroundStyle(.secondary)
                }
                Spacer()
                if !drive.offline, let total = data.goal, total > 0, let progress = data.progress, let path = data.syncing,
                    !path.isEmpty
                {
                    ProgressView(value: Double(progress), total: Double(total))
                        .frame(width: 90).help(path)
                }
                Button("Sync Now", systemImage: "arrow.triangle.2.circlepath") { drive.sync() }
                    .disabled(!drive.mounted || drive.offline || drive.busy || data.changes.isEmpty)
            }
            .padding(.horizontal, 16).padding(.vertical, 12)
            Divider()
            if data.changes.isEmpty {
                VStack(spacing: 7) {
                    Image(systemName: drive.offline ? "externaldrive.badge.exclamationmark" : (drive.mounted ? "checkmark.circle" : "tray"))
                        .font(.system(size: 29, weight: .light)).foregroundStyle(.secondary)
                    Text(drive.offline ? "Working offline" : (drive.mounted ? "All changes synced" : "No pending changes")).font(
                        .system(size: 14, weight: .semibold))
                    Text(
                        drive.offline ? "Open cached files or save new work. Uncached data needs the NAS." : drive.mounted
                            ? "Newer files sync automatically after \(config.delay) idle \(config.delay == 1 ? "second" : "seconds")."
                            : "Mount the drive to browse your library in Finder."
                    )
                    .font(.callout).foregroundStyle(.secondary)
                    if drive.mounted, let path = data.lastPath, !path.isEmpty, let flow = data.lastSync {
                        Text("\(flow)  ·  \(path)").font(.caption).foregroundStyle(.secondary)
                            .lineLimit(1).truncationMode(.middle).help(path)
                    }
                }.frame(maxWidth: .infinity, maxHeight: .infinity)
            } else {
                ScrollView {
                    LazyVStack(spacing: 0) {
                        ForEach(data.changes) { item in
                            PendingRow(item: item, mounted: drive.mounted, offline: drive.offline, syncing: data.syncing == item.path)
                            { drive.export(item) }
                            Divider().padding(.leading, 50)
                        }
                    }
                }
            }
        }.frame(minHeight: 165, maxHeight: .infinity)
            .clipShape(RoundedRectangle(cornerRadius: 15)).modifier(Surface())
    }
    var footer: some View {
        HStack(spacing: 8) {
            if let operation = drive.operation {
                ProgressView().controlSize(.small)
                Text(operation.rawValue)
            } else if let notice = drive.notice {
                Image(systemName: notice.error ? "exclamationmark.triangle.fill" : "checkmark.circle.fill")
                    .foregroundStyle(notice.error ? Color.orange : Color.green)
                Text(notice.message).lineLimit(2).textSelection(.enabled).help(notice.message)
                Button {
                    drive.notice = nil
                } label: {
                    Image(systemName: "xmark.circle.fill")
                }
                .buttonStyle(.plain).accessibilityLabel("Dismiss message")
            } else if drive.offline {
                Image(systemName: "wifi.slash").foregroundStyle(.orange)
                Text(drive.offlineExplanation).lineLimit(2)
                if let target = drive.reconnectTarget {
                    Button("Reconnect…") { NSWorkspace.shared.open(target) }
                        .help("Connect to the saved SMB share in Finder")
                }
            } else if !drive.coldReady && !config.isNFS {
                Label(
                    data.canResumeOffline == true ? "You can mount with cached files while the NAS is offline." : "Connect the NAS in Finder before mounting.",
                    systemImage: "externaldrive.badge.exclamationmark")
            } else {
                Label("Auto sync · \(config.delay)s", systemImage: "arrow.triangle.2.circlepath")
                Text("•")
                Text(config.expirationDescription)
                Text("•")
                Text("\(capacity(config.reserveMiB << 20)) reserved")
            }
            Spacer(minLength: 2)
            Menu {
                Button("Copy vsFS Link") { manager.copyLink(drive) }
                Button("Copy Link to Item…") { manager.copyLink(drive, chooseItem: true) }
                    .disabled(!drive.mounted)
                Divider()
                Button("Check Storage") { drive.command("doctor", .checking) }.disabled(drive.busy)
                Button("Show Local Versions") {
                    let dir = Settings.expand(config.hotPath) + "/.vsfs-mac/versions"
                    if FileManager.default.fileExists(atPath: dir) {
                        NSWorkspace.shared.open(URL(fileURLWithPath: dir, isDirectory: true))
                    } else {
                        drive.report("No displaced HOT versions have been saved for this volume.")
                    }
                }
                Button("Clear Read Cache…") { drive.confirmEviction = true }
                    .disabled(!drive.mounted || drive.offline || drive.busy || data.cacheBytes == 0)
                Divider()
                Button(drive.mounted ? "Cache & Sync…" : "Storage Settings…") { manager.edit(drive) }
                    .disabled(drive.busy)
                if drive.id != Settings.defaultURL {
                    Button("Remove Volume…") { manager.removing = true }
                        .disabled(drive.mounted || drive.busy || drive.protectedData)
                }
                Button("Quit vsFS") { NSApp.terminate(nil) }
            } label: {
                Image(systemName: "ellipsis.circle").font(.system(size: 15))
            }
            .menuStyle(.borderlessButton).menuIndicator(.hidden).fixedSize()
            .help("Drive actions").accessibilityLabel("Drive actions")
        }
        .foregroundStyle(.secondary).font(.callout).frame(minHeight: 22)
    }
}
