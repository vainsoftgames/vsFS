import CryptoKit
import Foundation

/// Offline signing for a vsFS VSAS archive. No upload or network access.
@main enum SignRelease {
    static func fail(_ error: String) -> Never {
        FileHandle.standardError.write(Data(("vsFS release signer: " + error + "\n").utf8))
        exit(1)
    }
    static func main() {
        do { try run() } catch { fail(error.localizedDescription) }
    }
    static func run() throws {
        umask(0o077)
        let folder = URL.applicationSupportDirectory.appendingPathComponent("vsFS Release")
        let file = folder.appendingPathComponent("update-signing.key")
        let args = Array(CommandLine.arguments.dropFirst())
        if args == ["--initialize"] {
            try FileManager.default.createDirectory(
                at: folder, withIntermediateDirectories: true,
                attributes: [.posixPermissions: 0o700])
            let key = Curve25519.Signing.PrivateKey()
            try key.rawRepresentation.write(to: file, options: .withoutOverwriting)
            print(key.publicKey.rawRepresentation.base64EncodedString())
            return
        }
        if args.count == 2 && args[0] == "--verify" {
            guard ArchiveTrust.authentic(try Data(contentsOf: URL(fileURLWithPath: args[1]))) else {
                fail("Invalid vsFS ZIP signature.")
            }
            print("Verified vsFS publisher signature.")
            return
        }
        guard args == ["--check"] || (args.count == 3 && args[0] == "--sign") else {
            fail("Use --check, --verify ZIP, --sign INPUT.zip OUTPUT.zip or --initialize.")
        }
        var info = stat()
        guard lstat(file.path, &info) == 0, info.st_mode & S_IFMT == S_IFREG, info.st_uid == getuid(),
            info.st_mode & 0o077 == 0, info.st_size == 32,
            let key = try? Curve25519.Signing.PrivateKey(rawRepresentation: Data(contentsOf: file)),
            key.publicKey.rawRepresentation.base64EncodedString() == ArchiveTrust.publicKey
        else {
            fail("Restore the original vsFS publisher key in the private vsFS Release folder.")
        }
        if args == ["--check"] {
            print("The local vsFS signing key matches the updater.")
            return
        }
        let data = try ArchiveTrust.signed(Data(contentsOf: URL(fileURLWithPath: args[1])), using: key)
        try data.write(to: URL(fileURLWithPath: args[2]), options: .withoutOverwriting)
        print("Signed vsFS archive.")
    }
}
