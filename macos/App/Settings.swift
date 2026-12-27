import AppKit
import SwiftUI

struct StorageSettings: View {
    @ObservedObject var manager: VolumeManager
    @ObservedObject var form: VolumeEditor
    @State private var pairing = false
    @State private var managingHA = false
    var creating: Bool { form.existing == nil }
    var body: some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                Text(form.cacheOnly ? "Cache & sync" : (creating ? "New volume" : "Volume settings")).font(
                    .title2
                ).bold()
                Spacer()
                if form.checking || form.finding { ProgressView().controlSize(.small) }
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    if form.cacheOnly {
                        VStack(alignment: .leading, spacing: 6) {
                            Label(form.name, systemImage: "externaldrive.fill").font(.headline)
                            Text(Settings.expand(form.hot)).foregroundStyle(.secondary).textSelection(
                                .enabled)
                            Text("Eject the volume to change its name or storage folders.").font(.callout)
                        }
                    } else {
                        locations
                    }
                    Divider()
                    limits
                    if form.source == .folder {
                        HStack {
                            Label("Peer cache", systemImage: "network").font(.headline)
                            Text(form.peerID == nil ? "Off" : "Paired").foregroundStyle(.secondary)
                            Spacer()
                            if form.cacheOnly {
                                Text("Eject to change the paired device.").font(.caption).foregroundStyle(
                                    .secondary)
                            } else {
                                Button(form.peerID == nil ? "Pair Device…" : "Manage Pairing…") {
                                    pairing = true
                                }
                                .disabled(
                                    form.checking || form.finding || form.folder.isEmpty || form.hot.isEmpty)
                            }
                        }
                        HStack {
                            Label("HA replicas", systemImage: "server.rack").font(.headline)
                            Text(form.replicas.map { "\($0.count) servers" } ?? "Off")
                                .foregroundStyle(.secondary)
                            Spacer()
                            if form.cacheOnly {
                                Text("Eject to change replica servers.").font(.caption).foregroundStyle(.secondary)
                            } else {
                                Button(form.replicas == nil ? "Add Replicas…" : "Manage Replicas…") {
                                    managingHA = true
                                }
                                .disabled(form.checking || form.finding || form.folder.isEmpty || form.hot.isEmpty)
                            }
                        }
                    }
                    HStack {
                        let manual = form.source == .nfs && form.reservedPort
                        Toggle("Mount when vsFS opens", isOn: $form.mountOnStartup)
                            .disabled(manual)
                            .onChange(of: manual) { _, blocked in if blocked { form.mountOnStartup = false } }
                        Spacer()
                        if manual {
                            Text("Reserved-port NFS needs a manual mount.").font(.caption).foregroundStyle(
                                .secondary)
                        }
                    }
                    if let issue = form.issue {
                        Label(issue, systemImage: "exclamationmark.triangle.fill")
                            .font(.callout).foregroundStyle(.orange).fixedSize(
                                horizontal: false, vertical: true)
                    } else if let checked = form.checked {
                        Label(checked, systemImage: "checkmark.circle.fill").foregroundStyle(.green).font(
                            .callout)
                    }
                }.frame(maxWidth: .infinity, alignment: .leading).padding(.horizontal, 3).padding(
                    .vertical, 4)
            }
            .scrollBounceBehavior(.basedOnSize)
            .frame(height: form.cacheOnly ? 320 : (form.source == .folder ? 472 : 482))
            HStack {
                if !form.cacheOnly {
                    Button("Check Storage") { form.check() }
                        .help("Check COLD access, test the HOT folder and validate the mount location.")
                        .disabled(form.finding || form.checking)
                }
                Spacer()
                Button("Cancel") { manager.editor = nil }.keyboardShortcut(.cancelAction)
                if form.cacheOnly {
                    Button("Apply") { save(false) }.buttonStyle(.borderedProminent).keyboardShortcut(
                        .defaultAction)
                } else {
                    Button(creating ? "Save Only" : "Save") { save(false) }.disabled(
                        form.checking || form.finding)
                    Button(creating ? "Create & Mount" : "Save & Mount") { save(true) }
                        .buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
                        .disabled(form.checking || form.finding)
                }
            }
        }.textFieldStyle(.roundedBorder).padding(23).frame(width: 586)
            .sheet(isPresented: $pairing) { PairingSheet(form: form) }
            .sheet(isPresented: $managingHA) { ReplicasSheet(form: form) }
            .onChange(of: [form.hot, form.folder, form.source == .folder ? "folder" : "nfs"]) { _, _ in
                if !form.cacheOnly {
                    form.peerID = nil
                    form.replicas = nil
                }
            }
            .onChange(of: [
                form.name, form.mountParent, form.hot, form.folder, form.address, form.exportPath,
                form.cache, form.reserve, form.count, form.unit.label, form.delay,
            ]) { _, _ in
                form.checked = nil
                form.issue = nil
            }
    }
    @ViewBuilder var locations: some View {
        Grid(alignment: .leading, horizontalSpacing: 14, verticalSpacing: 10) {
            GridRow {
                Text("Volume name").fontWeight(.medium)
                TextField("Media Library", text: $form.name)
                    .onChange(of: form.name) { old, new in
                        if creating && form.hot == "~/Library/Application Support/vsFS/HOT-" + old {
                            form.hot = form.automaticHot
                        }
                    }
                    .gridCellColumns(2)
            }
            GridRow {
                Text("Mount in")
                TextField("Local parent folder", text: $form.mountParent)
                chooser("Choose a local parent folder", $form.mountParent)
            }
        }
        Text(Settings.expand(form.mountPath)).lineLimit(1).truncationMode(.middle)
            .font(.callout).foregroundStyle(.secondary)
        Divider()
        VStack(alignment: .leading, spacing: 6) {
            Label("HOT  ·  Local NVMe", systemImage: "bolt.fill").font(.headline)
            HStack {
                TextField("Dedicated APFS folder", text: $form.hot)
                chooser("Choose a private HOT folder", $form.hot)
            }
            Text("Use a dedicated folder for each volume. Unsynced saves are protected from expiry.")
                .font(.caption).foregroundStyle(.secondary)
        }
        Divider()
        VStack(alignment: .leading, spacing: 9) {
            HStack {
                Label("COLD  ·  NAS library", systemImage: "externaldrive.connected.to.line.below.fill").font(
                    .headline)
                Spacer()
                Picker("Source", selection: $form.source) {
                    Text("Mounted folder").tag(VolumeEditor.Source.folder)
                    Text("NFS 4.1").tag(VolumeEditor.Source.nfs)
                }.labelsHidden().pickerStyle(.segmented).frame(width: 236)
                    .onChange(of: form.source) { _, _ in
                        form.issue = nil
                        form.checked = nil
                    }
            }
            if form.source == .folder {
                HStack {
                    TextField("/Volumes/NAS/Library", text: $form.folder)
                    chooser("Choose a mounted NAS folder", $form.folder, create: false)
                }
            } else {
                nfsFields
            }
        }
    }
    @ViewBuilder var limits: some View {
        HStack(alignment: .top, spacing: 18) {
            size("Cache limit", $form.cache)
            size("Keep free", $form.reserve)
            VStack(alignment: .leading, spacing: 5) {
                Text("Expire idle HOT blocks").font(.headline)
                HStack(spacing: 6) {
                    if form.unit.rawValue > 0 {
                        TextField("30", text: $form.count).monospacedDigit().frame(width: 68)
                    }
                    Picker("Expiration", selection: $form.unit) {
                        ForEach(VolumeEditor.Unit.allCases) { u in Text(u.label).tag(u) }
                    }.labelsHidden().frame(minWidth: 102)
                }
            }.frame(width: 194, alignment: .leading)
        }
        Text(
            "Only clean blocks expire. Space pressure can remove them sooner. Unpublished files are protected."
        )
        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
        Divider()
        HStack(spacing: 8) {
            Label("Auto sync after", systemImage: "arrow.triangle.2.circlepath").font(.headline)
            TextField("15", text: $form.delay).monospacedDigit().frame(width: 62)
                .accessibilityLabel("Idle seconds before syncing")
            Text("idle seconds")
        }
        Text(
            "The newer file wins in either direction. vsFS keeps a verified copy before replacing a version."
        )
        .font(.caption).foregroundStyle(.secondary).fixedSize(horizontal: false, vertical: true)
    }
    @ViewBuilder var nfsFields: some View {
        HStack {
            Text("Server IP").frame(width: 78, alignment: .leading)
            TextField("192.168.1.102", text: $form.address)
                .onChange(of: form.address) { _, _ in
                    form.lookup = nil
                    form.checked = nil
                }
                .onSubmit { if !form.finding { form.discover() } }
            Button(form.finding ? "Finding…" : "Find Shares") { form.discover() }
                .disabled(form.finding || form.address.isEmpty)
        }
        if let shares = form.lookup?.shares, !shares.isEmpty {
            HStack(alignment: .center) {
                Text("Shares (\(shares.count))").frame(width: 78, alignment: .leading)
                Menu {
                    ForEach(
                        shares.sorted(by: { a, b in
                            if a.clientListed == b.clientListed {
                                return a.path.localizedStandardCompare(b.path) == .orderedAscending
                            }
                            return a.clientListed == true || b.clientListed == false
                        })
                    ) { share in
                        Button {
                            form.exportPath = share.path
                            form.issue = nil
                        } label: {
                            Label(
                                share.path + "  ·  " + share.hint,
                                systemImage: share.clientListed == false
                                    ? "lock" : (share.visible ? "folder" : "externaldrive"))
                        }
                    }
                } label: {
                    Text(
                        shares.first(where: {
                            form.exportPath == $0.path || form.exportPath.hasPrefix($0.path + "/")
                        })?.path ?? "Choose a share")
                }.menuStyle(.button).frame(maxWidth: .infinity)
            }
        }
        HStack {
            Text("Export path").frame(width: 78, alignment: .leading)
            TextField("/share/optional/subfolder", text: $form.exportPath)
        }
        HStack(spacing: 6) {
            Toggle("Reserved client port", isOn: $form.reservedPort)
                .disabled(form.finding || form.checking)
                .onChange(of: form.reservedPort) { _, _ in
                    form.checked = nil
                    form.issue = nil
                }
            Text("Requires Mac authorization").font(.caption).foregroundStyle(.secondary)
            Spacer()
            if let client = form.lookup?.client, !client.isEmpty {
                Text("This Mac  ·  " + client).font(.caption).foregroundStyle(.secondary)
            }
        }
        if let found = form.lookup, !found.message.isEmpty && !form.reservedPort {
            Text(found.message).font(.caption).foregroundStyle(.orange).fixedSize(
                horizontal: false, vertical: true)
        } else if let found = form.lookup, !found.ok {
            Text(found.message).font(.caption).foregroundStyle(.orange).fixedSize(
                horizontal: false, vertical: true)
        } else {
            Text("You can add a subfolder to the 4.1 export path. Check Storage verifies access.")
                .font(.caption).foregroundStyle(.secondary)
        }
    }
    func size(_ label: String, _ value: Binding<String>) -> some View {
        VStack(alignment: .leading, spacing: 5) {
            Text(label).font(.headline)
            HStack(spacing: 5) {
                TextField(label, text: value).monospacedDigit().frame(minWidth: 60)
                Text("MiB").foregroundStyle(.secondary)
            }
        }.frame(maxWidth: .infinity, alignment: .leading)
    }
    func chooser(_ label: String, _ path: Binding<String>, create: Bool = true) -> some View {
        Button("Choose…") {
            let panel = NSOpenPanel()
            panel.title = label
            panel.canChooseFiles = false
            panel.canChooseDirectories = true
            panel.allowsMultipleSelection = false
            panel.canCreateDirectories = create
            panel.prompt = "Choose"
            panel.directoryURL = URL(fileURLWithPath: Settings.expand(path.wrappedValue), isDirectory: true)
            if panel.runModal() == .OK, let url = panel.url { path.wrappedValue = url.path }
        }.accessibilityLabel(label)
    }
    func save(_ mount: Bool) {
        do { try manager.save(form, mount: mount) } catch { form.issue = error.localizedDescription }
    }
}
