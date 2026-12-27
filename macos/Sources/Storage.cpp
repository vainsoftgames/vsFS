#include "Storage.hpp"
#include <CoreFoundation/CoreFoundation.h>
#include <cstring>
#include <filesystem>
#include <limits.h>
#include <sstream>

namespace vsfs {
namespace fs = std::filesystem;
[[noreturn]] void fail(int code, const string &message) {
    throw Error(code, message);
}
[[noreturn]] void systemError(const string &action, int code) {
    fail(code, action + ": " + strerror(code));
}
void require(bool condition, int code, const string &why) {
    if (!condition)
        fail(code, why);
}

string hex(const uint8_t *data, size_t len) {
    const char *digits = "0123456789abcdef";
    string out(2 * len, '0');
    for (size_t n = 0; n < len; ++n) {
        out[2 * n] = digits[data[n] >> 4];
        out[2 * n + 1] = digits[data[n] & 15];
    }
    return out;
}
string nonce() {
    uint8_t bytes[16];
    arc4random_buf(bytes, sizeof(bytes));
    return hex(bytes, sizeof(bytes));
}
string quote(const string &s) {
    string out = "\"";
    for (unsigned char c : s) {
        if (c == '"' || c == '\\')
            out += '\\';
        if (c < 32)
            out += "\\u00" + hex(&c, 1);
        else
            out += static_cast<char>(c);
    }
    return out + '"';
}
string response(bool ok, const string &message) {
    return string("{\"ok\":") + (ok ? "true" : "false") + ",\"message\":" + quote(message) + "}";
}
static string normalize(const string &text, bool fold,
                        CFStringNormalizationForm form = kCFStringNormalizationFormC) {
    if (text.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789 ._-/-") ==
        string::npos) {
        auto out = text;
        if (fold)
            for (char &c : out)
                if (c >= 'A' && c <= 'Z')
                    c += 'a' - 'A';
        return out;
    }
    CFStringRef str = CFStringCreateWithBytes(nullptr, reinterpret_cast<const UInt8 *>(text.data()),
                                              text.size(), kCFStringEncodingUTF8, false);
    require(str, EINVAL, "Filename is not valid UTF-8");
    CFMutableStringRef normalized = CFStringCreateMutableCopy(nullptr, 0, str);
    CFRelease(str);
    Finally release([&] { CFRelease(normalized); });
    if (fold)
        CFStringFold(normalized, kCFCompareCaseInsensitive, nullptr);
    CFStringNormalize(normalized, form);
    string buffer(CFStringGetMaximumSizeForEncoding(CFStringGetLength(normalized), kCFStringEncodingUTF8) + 1,
                  '\0');
    require(CFStringGetCString(normalized, buffer.data(), buffer.size(), kCFStringEncodingUTF8), EINVAL,
            "Cannot normalize filename");
    buffer.resize(strlen(buffer.c_str()));
    return buffer;
}
string folded(const string &s) {
    return normalize(s, true);
}
bool excluded(const string &name) {
    auto lower = folded(name);
    return lower.starts_with(".vsfs-") || lower == ".vsfs" || lower == ".spotlight-v100" ||
           lower == ".trashes" || lower == ".fseventsd" || lower == ".temporaryitems" ||
           lower == ".volumeicon.icns" || lower == ".documentrevisions-v100";
}
bool privateMetadata(const string &path) {
    auto name = folded(baseOf(path));
    return name.starts_with("._") || name == ".ds_store";
}
string nameOf(const string &raw) {
    require(!raw.empty() && raw != "." && raw != ".." && raw.find('/') == string::npos &&
                raw.find('\0') == string::npos && raw.find('\\') == string::npos,
            EINVAL, "Invalid file name");
    auto name = normalize(raw, false);
    require(name.size() <= NAME_MAX, ENAMETOOLONG, "File name is too long");
    require(!excluded(name), ENOENT, "Hidden system or vsFS name");
    return name;
}
string parentOf(const string &path) {
    size_t p = path.rfind('/');
    return p == string::npos ? "" : path.substr(0, p);
}
string baseOf(const string &path) {
    return path.substr(path.rfind('/') + 1);
}
string childOf(const string &path, const string &name) {
    auto s = (path.empty() ? "" : path + "/") + nameOf(name);
    require(s.size() <= 4096, ENAMETOOLONG, "Relative path is too long");
    return s;
}
string canonical(const string &s) {
    char buffer[PATH_MAX];
    if (!realpath(s.c_str(), buffer))
        systemError(s);
    return buffer;
}
static void validateAbsolute(const string &p) {
    require(p.starts_with("/") && p != "/" && p.size() < PATH_MAX && p.find('\0') == string::npos, EINVAL,
            "Choose an absolute, non-root folder");
    for (const auto &part : fs::path(p))
        require(part != ".." && part != ".", EINVAL, "Paths must not contain . or ..");
}
static bool overlaps(string a, string b) {
    a = folded(a + "/");
    b = folded(b + "/");
    return a.starts_with(b) || b.starts_with(a);
}
static void disjoint(const Config &c) {
    require(!overlaps(c.hot, c.mount) && !overlaps(c.hot, c.cold) && !overlaps(c.mount, c.cold), EINVAL,
            "HOT, COLD and the virtual drive must be separate folders");
}
static void verifyLocal(const string &path) {
    struct statfs fs{};
    if (statfs(path.c_str(), &fs) < 0)
        systemError(path);
    require((fs.f_flags & MNT_LOCAL) && string(fs.f_fstypename) == "apfs", EINVAL,
            "Choose a local APFS volume for HOT and the mount point");
}
static string nearest(const string &path) {
    auto p = fs::path(path);
    for (;;) {
        struct stat s{};
        if (lstat(p.c_str(), &s) == 0) {
            require(S_ISDIR(s.st_mode), ENOTDIR, p.string() + " must be a directory, not a link");
            return p.string();
        }
        if (errno != ENOENT || p == p.root_path())
            systemError(path);
        p = p.parent_path();
    }
}
string plannedPath(const string &path) {
    auto found = nearest(path);
    auto existing = canonical(found);
    if (found == path)
        return existing;
    // A missing external disk must never turn into an ordinary boot-disk folder.
    if (path.starts_with("/Volumes/"))
        require(found != "/Volumes" && found != "/", ENODEV, "The selected volume is missing");
    return (fs::path(existing) / fs::path(path).lexically_relative(found)).string();
}
static void makePrivate(const string &path) {
    string parent = nearest(path);
    FD dir(open(parent.c_str(), dirFlags), "Open local storage");
    if (parent != path) {
        for (const auto &part : fs::path(path).lexically_relative(parent)) {
            if (mkdirat(dir.get(), part.c_str(), 0700) < 0 && errno != EEXIST)
                systemError("Create HOT");
            dir = FD(openat(dir.get(), part.c_str(), dirFlags), "Open HOT");
        }
    }
    auto s = dir.stat();
    require(s.st_uid == getuid() && (s.st_mode & 0022) == 0, EACCES,
            "HOT must be owned by you and not writable by other users");
}
bool isMounted(const string &path, const string &source) {
    struct statfs *list = nullptr;
    int count = getmntinfo_r_np(&list, MNT_NOWAIT);
    if (count < 1 || !list)
        systemError("Read mounted volumes");
    Finally release([&] { free(list); });
    for (int i = 0; i < count; ++i) {
        if (path == list[i].f_mntonname && (source.empty() || source == list[i].f_mntfromname))
            return true;
    }
    return false;
}
void validatePolicy(int64_t budget, int64_t reserve, int64_t expiry) {
    require(budget >= blockBytes && budget <= (1LL << 56) && reserve >= MiB && reserve <= (1LL << 56) &&
                expiry >= -1 && expiry <= 3650LL * 86400,
            EINVAL, "Check cache, reserve and retention settings");
}
string sourceIdentity(const string &path, const struct statfs &fs) {
    string origin = fs.f_mntfromname;
    auto at = origin.find('@');
    if (at != string::npos)
        origin.erase(0, at + 1);
    return string(fs.f_fstypename) + "\n" + origin + "\n" + path;
}
std::pair<string, string> resolveRoots(Config &c, bool resume) {
    validatePolicy(c.budget, c.reserve, c.expirationSeconds);
    for (auto *p : {&c.hot, &c.cold, &c.mount}) {
        validateAbsolute(*p);
        while (p->size() > 1 && p->back() == '/')
            p->pop_back();
    }
    disjoint(c);
    c.offlineStart = false;
    c.prepared.reset();
    FD remote;
    struct statfs volume{};
    string kind;
    auto previous = resume && c.remoteURL.empty() ? resumeRoot(c) : "";
    if (!previous.empty()) {
        kind = previous.substr(0, previous.find('\n'));
    } else {
        c.cold = canonical(c.cold);
        remote = FD(open(c.cold.c_str(), dirFlags), "Open COLD");
        volume = remote.space();
        kind = volume.f_fstypename;
        require(c.fixture || (!(volume.f_flags & MNT_LOCAL) && (kind == "smbfs" || kind == "nfs")), ENODEV,
                "COLD is not a mounted SMB or NFS share. Reconnect the NAS in Finder");
        require(!string(volume.f_mntfromname).starts_with("</private/tmp/vsfs-"), EINVAL,
                "Select the original NAS share for COLD instead of a vsFS volume");
    }
    c.hot = plannedPath(c.hot);
    c.mount = plannedPath(c.mount);
    disjoint(c);
    require(!isMounted(c.mount), EBUSY, "A volume is already mounted at " + c.mount);
    for (auto path : {c.hot, c.mount}) {
        if (path.starts_with("/Volumes/")) {
            auto root = path.substr(0, path.find('/', 9));
            require(isMounted(root), ENODEV, "The selected local volume is not mounted");
        }
    }
    verifyLocal(nearest(c.hot));
    verifyLocal(parentOf(c.mount));
    makePrivate(c.hot);
    verifyLocal(c.hot);
    c.hot = canonical(c.hot);
    disjoint(c);
    require(c.hot != "/" && c.cold != "/" && c.mount != "/", EINVAL, "A volume root cannot be used here");
    if (!previous.empty())
        return {previous, kind};
    string identity = sourceIdentity(c.cold, volume);
    if (!c.remoteURL.empty()) {
        require(kind == "nfs", ENODEV, "The private NFS 4.1 mount is unavailable");
        identity = "nfs4.1\n" + c.remoteURL;
        kind = "NFS 4.1";
    }
    if (c.fixture && (volume.f_flags & MNT_LOCAL))
        identity += "\n" + std::to_string(remote.stat().st_ino);
    return {identity, kind};
}
void prepareMount(const Config &config, bool create) {
    auto &mount = config.mount;
    if (create) {
        if (mkdir(mount.c_str(), 0500) < 0 && errno != EEXIST)
            systemError("Create mount point");
    } else {
        struct stat entry{};
        if (lstat(mount.c_str(), &entry) && errno == ENOENT) {
            if (access(parentOf(mount).c_str(), W_OK | X_OK))
                systemError("Check mount location");
            return;
        }
    }
    FD fd(open(mount.c_str(), dirFlags), "Open mount point");
    auto info = fd.stat();
    require(info.st_uid == getuid() && !(info.st_mode & 0022), EACCES,
            "The mount folder must be private and owned by you");
    verifyLocal(mount);
    require(!isMounted(mount), EBUSY, "The drive is already mounted");
    enumerate(fd.get(), [](const auto &) {
        fail(ENOTEMPTY, "Mount folder must be empty. Your files were left in place");
    });
}
FD::FD(int fd, const string &why) : value(fd) {
    if (value < 0)
        systemError(why);
}
struct stat FD::stat() const {
    struct stat s{};
    if (fstat(value, &s))
        systemError("Read file attributes");
    return s;
}
struct statfs FD::space() const {
    struct statfs s{};
    if (fstatfs(value, &s))
        systemError("Read volume capacity");
    return s;
}
void FD::sync() const {
    if (fsync(value))
        systemError("Flush file");
}
void FD::finish() {
    if (close(std::exchange(value, -1)))
        systemError("Close file");
}
void writeAll(int fd, const void *data, size_t len, int64_t offset) {
    auto *p = static_cast<const uint8_t *>(data);
    while (len) {
        auto n = pwrite(fd, p, len, offset);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0)
            systemError("Write");
        require(n > 0, EIO, "Short write");
        p += n;
        len -= n;
        offset += n;
    }
}
void readAll(int fd, void *data, size_t len, int64_t offset) {
    auto *p = static_cast<uint8_t *>(data);
    while (len) {
        auto n = pread(fd, p, len, offset);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0)
            systemError("Read");
        require(n > 0, EIO, "Unexpected end of file");
        p += n;
        len -= n;
        offset += n;
    }
}
string sha(const void *data, size_t len) {
    uint8_t digest[CC_SHA256_DIGEST_LENGTH];
    require(len <= UINT32_MAX, EFBIG, "Use the streaming digest for larger inputs");
    CC_SHA256(data, static_cast<CC_LONG>(len), digest);
    return hex(digest, sizeof(digest));
}
string stream(int input, int64_t size, int output, const std::function<void(int64_t)> &progress) {
    CC_SHA256_CTX ctx{};
    CC_SHA256_Init(&ctx);
    Bytes buf(std::min<int64_t>(size, 2 * MiB));
    for (int64_t p = 0; p < size;) {
        auto n = std::min<int64_t>(size - p, buf.size());
        readAll(input, buf.data(), n, p);
        CC_SHA256_Update(&ctx, buf.data(), static_cast<CC_LONG>(n));
        if (output >= 0)
            writeAll(output, buf.data(), n, p);
        p += n;
        if (progress)
            progress(p);
    }
    uint8_t digest[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(digest, &ctx);
    return hex(digest, sizeof(digest));
}
string version(const struct stat &s) {
    // SMB can change ctime on a metadata query. Content versions rely on
    // the remote inode, size, birth time and nanosecond modification time.
    std::ostringstream out;
    out << s.st_ino << ':' << s.st_size << ':' << s.st_mtimespec.tv_sec << ':' << s.st_mtimespec.tv_nsec
        << ':' << s.st_birthtimespec.tv_sec << ':' << s.st_birthtimespec.tv_nsec;
    return out.str();
}
int64_t freeSpace(const struct statfs &s) {
    return int64_t(s.f_bavail) * s.f_bsize;
}
int64_t totalSpace(const struct statfs &s) {
    return int64_t(s.f_blocks) * s.f_bsize;
}
FD privateDir(int parent, const string &name) {
    if (mkdirat(parent, name.c_str(), 0700) && errno != EEXIST)
        systemError("Create " + name);
    FD fd(openat(parent, name.c_str(), dirFlags), "Open " + name);
    auto s = fd.stat();
    require(s.st_uid == getuid() && !(s.st_mode & 0077), EACCES, "Use a private HOT subfolder for " + name);
    return fd;
}
void enumerate(int dir, const std::function<void(const dirent &)> &visit) {
    FD view(openat(dir, ".", dirFlags), "Open directory view");
    int copy = dup(view.get());
    if (copy < 0)
        systemError("Open directory stream");
    DIR *stream = fdopendir(copy);
    if (!stream) {
        int code = errno;
        close(copy);
        systemError("Read directory", code);
    }
    Finally release([&] { closedir(stream); });
    for (;;) {
        errno = 0;
        auto *ent = readdir(stream);
        if (!ent) {
            if (errno)
                systemError("Read directory");
            break;
        }
        string name(ent->d_name);
        if (name != "." && name != "..")
            visit(*ent);
    }
}

Cold::Cold(const string &path) {
    if (path.empty())
        return;
    root = FD(open(path.c_str(), dirFlags), "Open COLD");
    device = root.stat().st_dev;
    smb = string(root.space().f_fstypename) == "smbfs";
    connected = true;
}
void Cold::restore(Cold &replacement) {
    root = std::move(replacement.root);
    device = replacement.device;
    smb = replacement.smb;
    connected = true;
}
string Cold::nativeName(const string &name) const {
    auto checked = nameOf(name);
    // smbfs returns decomposed names from readdir. Using the composed
    // spelling in *at() can work briefly in the name cache, then fail.
    return smb ? normalize(checked, false, kCFStringNormalizationFormD) : checked;
}
FD Cold::dir(const string &relative) const {
    require(online(), ENETDOWN, "NAS offline. Only locally stored data is available");
    FD current(fcntl(root.get(), F_DUPFD_CLOEXEC, 0), "Reference COLD root");
    for (size_t i = 0; i < relative.size();) {
        auto end = relative.find('/', i);
        string part = nativeName(relative.substr(i, end - i));
        current = FD(openat(current.get(), part.c_str(), dirFlags), "Open COLD folder " + part);
        require(current.stat().st_dev == device, EXDEV, "Nested volumes are not supported");
        if (end == string::npos)
            break;
        i = end + 1;
    }
    return current;
}
FD Cold::openFile(const string &path) const {
    auto folder = dir(parentOf(path));
    auto name = nativeName(baseOf(path));
    FD fd(openat(folder.get(), name.c_str(), readFlags), "Open COLD file " + name);
    auto s = fd.stat();
    require(s.st_dev == device && S_ISREG(s.st_mode), EACCES,
            "Only ordinary files on the COLD volume are allowed");
    return fd;
}
struct stat Cold::stat(const string &path) const {
    require(online(), ENETDOWN, "NAS offline");
    if (path.empty())
        return root.stat();
    require(!privateMetadata(path), ENOENT, "Mac metadata stays on this computer");
    auto folder = dir(parentOf(path));
    auto name = nativeName(baseOf(path));
    struct stat s{};
    if (fstatat(folder.get(), name.c_str(), &s, AT_SYMLINK_NOFOLLOW))
        systemError("Find " + path);
    require(s.st_dev == device && (S_ISDIR(s.st_mode) || S_ISREG(s.st_mode)), EACCES,
            "Unsupported file or link");
    return s;
}
std::optional<struct stat> Cold::maybe(const string &path) const {
    try {
        return stat(path);
    } catch (const Error &e) {
        if (e.code == ENOENT)
            return {};
        throw;
    }
}
void Cold::confirm(const string &path, const FD &file, const string &expected) const {
    require(version(file.stat()) == expected && version(stat(path)) == expected, ESTALE,
            "COLD changed while reading " + path);
}
} // namespace vsfs
