import AppKit
import CryptoKit

private func check(_ ok: Bool, line: Int = #line) {
    precondition(ok, "Failed check at line \(line)")
}
private func refused(_ work: () throws -> Void, line: Int = #line) {
    do {
        try work()
        fatalError("Should have been rejected at line \(line)")
    } catch {}
}
@main enum VerifyUpdate {
    static let old = "3.0.9", new = "3.0.10"

    @MainActor static func main() async throws {
        if Bundle.main.bundleIdentifier == "io.vainsoft.vsfs.session-tests" {
            let log = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("events")
            func record(_ value: String) {
                let fd = open(log.path, O_WRONLY | O_CREAT | O_APPEND, 0o600)
                precondition(fd >= 0)
                defer { close(fd) }
                let bytes = value + "\n"
                precondition(bytes.withCString { write(fd, $0, bytes.utf8.count) } == bytes.utf8.count)
            }
            let mode = CommandLine.arguments.dropFirst().first
            if mode == "update" {
                let gate = try DesktopSession.updateGate()
                defer { close(gate) }
                record("updating")
                try await Task.sleep(for: .seconds(30))
                return
            }
            do {
                guard try DesktopSession.enter(restoring: mode == "restore") else { return }
            } catch let error as POSIXError where error.code == .EBUSY {
                exit(16)
            }
            record("owner")
            try await Task.sleep(for: .milliseconds(250))
            DesktopSession.ready { record($0?.absoluteString ?? "focus") }
            try await Task.sleep(for: .seconds(30))
            return
        }
        let base = URL(fileURLWithPath: CommandLine.arguments[1])
        let files = FileManager.default
        let suite = "io.vainsoft.vsfs.update-tests." + UUID().uuidString
        let defaults = UserDefaults(suiteName: suite)!
        defer { defaults.removePersistentDomain(forName: suite) }
        let a = String(repeating: "a", count: 64)
        let b = String(repeating: "b", count: 64)
        let pins = ["10.22.0.1:9481@" + a, "172.31.255.2:65535@" + b]
        try Settings.validateReplicas(pins, fixture: false)
        try Settings.validateReplicas(["192.168.1.3:1024@" + a, pins[1]], fixture: false)
        refused { try Settings.validateReplicas(pins, fixture: false, localID: a) }
        refused { try Settings.validateReplicas(pins, fixture: true) }
        for host in ["127.0.0.1", "8.8.8.8", "0.0.0.0", "host.local", "user@192.168.1.2",
                     "10.22.0.1", "172.15.0.1", "172.32.0.1", "10.0.0.3\0bad", "10.1.2.0\n"] {
            refused { try Settings.validateReplicas([pins[0], host + ":9481@" + b], fixture: false) }
        }
        var nfs = Settings()
        nfs.coldPath = "nfs://192.168.1.102/example"
        nfs.replicas = pins
        refused { try nfs.validate() }
        print("PASS  HA address boundaries, duplicate hosts, self, loopback, malformed pins and NFS refusal")
        let monitor = Updates(defaults: defaults)
        check(monitor.due())
        let now = Date()
        defaults.set(monitor.version, forKey: "LastAttemptVersion")
        defaults.set(now, forKey: "LastUpdateAttempt")
        check(!monitor.due(now: now.addingTimeInterval(86399)))
        check(monitor.due(now: now.addingTimeInterval(86400)))
        monitor.automatic = false
        check(!Updates(defaults: defaults).due(now: now.addingTimeInterval(86401)))
        print("PASS  startup update rate limit and opt-out persistence")
        func signed(_ version: String) throws -> Data {
            try ArchiveTrust.signed(
                Data(contentsOf: base.appendingPathComponent(version + ".zip")),
                using: ArchiveTrust.fixtureKey)
        }
        let previous = try signed(old)
        let zip = try signed(new)
        let hash = StoreUpdate.digest(zip)
        let fresh = Data((hash + "\n").utf8)
        let tgt = base.appendingPathComponent("target.zip")
        try zip.write(to: tgt)
        let delta = base.appendingPathComponent("delta")
        let proc = Process()
        proc.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
        proc.arguments = ["-B", "Tests/store_fixture.py", tgt.path, delta.path]
        try proc.run()
        proc.waitUntilExit()
        check(proc.terminationStatus == 0)
        let patch = try Data(contentsOf: delta)
        let origin = "https://vainsoft.io/apps/"
        let latest: [String: Any] = [
            "version": new, "target": "mac-arm64", "release_notes": "Test changes",
            "filename": "vsFS-\(new)-mac-arm64.zip", "sha256": hash, "size": zip.count,
            "download_url": origin + "download.php?id=4", "sha256_url": origin + "sha256.php?id=4",
        ]
        let offer: [String: Any] = [
            "algorithm": "bsdiff", "format_version": 1, "source_version": old,
            "target_version": new, "source_sha256": StoreUpdate.digest(previous),
            "target_sha256": hash, "sha256": StoreUpdate.digest(patch), "size": patch.count,
            "download_url": origin + "patch-download.php?id=8",
        ]
        func parse(_ top: [String: Any] = [:], release: [String: Any] = [:], delta: [String: Any] = [:])
            throws -> StoreUpdate?
        {
            let data: [String: Any] = [
                "status": "success", "update_available": true, "target": "mac-arm64", "current_version": old,
                "app": ["slug": "vsfs"], "latest": latest.merging(release) { _, b in b },
                "preferred_patch": offer.merging(delta) { _, b in b },
            ]
            return try StoreUpdate.parse(
                JSONSerialization.data(withJSONObject: data.merging(top) { _, b in b }),
                installed: old)
        }
        let feed = try StoreUpdate.feedURL(installed: old)
        check(
            feed.absoluteString == origin
                + "api/update.php?app=vsfs&target=mac-arm64&version=\(old)&patch_algorithms=bsdiff")
        for status in [301, 404, 429, 500] {
            let http = HTTPURLResponse(url: feed, statusCode: status, httpVersion: nil, headerFields: nil)!
            do {
                try StoreUpdate.checkResponse(http, forURL: feed, feed: true, maximum: 100)
                fatalError("HTTP error treated as a release")
            } catch StoreUpdate.Failure.unpublished { check(status == 404) } catch StoreUpdate.Failure.offline
            { check(status != 404) }
        }
        let response = HTTPURLResponse(
            url: feed, statusCode: 200, httpVersion: nil, headerFields: ["Content-Length": "1025"])!
        refused { try StoreUpdate.checkResponse(response, forURL: feed, feed: true, maximum: 1024) }
        refused {
            try StoreUpdate.checkResponse(response, forURL: URL(string: origin)!, feed: true, maximum: 2048)
        }
        check(try parse(["update_available": false, "latest": NSNull()]) == nil)
        let update = try parse()!
        check(update.version == new && update.patch?.size == patch.count)
        for overrides in [
            ["target": "win-x64"], ["app": ["slug": "other"]], ["current_version": new], ["status": "error"],
        ] as [[String: Any]] {
            refused { _ = try parse(overrides) }
        }
        for bad in [
            ["version": old], ["version": "3.00.10"], ["version": "3.0.8"], ["target": "win-x64"],
            ["size": 0], ["size": Int.max], ["filename": "../vsFS.zip"], ["sha256": "0"],
            ["download_url": "https://example.invalid/apps/download.php?id=4"],
            ["sha256_url": origin + "sha256.php?id=5"],
        ] as [[String: Any]] {
            refused { _ = try parse(release: bad) }
        }
        for bad in [
            ["algorithm": "other"], ["format_version": 2], ["size": zip.count], ["source_version": new],
            ["target_sha256": StoreUpdate.digest(previous)], ["download_url": origin + "download.php?id=8"],
        ] as [[String: Any]] {
            check(try parse(delta: bad)?.patch == nil)
        }
        check(try parse(["preferred_patch": 42])?.patch == nil)
        var tampered = zip
        tampered[68] ^= 1
        check(!ArchiveTrust.authentic(tampered))
        refused { try update.validate(zip, fresh: Data(hash.utf8)) }
        refused { try update.validate(tampered, fresh: fresh) }
        refused { _ = try update.reconstruct(source: zip, delta: patch) }
        let incorrect = StoreUpdate.digest(tampered)
        let falseOffer = try parse(release: ["sha256": incorrect])!
        refused { try falseOffer.validate(tampered, fresh: Data((incorrect + "\n").utf8)) }
        print("PASS  feed, versions, origin, HTTP errors, size, publisher signature, fresh SHA-256")
        let fullOnly: StoreUpdate.Loader = { url, _, _ in
            if url.lastPathComponent == "sha256.php" { return fresh }
            check(url.lastPathComponent == "download.php")
            return zip
        }
        func folder(_ name: String) throws -> URL {
            let dir = base.appendingPathComponent(name)
            try files.createDirectory(at: dir, withIntermediateDirectories: false)
            return dir
        }
        let plain = try folder("plain")
        let full = try await update.download(to: plain, load: fullOnly)
        check(full.method == .full && update.matchesSavedFile(full.url))
        let saved = try await update.download(
            to: plain,
            load: { url, _, _ in
                check(url.lastPathComponent == "sha256.php")
                return fresh
            })
        check(saved.method == .saved)
        let src = "vsFS-\(old)-mac-arm64.zip"
        let patched = try folder("patched")
        try previous.write(to: patched.appendingPathComponent(src))
        let assembled = try await update.download(
            to: patched,
            load: { url, _, _ in
                if url.lastPathComponent == "sha256.php" { return fresh }
                check(url.lastPathComponent == "patch-download.php")
                return patch
            })
        check(assembled.method == .patch && update.matchesSavedFile(assembled.url))
        let fallback = try folder("fallback")
        try previous.write(to: fallback.appendingPathComponent(src))
        let collision = fallback.appendingPathComponent(update.filename)
        try Data("mine".utf8).write(to: collision)
        let clean = try await update.download(
            to: fallback,
            load: { url, _, _ in
                if url.lastPathComponent == "patch-download.php" { return Data(patch.dropLast()) }
                return try await fullOnly(url, 0, nil)
            })
        check(clean.method == .full && clean.url != collision)
        check(try Data(contentsOf: collision) == Data("mine".utf8))
        let manual = try await update.download(to: fallback, allowPatch: false, load: fullOnly)
        check(manual.method == .full)
        print(
            "PASS  full, saved, real BSDIFF40, corrupt patch fallback, forced full, preserve other downloads")
        let app = base.appendingPathComponent(old + "/vsFS.app")
        let link = base.appendingPathComponent("link.zip")
        try files.createSymbolicLink(at: link, withDestinationURL: full.url)
        check(!update.matchesSavedFile(link))
        refused {
            _ = try StoreInstaller.stage(archive: link, hash: hash, version: new, app: app, installed: old)
        }
        refused {
            _ = try StoreInstaller.stage(
                archive: full.url, hash: hash, version: "3.0.11", app: app, installed: old)
        }
        let staged = try StoreInstaller.stage(
            archive: full.url, hash: hash, version: new, app: app, installed: old)
        check(try !StoreInstaller.approved(staged))
        let plist = app.appendingPathComponent("Contents/Info.plist")
        let before = try Data(contentsOf: plist)
        let next = try Data(contentsOf: staged.appendingPathComponent("Contents/Info.plist"))
        check(before != next)
        try StoreInstaller.swap(app, staged)
        check(try Data(contentsOf: plist) == next)
        try StoreInstaller.swap(app, staged)
        check(try Data(contentsOf: plist) == before)
        print("PASS  symlink, wrong app version, Developer ID gate, atomic exchange and rollback")
        try await driveTest(base, update, full.url)
    }

