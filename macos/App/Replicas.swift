import AppKit
import SwiftUI

struct ReplicaHealthView: View {
    @ObservedObject var drive: DriveModel

    private func lastSeen(_ age: Int64) -> String {
        switch age {
        case ..<0: return "No recent contact"
        case 0: return "Seen just now"
        case 1..<60: return "Seen \(age)s ago"
        case 60..<3600: return "Seen \(age / 60)m ago"
        case 3600..<86400: return "Seen \(age / 3600)h ago"
        default: return "Seen \(age / 86400)d ago"
        }
    }

    private func check(_ node: ReplicaNode) -> String {
        if node.state == "unavailable" { return "Unavailable" }
        if node.retrySeconds == 0 { return "Checking…" }
        return node.state == "online" ? "Next check in \(node.retrySeconds)s" : "Retry in \(node.retrySeconds)s"
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            Label("Replica heartbeat", systemImage: "waveform.path.ecg").font(.headline)
            ForEach(drive.state.haNodes ?? []) { node in
                Divider()
                HStack {
                    Circle().fill(node.state == "online" ? Color.green : node.state == "checking" ? .gray : .orange)
                        .frame(width: 8, height: 8).accessibilityHidden(true)
                    Text(node.address).font(.body.monospacedDigit()).textSelection(.enabled)
                    Spacer()
                    Text(node.state.capitalized).fontWeight(.medium)
                }
                HStack {
                    Text(lastSeen(node.lastSeenSeconds))
                    if node.failures > 0 { Text("·  \(node.failures) missed") }
                    Spacer()
                    Text(check(node))
                }
                .foregroundStyle(.secondary).font(.callout).monospacedDigit()
            }
            Divider()
            Text("Healthy servers check in every 15 seconds. Reads skip a server after a failed check or 30 seconds without confirmation.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        }
        .padding(18).frame(width: 386)
    }
}

extension Settings {
    static func validateReplicas(_ entries: [String], fixture: Bool, localID: String? = nil) throws {
        guard (2...4).contains(entries.count) else {
            throw SettingsError("Enter two to four replica servers, one per line.")
        }
        var servers = Set<String>()
        var pins = Set<String>()
        for (index, entry) in entries.enumerated() {
            let parts = entry.split(separator: "@", omittingEmptySubsequences: false)
            let host = parts[0].split(separator: ":", omittingEmptySubsequences: false)
            guard parts.count == 2, host.count == 2,
                let port = UInt16(host[1]), port >= 1024, String(port) == host[1],
                parts[1].utf8.count == 64,
                parts[1].utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) })
            else {
                throw SettingsError("Check line \(index + 1). Use IP:port@ID with a 64-character public ID.")
            }
            let ip = String(host[0])
            var address = in_addr()
            guard !ip.contains("\0"), inet_pton(AF_INET, ip, &address) == 1 else {
                throw SettingsError("Enter a valid IPv4 address on line \(index + 1).")
            }
            let n = UInt32(bigEndian: address.s_addr)
            let isLAN = n >> 24 == 10 || n >> 20 == 0xac1 || n >> 16 == 0xc0a8
            guard (fixture ? n >> 24 == 127 : isLAN) else {
                throw SettingsError("Check the private network address on line \(index + 1).")
            }
            let pin = String(parts[1])
            guard localID != pin, pins.insert(pin).inserted,
                servers.insert(fixture ? String(parts[0]) : ip).inserted
            else { throw SettingsError("Each server needs a separate address and its own public ID.") }
        }
    }
}

struct ReplicasSheet: View {
    @ObservedObject var form: VolumeEditor
    @Environment(\.dismiss) private var dismiss
    @State private var local = ""
    @State private var entries = ""
    @State private var copied = false
    @State private var issue: String?
    private var candidates: [String] {
        entries.components(separatedBy: .newlines)
            .map { $0.trimmingCharacters(in: .whitespaces).lowercased() }
            .filter { !$0.isEmpty }
    }
    private var invalid: String? {
        do {
            try Settings.validateReplicas(candidates,
                fixture: form.existing?.settings.allowLocalCold == true, localID: local)
            return nil
        } catch { return error.localizedDescription }
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 15) {
            Label("HA replicas", systemImage: "server.rack").font(.title2.bold())
            Text("If SMB goes offline, open selected files from your Ubuntu servers. Edits stay on this Mac until the NAS reconnects.")
                .fixedSize(horizontal: false, vertical: true)
            Text("1. Add this Mac’s public ID to each server’s client list.").font(.headline)
            if let issue {
                Text(issue).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
            } else if local.isEmpty {
                ProgressView().controlSize(.small)
            } else {
                HStack {
                    Text(local).font(.system(.caption, design: .monospaced)).textSelection(.enabled)
                        .frame(maxWidth: .infinity, alignment: .leading)
                    Button(copied ? "Copied" : "Copy ID") {
                        NSPasteboard.general.clearContents()
                        copied = NSPasteboard.general.setString(local, forType: .string)
                    }
                }.padding(10).background(.quaternary, in: RoundedRectangle(cornerRadius: 8))
            }
            VStack(alignment: .leading, spacing: 7) {
                Text("2. Enter two to four trusted servers, one per line.").font(.headline)
                Text("Use IP:port@ID, for example 192.168.1.20:9481@ followed by the server’s public ID.")
                    .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
                TextEditor(text: $entries).font(.system(size: 11, design: .monospaced))
                    .autocorrectionDisabled().padding(5).frame(height: 94)
                    .overlay(RoundedRectangle(cornerRadius: 6).stroke(.quaternary))
                    .accessibilityLabel("Replica server addresses and public IDs")
                if !candidates.isEmpty, let invalid {
                    Text(invalid).foregroundStyle(.orange).font(.callout)
                }
            }
            Text("Mount while SMB is connected. vsFS checks access to each file and waits for two matching copies before allowing offline reads.")
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            HStack {
                if form.replicas != nil {
                    Button("Remove Replicas", role: .destructive) {
                        form.replicas = nil
                        dismiss()
                    }
                }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Use Replicas") {
                    form.replicas = candidates.sorted()
                    dismiss()
                }.disabled(local.isEmpty || invalid != nil).buttonStyle(.borderedProminent)
            }
        }
        .padding(24).frame(width: 635)
        .task {
            entries = (form.replicas ?? []).joined(separator: "\n")
            do {
                let profile = try form.settings()
                local = try await Task.detached { try profile.publicID() }.value
            } catch { issue = error.localizedDescription }
        }
    }
}
