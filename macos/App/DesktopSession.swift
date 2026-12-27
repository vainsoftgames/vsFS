#if !CLI_ONLY
import AppKit
import Darwin

/// Only the desktop owns this lock. Commands and volume workers stay independent.
/// The kernel releases flock on exit, including a crash. Never unlink a lock file.
enum DesktopSession {
    private static func openFile(_ name: String) throws -> Int32 {
        #if VSFS_UPDATE_TESTS
        let folder = Bundle.main.bundleURL.deletingLastPathComponent().appendingPathComponent("locks")
        #else
        guard let user = getpwuid(geteuid()) else { throw POSIXError(.ENOENT) }
        let folder = URL(fileURLWithPath: String(cString: user.pointee.pw_dir))
            .appendingPathComponent("Library/Application Support/vsFS", isDirectory: true)
        #endif
        try FileManager.default.createDirectory(
            at: folder, withIntermediateDirectories: true, attributes: [.posixPermissions: 0o700])
        let fd = open(folder.appendingPathComponent(name).path, O_CREAT | O_RDWR | O_NOFOLLOW | O_CLOEXEC, 0o600)
        guard fd >= 0 else { throw POSIXError(.EACCES) }
        var s = stat()
        guard fstat(fd, &s) == 0, s.st_uid == geteuid(), s.st_nlink == 1,
            (s.st_mode & S_IFMT) == S_IFREG, s.st_mode & 0o077 == 0
        else {
            close(fd)
            throw POSIXError(.EPERM)
        }
        return fd
    }

    // During replacement there is a deliberate gap between the old and new GUI.
    // A Finder launch in that gap must not take ownership with the previous code.
    static func updateGate() throws -> Int32 {
        let fd = try openFile(".desktop-update")
        guard flock(fd, LOCK_EX | LOCK_NB) == 0 else {
            close(fd)
            throw POSIXError(.EBUSY)
        }
        return fd
    }

    private static let prefix = "io.vainsoft.vsfs.show."
    @MainActor private static var listener: CFMessagePort?
    @MainActor private static var receive: ((URL?) -> Void)?
    @MainActor private static var pending: [URL?] = []

    @MainActor static func ready(_ handler: @escaping (URL?) -> Void) {
        receive = handler
        let requests = pending
        pending.removeAll()
        for request in requests { handler(request) }
    }

    @MainActor private static func deliver(_ url: URL?) {
        if let receive { receive(url) }
        else if pending.count < 32 { pending.append(url) }
    }

    @MainActor static func enter(restoring: Bool) throws -> Bool {
        let gate = try openFile(".desktop-update")
        defer { close(gate) }
        if !restoring && flock(gate, LOCK_SH | LOCK_NB) != 0 {
            throw POSIXError(.EBUSY)
        }
        let fd = try openFile(".desktop-session")
        if flock(fd, LOCK_EX | LOCK_NB) != 0 {
            let busy = errno == EWOULDBLOCK
            defer { close(fd) }
            guard busy else { throw POSIXError(.EIO) }
            // The winner may still be starting. Wait for its private endpoint,
            // never start a second GUI because the first is slow.
            for _ in 0..<60 {
                var bytes = [UInt8](repeating: 0, count: 64)
                let count = pread(fd, &bytes, bytes.count, 0)
                if count > 0, let key = UUID(uuidString: String(decoding: bytes.prefix(count), as: UTF8.self)),
                    let remote = CFMessagePortCreateRemote(nil, (prefix + key.uuidString) as CFString)
                {
                    LaunchRelay.forward(to: remote)
                    return false
                }
                usleep(25_000)
            }
            throw POSIXError(.ETIMEDOUT)
        }

        // Keep the descriptor open through NSApplication teardown. O_CLOEXEC
        // prevents the updater or any child process from retaining the lock.
        let key = UUID().uuidString
        let callback: CFMessagePortCallBack = { _, message, data, _ in
            guard message == 1, let data, CFDataGetLength(data) <= 13_000 else { return nil }
            let url: URL?
            if CFDataGetLength(data) == 0 {
                url = nil
            } else {
                guard let value = String(data: data as Data, encoding: .utf8),
                    let link = try? DriveLink(parsing: value), let parsed = URL(string: link.string)
                else { return nil }
                url = parsed
            }
            DispatchQueue.main.async { DesktopSession.deliver(url) }
            return nil
        }
        guard let port = CFMessagePortCreateLocal(nil, (prefix + key) as CFString, callback, nil, nil),
            ftruncate(fd, 0) == 0, key.withCString({ write(fd, $0, key.utf8.count) }) == key.utf8.count
        else {
            close(fd)
            throw POSIXError(.EIO)
        }
        listener = port
        CFMessagePortSetDispatchQueue(port, .main)
        return true
    }
}

/// A forced secondary launch can carry an initial URL Apple event. Collect it
/// without constructing a SwiftUI scene, a menu item or a volume manager.
@MainActor private final class LaunchRelay: NSObject, NSApplicationDelegate {
    private var link: DriveLink?
    private var target: CFMessagePort
    private init(_ port: CFMessagePort) { target = port }

    static func forward(to port: CFMessagePort) {
        let relay = LaunchRelay(port)
        let app = NSApplication.shared
        app.setActivationPolicy(.prohibited)
        app.delegate = relay
        withExtendedLifetime(relay) { app.run() }
    }

    func application(_ application: NSApplication, open urls: [URL]) {
        if let first = urls.first { link = try? DriveLink(parsing: first.absoluteString) }
    }

    func applicationDidFinishLaunching(_ notification: Notification) {
        let data = Data((link?.string ?? "").utf8)
        let result = CFMessagePortSendRequest(target, 1, data as CFData, 1, 0, nil, nil)
        exit(result == kCFMessagePortSuccess ? EXIT_SUCCESS : EXIT_FAILURE)
    }
}
#endif