    @MainActor static func driveTest(_ base: URL, _ update: StoreUpdate, _ archive: URL) async throws {
        let files = FileManager.default
        let config = base.appendingPathComponent("test.json")
        let cold = base.appendingPathComponent("delayed")
        let mount = base.appendingPathComponent("Auto Test")
        var s = Settings()
        s.mountPath = mount.path
        s.coldPath = cold.path
        s.hotPath = base.appendingPathComponent("cache").path
        s.allowLocalCold = true
        s.hidden = true
        s.cacheMiB = 32
        s.reserveMiB = 64
        s.syncDelaySeconds = 180
        try s.save(to: config)
        check(try !Settings.load(config, defaults: false).startsAutomatically)
        var plan = StartupPlan()
        plan.schedule(s)
        check(plan.advance(connected: false, ready: true) == .finished)
        s.mountOnStartup = true
        let now = Date()
        plan.schedule(s, now: now)
        check(plan.advance(connected: false, ready: false, now: now) == .wait)
        check(plan.advance(connected: false, ready: false, now: now.addingTimeInterval(301)) == .expired)
        check(plan.advance(connected: false, ready: true) == .finished)
        plan.schedule(s)
        check(plan.advance(connected: true, ready: true) == .finished)
        check(plan.advance(connected: false, ready: true) == .finished)
        var nfs = s
        nfs.coldPath = "nfs://192.0.2.1/Export"
        nfs.nfsReservedPort = true
        check(!nfs.startsAutomatically && !nfs.supportsStartup)
        let d = DriveModel(url: config)
        try d.setMountOnStartup(true)
        check(try Settings.load(config, defaults: false).startsAutomatically)
        d.begin(onLaunch: true)
        defer { d.end() }
        try await Task.sleep(for: .milliseconds(700))
        check(!d.mounted && !d.serving && d.startup.deadline != nil)
        try files.createDirectory(at: cold, withIntermediateDirectories: false)
        for _ in 0..<180 {
            if d.mounted && !d.busy { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        guard d.mounted && !d.busy else { throw SettingsError(d.notice?.message ?? "Startup mount failed") }
        let manager = VolumeManager(testDrive: d)
        let data = Data("new unsynced save".utf8)
        try data.write(to: mount.appendingPathComponent("save.txt"))
        let pending = try s.request("status")
        check(!VolumeManager.safeToRestart(pending) && pending.pending?.count == 1)
        do {
            try await manager.install(update, archive: archive)
            fatalError("Attempted to install with a pending save")
        } catch {
            check(error.localizedDescription.contains("syncing"))
        }
        check(d.mounted && !manager.installing && !d.suspending)
        check(try Data(contentsOf: mount.appendingPathComponent("save.txt")) == data)
        check(try s.request("push").ok)
        check(try Data(contentsOf: cold.appendingPathComponent("save.txt")) == data)
        check(try VolumeManager.safeToRestart(s.request("status")))
        // The test binary is not a vsFS app. Preparation must fail closed
        // and put the previously mounted profile back without touching it.
        do {
            try await manager.install(update, archive: archive)
            fatalError("Unbundled test app started an installation")
        } catch StoreUpdate.Failure.location {}
        for _ in 0..<180 {
            if d.mounted && d.serving && !d.busy { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        check(d.mounted && d.serving && !manager.installing)
        check(try s.request("unmount").ok)
        for _ in 0..<90 {
            if !d.mounted && !d.serving { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        try await Task.sleep(for: .seconds(2.3))
        check(!d.mounted && !d.serving && d.startup.deadline == nil)
        let parked = base.appendingPathComponent("paused")
        try files.moveItem(at: cold, to: parked)
        let previous = try s.request("status")
        check(previous.canResumeOffline == true && !StartupPlan.storageReady(s))
        check(StartupPlan.storageReady(s, knownOffline: previous.canResumeOffline == true))
        let resume = DriveModel(url: config)
        resume.begin(onLaunch: true)
        defer { resume.end() }
        for _ in 0..<150 {
            if resume.offline && !resume.busy { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        check(resume.offline && resume.statusLabel == "Offline" && !VolumeManager.safeToRestart(resume.state))
        check(try Data(contentsOf: mount.appendingPathComponent("save.txt")) == data)
        try files.moveItem(at: parked, to: cold)
        for _ in 0..<150 {
            if resume.mounted && !resume.offline { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        check(resume.mounted && !resume.offline && resume.state.reconnects == 1)
        check(try s.request("unmount").ok)
        for _ in 0..<90 {
            if !resume.mounted && !resume.serving { break }
            try await Task.sleep(for: .milliseconds(100))
        }
        check(!resume.mounted && !resume.serving)
        print("PASS  startup with offline library, cached read, update deferral and live reconnect")
        try d.setMountOnStartup(false)
        check(try !Settings.load(config, defaults: false).startsAutomatically)
        print(
            "PASS  opt-in startup, delayed COLD, busy update refused, clean eject, failed update remount, manual eject sticks"
        )
    }
}
