import CoreServices
import CryptoKit
import Foundation

/// Public VainSoft releases. No cookies or publisher credentials.
struct StoreUpdate: Decodable, Sendable {
    let version: String
    let target: String
    let release_notes: String
    let filename: String
    let size: Int
    let sha256: String
    let download_url: URL
    let sha256_url: URL

    private(set) var patch: Patch?

    // update.php uses source_version/target_version. Upload receipts use from_version/to_version.
    struct Patch: Decodable, Sendable {
        let algorithm: String
        let format_version: Int
        let source_version, target_version, source_sha256, target_sha256, sha256: String
        let size: Int
        let download_url: URL
        let platform: String?
        let target: String?
        let app_slug: String?
    }

    // A malformed optional patch must never make the full update unavailable.
    private struct PatchOffer: Decodable {
        let preferred_patch: Patch?
    }

    private struct Feed: Decodable {
        struct App: Decodable { let slug: String }
        let status: String
        let app: App
        let target: String
        let current_version: String
        let update_available: Bool
        let latest: StoreUpdate?
    }

    enum Failure: LocalizedError {
        case invalid, damaged, unpublished, offline, changed, authenticity, location, install, blocked
        var errorDescription: String? {
            switch self {
            case .invalid: return "VainSoft returned unexpected release details."
            case .damaged: return "The update didn’t match the expected size or checksum. No file was saved."
            case .unpublished: return "There’s no public Mac release of vsFS yet."
            case .offline: return "Couldn’t reach the VainSoft App Store. Try again later."
            case .blocked:
                return
                    "The publisher signature matches, but macOS could not approve this build for installation. Your current app is unchanged."
            case .authenticity:
                return "The update publisher or app signature could not be verified. Installation stopped."
            case .location:
                return "Move vsFS to a writable Applications folder and reopen it to update in place."
            case .install: return "Couldn’t prepare the update. The current app is unchanged."
            case .changed: return "The saved ZIP is missing or has changed. Download another copy."
            }
        }
    }

    private static let origin = "https://vainsoft.io/apps/"
    private static let limit = 64 * 1024 * 1024

    static var installed: String {
        Bundle.main.object(forInfoDictionaryKey: "CFBundleShortVersionString") as? String ?? ""
    }
    static func components(_ version: String) throws -> [Int] {
        let parts = version.split(separator: ".", omittingEmptySubsequences: false).compactMap { Int($0) }
        guard parts.count == 3, parts.allSatisfy({ $0 >= 0 }),
            parts.map(String.init).joined(separator: ".") == version
        else { throw Failure.invalid }
        return parts
    }

    static func parse(_ data: Data, installed: String) throws -> StoreUpdate? {
        _ = try components(installed)
        guard let feed = try? JSONDecoder().decode(Feed.self, from: data),
            feed.status == "success", feed.app.slug == "vsfs",
            feed.current_version == installed, feed.target == "mac-arm64"
        else { throw Failure.invalid }
        guard feed.update_available else { return nil }
        guard var result = feed.latest, result.target == feed.target,
            try components(installed).lexicographicallyPrecedes(components(result.version)),
            result.filename == "vsFS-\(result.version)-mac-arm64.zip",
            (1...limit).contains(result.size), result.sha256.count == 64,
            result.sha256.utf8.allSatisfy({ (48...57).contains($0) || (97...102).contains($0) }),
            let id = URLComponents(url: result.download_url, resolvingAgainstBaseURL: false)?.queryItems?
                .first?.value,
            let number = Int(id), number > 0,
            result.download_url.absoluteString == origin + "download.php?id=\(number)",
            result.sha256_url.absoluteString == origin + "sha256.php?id=\(number)"
        else { throw Failure.invalid }
        result.patch = nil
        if let offer = try? JSONDecoder().decode(PatchOffer.self, from: data).preferred_patch,
            offer.algorithm == "bsdiff", offer.format_version == 1,
            offer.source_version == installed, offer.target_version == result.version,
            (offer.platform ?? feed.target) == feed.target, (offer.target ?? feed.target) == feed.target,
            (offer.app_slug ?? feed.app.slug) == feed.app.slug,
            offer.target_sha256 == result.sha256, offer.size > 32, offer.size < result.size,
            [offer.sha256, offer.source_sha256].allSatisfy({
                $0.count == 64 && $0.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
            }),
            let id = Int(offer.download_url.query?.dropFirst(3) ?? ""), id > 0,
            offer.download_url.absoluteString == origin + "patch-download.php?id=\(id)"
        {
            result.patch = offer
        }
        return result
    }

