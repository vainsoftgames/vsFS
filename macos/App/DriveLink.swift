import Foundation

/// A portable reference to a saved volume and relative names. The authority
/// is a label, never a host to resolve. Each component is decoded just once.
struct DriveLink: Equatable, Sendable {
    let name: String
    let items: [String]
    var relative: String { items.joined(separator: "/") }
    private static let safe = CharacterSet(
        charactersIn:
            "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")
    static var invalid: SettingsError {
        SettingsError("Use a saved drive name and a relative path, such as vsfs://Media/Clips/.")
    }

    init(name: String, items: [String] = []) throws {
        try Settings.validateName(name)
        let unsafe = CharacterSet(charactersIn: "/\\:").union(.controlCharacters)
        guard items.count <= 256 else { throw Self.invalid }
        for item in items {
            let key = item.lowercased()
            guard !item.isEmpty, item != ".", item != "..", item.utf8.count <= 255,
                item.rangeOfCharacter(from: unsafe) == nil,
                !key.hasPrefix(".vsfs-"), !key.hasPrefix("._"),
                ![
                    ".vsfs", ".volumeicon.icns", ".ds_store", ".trashes", ".spotlight-v100",
                    ".fseventsd", ".temporaryitems", ".documentrevisions-v100",
                ].contains(key)
            else { throw Self.invalid }
        }
        self.name = name.precomposedStringWithCanonicalMapping
        self.items = items.map(\.precomposedStringWithCanonicalMapping)
        guard relative.utf8.count <= 4096 else { throw Self.invalid }
    }

    init(parsing text: String) throws {
        guard text.utf8.count <= 13_000, text.prefix(7).lowercased() == "vsfs://",
            let url = URL(string: text, encodingInvalidCharacters: false),
            let parts = URLComponents(url: url, resolvingAgainstBaseURL: false),
            parts.user == nil, parts.password == nil, parts.port == nil, parts.query == nil,
            parts.fragment == nil, let host = parts.percentEncodedHost,
            let name = host.removingPercentEncoding, !name.isEmpty,
            String(text.dropFirst(7)) == host + parts.percentEncodedPath
        else { throw Self.invalid }
        var path = parts.percentEncodedPath
        if !path.isEmpty { path.removeFirst() }
        if path.hasSuffix("/") {
            path.removeLast()
            guard !path.isEmpty else { throw Self.invalid }
        }
        var names: [String] = []
        if !path.isEmpty {
            for part in path.split(separator: "/", omittingEmptySubsequences: false) {
                guard let item = part.removingPercentEncoding else { throw Self.invalid }
                names.append(item)
            }
        }
        try self.init(name: name, items: names)
    }

    var string: String {
        let encoded = ([name] + items).map { $0.addingPercentEncoding(withAllowedCharacters: Self.safe)! }
        return "vsfs://" + encoded.joined(separator: "/") + (items.isEmpty ? "/" : "")
    }

    init(settings: Settings, root: String, file: URL) throws {
        guard file.isFileURL else { throw Self.invalid }
        let base = URL(fileURLWithPath: root, isDirectory: true).standardizedFileURL.pathComponents
        let components = file.standardizedFileURL.pathComponents
        guard components.starts(with: base) else {
            throw SettingsError("Choose a file or folder on the mounted vsFS drive.")
        }
        try self.init(name: settings.name, items: Array(components.dropFirst(base.count)))
    }

    func matches(_ settings: Settings) -> Bool {
        settings.name.caseInsensitiveCompare(name) == .orderedSame
    }

    // Re-read status before every reveal. The mounted namespace remains the
    // sole authority, even for links opened by a web page or another app.
    func resolve(_ settings: Settings) throws -> (url: URL, directory: Bool) {
        guard matches(settings) else { throw Self.invalid }
        let state = try settings.request("status")
        guard state.ok, state.connected, let root = state.mountPath else {
            throw SettingsError("Mount \(settings.name) to open this link.")
        }
        let kind = vsfs_link_item(root, relative)
        guard kind >= 0 else { throw SettingsError("This item isn’t available on \(settings.name).") }
        let path = items.isEmpty ? root : root + "/" + relative
        return (URL(fileURLWithPath: path, isDirectory: kind == 1), kind == 1)
    }
}
