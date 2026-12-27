import AppKit
import SwiftUI

struct PairingSheet: View {
    @ObservedObject var form: VolumeEditor
    @Environment(\.dismiss) private var dismiss
    @State private var local = ""
    @State private var other = ""
    @State private var error: String?
    @State private var copied = false

    private var candidate: String {
        other.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
    }
    private var valid: Bool {
        !local.isEmpty && candidate != local && candidate.utf8.count == 64
            && candidate.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Label("Pair a cache over Bonjour", systemImage: "network").font(.title2.bold())
            Text(
                "Pair only a device you trust with this entire SMB library. Both devices can serve cached reads. Pending changes stay private."
            )
            .fixedSize(horizontal: false, vertical: true)
            VStack(alignment: .leading, spacing: 7) {
                Text("1. Enter this Mac’s public ID on the other device.").font(.headline)
                if let error {
                    Text(error).foregroundStyle(.orange).fixedSize(horizontal: false, vertical: true)
                } else if local.isEmpty {
                    ProgressView().controlSize(.small)
                } else {
                    HStack {
                        Text(local).font(.system(.caption, design: .monospaced))
                            .textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                            .frame(maxWidth: .infinity, alignment: .leading)
                        Button(copied ? "Copied" : "Copy ID") {
                            NSPasteboard.general.clearContents()
                            copied = NSPasteboard.general.setString(local, forType: .string)
                        }
                    }
                    .padding(10).background(.quaternary, in: RoundedRectangle(cornerRadius: 8))
                }
            }
            VStack(alignment: .leading, spacing: 7) {
                Text("2. Paste the other device’s public ID here.").font(.headline)
                TextField("64 hexadecimal characters", text: $other).textFieldStyle(.roundedBorder)
                    .font(.system(.callout, design: .monospaced))
                if !candidate.isEmpty && !valid && !local.isEmpty {
                    Text(candidate == local ? "This is your own ID." : "Check the other device’s ID.")
                        .font(.callout).foregroundStyle(.orange)
                }
                Text(
                    "Save and mount both volumes to connect. If the peer is slower or unavailable, vsFS uses the NAS."
                )
                .font(.callout).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
            }
            HStack {
                if form.peerID != nil {
                    Button("Remove Pairing", role: .destructive) {
                        form.peerID = nil
                        dismiss()
                    }
                }
                Spacer()
                Button("Cancel") { dismiss() }.keyboardShortcut(.cancelAction)
                Button("Use This Device") {
                    form.peerID = candidate
                    dismiss()
                }.disabled(!valid).buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
            }
        }
        .padding(24).frame(width: 490)
        .task {
            other = form.peerID ?? ""
            do {
                let profile = try form.settings()
                local = try await Task.detached { try profile.publicID() }.value
            } catch {
                self.error = error.localizedDescription
            }
        }
    }
}