    static func feedURL(installed: String) throws -> URL {
        #if !arch(arm64)
            throw Failure.invalid
        #else
            _ = try components(installed)
            let url = URL(
                string: origin + "api/update.php?app=vsfs&target=mac-arm64&version=" + installed
                    + "&patch_algorithms=bsdiff")!
            return url
        #endif
    }

    static func check(installed: String = installed) async throws -> StoreUpdate? {
        let data = try await fetch(feedURL(installed: installed), maximum: 512 * 1024, feed: true)
        return try parse(data, installed: installed)
    }

    func validate(_ data: Data, fresh: Data) throws {
        guard fresh == Data((sha256 + "\n").utf8), matchesArchive(data)
        else { throw Failure.damaged }
        guard ArchiveTrust.authentic(data) else { throw Failure.authenticity }
    }

    private func matchesArchive(_ data: Data) -> Bool {
        data.count == size && data.starts(with: [0x50, 0x4b, 3, 4]) && Self.digest(data) == sha256
    }

    /// Read the file once through a non-following descriptor. Only the checked
    /// bytes from this snapshot may be staged or fed to the patch utility.
    static func snapshot(_ url: URL, expected: String, bytes: Int? = nil) -> Data? {
        guard url.isFileURL, url.pathExtension == "zip" else { return nil }
        let fd = open(url.path, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC)
        guard fd >= 0 else { return nil }
        let handle = FileHandle(fileDescriptor: fd, closeOnDealloc: true)
        defer { try? handle.close() }
        var info = stat()
        guard fstat(fd, &info) == 0, info.st_mode & S_IFMT == S_IFREG,
            (1...limit).contains(Int(info.st_size)), bytes == nil || bytes == Int(info.st_size),
            let data = try? handle.read(upToCount: Int(info.st_size) + 1),
            data.count == Int(info.st_size), data.starts(with: [80, 75, 3, 4]),
            digest(data) == expected
        else { return nil }
        return data
    }

    static func digest(_ data: Data) -> String {
        SHA256.hash(data: data).map { String(format: "%02x", $0) }.joined()
    }

    func matchesSavedFile(_ url: URL) -> Bool {
        guard let data = Self.snapshot(url, expected: sha256, bytes: size) else { return false }
        return ArchiveTrust.authentic(data)
    }

    func reconstruct(source: Data, delta: Data) throws -> Data {
        guard let patch, source.count <= Self.limit, ArchiveTrust.authentic(source),
            Self.digest(source) == patch.source_sha256,
            delta.count == patch.size, Self.digest(delta) == patch.sha256,
            delta.starts(with: "BSDIFF40".utf8),
            delta[24..<32].enumerated().allSatisfy({ $1 == UInt8(truncatingIfNeeded: size >> ($0 * 8)) })
        else { throw Failure.damaged }
        let files = FileManager.default
        let dir = files.temporaryDirectory.appendingPathComponent(UUID().uuidString)
        try files.createDirectory(
            at: dir, withIntermediateDirectories: false, attributes: [.posixPermissions: 0o700])
        defer { try? files.removeItem(at: dir) }
        let base = dir.appendingPathComponent("base.zip")
        let out = dir.appendingPathComponent("out.zip")
        let diff = dir.appendingPathComponent("update.patch")
        try source.write(to: base)
        try delta.write(to: diff)
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/bspatch")
        process.arguments = [base.path, out.path, diff.path]
        process.standardError = FileHandle.nullDevice
        try process.run()
        let timeout = DispatchWorkItem { if process.isRunning { process.terminate() } }
        DispatchQueue.global().asyncAfter(deadline: .now() + 20, execute: timeout)
        process.waitUntilExit()
        timeout.cancel()
        guard process.terminationStatus == 0,
            let bytes = Self.snapshot(out, expected: sha256, bytes: size),
            ArchiveTrust.authentic(bytes)
        else { throw Failure.damaged }
        return bytes
    }

    typealias Progress = @MainActor @Sendable (Int) -> Void

    enum Transfer: String { case full, patch, saved }
    struct Archive: Sendable {
        let url: URL
        let method: Transfer
    }
    typealias Loader = @Sendable (URL, Int, Progress?) async throws -> Data

