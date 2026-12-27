import CryptoKit
import Foundation

// VSAS ZIP comment envelope, independent of Apple code signing. Never
// extract a network archive before checking this per-app publisher key.
enum ArchiveTrust {
    #if VSFS_UPDATE_TESTS
        static let fixtureKey = Curve25519.Signing.PrivateKey()
        static let publicKey = fixtureKey.publicKey.rawRepresentation.base64EncodedString()
    #else
        static let publicKey = "u2d9xz0zdBvw7OjWkABxXLV4cy7YtYIHyEqTfQlea6c="
    #endif
    private static let prefix = Data("vsFS-v1:".utf8)
    private static let end = Data([80, 75, 5, 6])
    static func authentic(_ zip: Data) -> Bool {
        let count = prefix.count + 88
        guard zip.count >= count + 22, zip.starts(with: [80, 75, 3, 4]),
            zip.suffix(count).starts(with: prefix),
            zip.dropLast(count).suffix(2) == Data([UInt8(count), 0]),
            zip.dropLast(count + 18).suffix(4) == end,
            let signature = Data(base64Encoded: zip.suffix(88)), signature.count == 64,
            let raw = Data(base64Encoded: publicKey),
            let key = try? Curve25519.Signing.PublicKey(rawRepresentation: raw)
        else { return false }
        return key.isValidSignature(signature, for: Data(zip.dropLast(count + 2)) + Data([0, 0]))
    }
    #if VSFS_PUBLISHER || VSFS_UPDATE_TESTS
        static func signed(_ zip: Data, using key: Curve25519.Signing.PrivateKey) throws -> Data {
            guard zip.count >= 22, zip.starts(with: [80, 75, 3, 4]),
                zip.dropLast(18).suffix(4) == end, zip.suffix(2) == Data([0, 0]),
                key.publicKey.rawRepresentation.base64EncodedString() == publicKey
            else {
                throw CocoaError(.fileReadCorruptFile)
            }
            let comment = prefix + (try key.signature(for: zip)).base64EncodedData()
            let result = Data(zip.dropLast(2)) + Data([UInt8(comment.count), 0]) + comment
            guard authentic(result) else { throw CocoaError(.fileReadCorruptFile) }
            return result
        }
    #endif
}