    func download(
        to folder: URL = .downloadsDirectory, allowPatch: Bool = true,
        progress: Progress? = nil,
        load: Loader = { try await fetch($0, maximum: $1, progress: $2) }
    ) async throws -> Archive {
        let fresh = try await load(sha256_url, 65, nil)
        guard fresh == Data((sha256 + "\n").utf8) else { throw Failure.damaged }
        try Task.checkCancellation()
        let preferred = folder.appendingPathComponent(filename)
        if matchesSavedFile(preferred) {
            await progress?(size)
            return Archive(url: preferred, method: .saved)
        }
        if allowPatch, let patch {
            let base = folder.appendingPathComponent("vsFS-\(patch.source_version)-mac-arm64.zip")
            if let source = Self.snapshot(base, expected: patch.source_sha256), ArchiveTrust.authentic(source)
            {
                var rebuilt: Data?
                do {
                    let delta = try await load(patch.download_url, patch.size, nil)
                    try Task.checkCancellation()
                    rebuilt = try reconstruct(source: source, delta: delta)
                } catch {
                    try Task.checkCancellation()
                    // A broken or unavailable delta must not block a full update.
                }
                if let rebuilt {
                    try validate(rebuilt, fresh: fresh)
                    try Task.checkCancellation()
                    let url = try save(rebuilt, in: folder)
                    await progress?(size)
                    return Archive(url: url, method: .patch)
                }
            }
        }
        let archive = try await load(download_url, size, progress)
        try validate(archive, fresh: fresh)
        try Task.checkCancellation()
        return Archive(url: try save(archive, in: folder), method: .full)
    }

    private func save(_ archive: Data, in folder: URL) throws -> URL {
        var file = folder.appendingPathComponent(filename)
        do {
            try archive.write(to: file, options: .withoutOverwriting)
        } catch CocoaError.fileWriteFileExists {
            file = folder.appendingPathComponent("vsFS-\(version)-\(UUID().uuidString.prefix(8)).zip")
            try archive.write(to: file, options: .withoutOverwriting)
        }
        let properties: [String: Any] = [
            kLSQuarantineTypeKey as String: kLSQuarantineTypeWebDownload as String,
            kLSQuarantineDataURLKey as String: download_url as NSURL,
            kLSQuarantineOriginURLKey as String: URL(string: Self.origin)! as NSURL,
        ]
        try (file as NSURL).setResourceValue(properties, forKey: .quarantinePropertiesKey)
        return file
    }

    private final class NoRedirect: NSObject, URLSessionTaskDelegate {
        func urlSession(
            _ session: URLSession, task: URLSessionTask,
            willPerformHTTPRedirection response: HTTPURLResponse, newRequest request: URLRequest,
            completionHandler: @escaping (URLRequest?) -> Void
        ) { completionHandler(nil) }
    }

    static func checkResponse(_ http: HTTPURLResponse, forURL url: URL, feed: Bool, maximum: Int) throws {
        guard http.url == url else { throw Failure.invalid }
        if feed && http.statusCode == 404 { throw Failure.unpublished }
        guard http.statusCode == 200 else { throw Failure.offline }
        guard http.expectedContentLength <= maximum else { throw Failure.invalid }
    }

    private static func fetch(_ url: URL, maximum: Int, feed: Bool = false, progress: Progress? = nil)
        async throws -> Data
    {
        let config = URLSessionConfiguration.ephemeral
        config.httpCookieStorage = nil
        config.urlCredentialStorage = nil
        config.urlCache = nil
        config.httpShouldSetCookies = false
        config.timeoutIntervalForRequest = feed ? 12 : 30
        config.timeoutIntervalForResource = feed ? 20 : 120
        let session = URLSession(configuration: config, delegate: NoRedirect(), delegateQueue: nil)
        defer { session.invalidateAndCancel() }
        let (bytes, response) = try await session.bytes(from: url)
        guard let http = response as? HTTPURLResponse else { throw Failure.invalid }
        try checkResponse(http, forURL: url, feed: feed, maximum: maximum)
        var data = Data()
        data.reserveCapacity(maximum)
        let stride = max(32 * 1024, maximum / 80)
        var next = stride
        for try await byte in bytes {
            guard data.count < maximum else { throw Failure.invalid }
            data.append(byte)
            if data.count >= next {
                try Task.checkCancellation()
                await progress?(data.count)
                next += stride
            }
        }
        try Task.checkCancellation()
        await progress?(data.count)
        return data
    }
}
