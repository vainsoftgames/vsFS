#include "NFS.hpp"
#include <arpa/inet.h>
#include <cstring>
#include <iostream>
#include <mach-o/dyld.h>

namespace vsfs {
namespace {
constexpr uint64_t iconID = 1;
constexpr auto iconName = ".VolumeIcon.icns";
constexpr uint32_t nfsProgram = 100003, mountProgram = 100005;
constexpr uint32_t ioSize = 512 * 1024, maxIO = 1024 * 1024;
constexpr uint32_t badCookie = 10003, tooSmall = 10005, notSync = 10002;
uint64_t random64() {
    uint64_t n;
    arc4random_buf(&n, sizeof(n));
    return n | 1;
}
size_t padded(size_t n) {
    return (n + 3) & ~size_t(3);
}
struct Malformed {};
enum Procedure : uint32_t {
    Null = 0,
    GetAttr,
    SetAttr,
    Lookup,
    Access,
    ReadLink,
    Read,
    Write,
    Create,
    Mkdir,
    Symlink,
    Mknod,
    Remove,
    Rmdir,
    Rename,
    Link,
    Readdir,
    ReaddirPlus,
    FSStat,
    FSInfo,
    PathConf,
    Commit
};
uint32_t nfsCode(int err) {
    switch (err) {
    case EPERM:
        return 1;
    case ENOENT:
        return 2;
    case ENXIO:
        return 6;
    case EACCES:
    case ELOOP:
    case EBUSY:
        return 13;
    case EEXIST:
        return 17;
    case EXDEV:
        return 18;
    case ENODEV:
        return 19;
    case ENOTDIR:
        return 20;
    case EISDIR:
        return 21;
    case EINVAL:
        return 22;
    case EFBIG:
        return 27;
    case ENOSPC:
        return 28;
    case EROFS:
        return 30;
    case EMLINK:
        return 31;
    case ENAMETOOLONG:
        return 63;
    case ENOTEMPTY:
        return 66;
    case EDQUOT:
        return 69;
    case ESTALE:
        return 70;
    case EAGAIN:
        return notSync;
    case ENOTSUP:
        return 10004;
    case int(badCookie):
        return badCookie;
    case int(tooSmall):
        return tooSmall;
    default:
        return 5;
    }
}
} // namespace
class Input {
    const Bytes &data;
    size_t pos = 0;

  public:
    explicit Input(const Bytes &payload) : data(payload) {}
    const uint8_t *take(size_t n) {
        if (n > data.size() - pos)
            throw Malformed{};
        auto p = data.data() + pos;
        pos += n;
        return p;
    }
    uint32_t u32() {
        uint32_t v;
        memcpy(&v, take(4), 4);
        return ntohl(v);
    }
    uint64_t u64() {
        uint64_t upper = u32();
        return upper << 32 | u32();
    }
    bool flag() {
        auto v = u32();
        if (v > 1)
            throw Malformed{};
        return v;
    }
    Bytes blob(size_t limit) {
        auto n = u32();
        if (n > limit)
            throw Malformed{};
        auto p = take(padded(n));
        return Bytes(p, p + n);
    }
    string text(size_t limit = 1024) {
        auto n = u32();
        if (n > limit)
            throw Malformed{};
        return {reinterpret_cast<const char *>(take(padded(n))), n};
    }
    uint64_t handle(uint64_t session) {
        require(u32() == 16 && u64() == session, ESTALE, "Unknown mount generation");
        return u64();
    }
    timespec timeValue() {
        timespec t{time_t(u32()), long(u32())};
        if (t.tv_nsec >= 1000000000L)
            throw Malformed{};
        return t;
    }
    std::optional<timespec> timeChange() {
        switch (u32()) {
        case 0:
            return {};
        case 1: {
            timespec t{};
            clock_gettime(CLOCK_REALTIME, &t);
            return t;
        }
        case 2:
            return timeValue();
        default:
            throw Malformed{};
        }
    }
    Changes changes() {
        Changes c;
        if (flag())
            c.mode = u32();
        if (flag())
            require(u32() == getuid(), EPERM, "Ownership cannot be changed");
        if (flag())
            require(u32() == getgid(), EPERM, "Group cannot be changed");
        if (flag()) {
            auto size = u64();
            require(size <= maxFile, EFBIG, "File too large");
            c.size = size;
        }
        timeChange(); // atime is derived from the immutable source
        c.mtime = timeChange();
        return c;
    }
};
class Output {
  public:
    Bytes bytes;
    Output() { bytes.reserve(256); }
    Output &u32(uint32_t n) {
        uint32_t net = htonl(n);
        auto pos = bytes.size();
        bytes.resize(pos + 4);
        memcpy(bytes.data() + pos, &net, 4);
        return *this;
    }
    Output &u64(uint64_t n) { return u32(n >> 32).u32(n); }
    Output &blob(const void *data, size_t n) {
        u32(n);
        auto p = bytes.size();
        bytes.resize(p + padded(n));
        if (n)
            memcpy(bytes.data() + p, data, n);
        return *this;
    }
    Output &handle(uint64_t session, uint64_t id) { return u32(16).u64(session).u64(id); }
    Output &timeValue(timespec t) { return u32(std::clamp<time_t>(t.tv_sec, 0, UINT32_MAX)).u32(t.tv_nsec); }
    Output &attr(const Attr &a, uint64_t id) {
        u32(a.directory ? 2 : 1).u32(a.mode).u32(a.directory ? 2 : 1).u32(getuid()).u32(getgid());
        u64(a.size).u64(a.size).u64(0).u64(0x76734653).u64(id);
        return timeValue(a.modified).timeValue(a.modified).timeValue(a.changed);
    }
    Output &post(const Attr &a, uint64_t id) { return u32(1).attr(a, id); }
    Output &wcc(const Attr &a, uint64_t id) { return u32(0).post(a, id); }
    void error(uint32_t proc, int err) {
        u32(nfsCode(err));
        switch (proc) {
        case GetAttr:
            break;
        case Rename:
            u64(0).u64(0);
            break;
        case Link:
            u32(0).u64(0);
            break;
        case SetAttr:
        case Write:
        case Create:
        case Mkdir:
        case Symlink:
        case Mknod:
        case Remove:
        case Rmdir:
        case Commit:
            u64(0);
            break;
        default:
            u32(0);
            break;
        }
    }
};
Protocol::Protocol(Library &v) : library(v), session(random64()) {
    if (v.config().hidden)
        return;
    // The real .VolumeIcon.icns is excluded by nameOf() on both tiers.
    // Keep the bundle resource behind a synthetic file handle, outside
    // the cache, the sync engine and all mutable namespace operations.
    try {
        char path[PATH_MAX];
        uint32_t size = sizeof(path);
        if (_NSGetExecutablePath(path, &size))
            return;
        auto macOS = parentOf(canonical(path));
        if (!macOS.ends_with(".app/Contents/MacOS"))
            return;
        auto file = parentOf(macOS) + "/Resources/vsFS.icns";
        icon = FD(open(file.c_str(), readFlags), "Open drive icon");
        auto s = icon.stat();
        if (!S_ISREG(s.st_mode) || s.st_size < 8 || s.st_size > 8 * MiB)
            return;
        iconInfo.emplace(s);
        iconInfo->mode = 0400;
    } catch (const Error &e) {
        std::cerr << "vsFS drive icon: " << e.what() << '\n';
    }
}
uint64_t Protocol::idFor(const string &path) {
    std::lock_guard guard(nodes);
    auto key = folded(path);
    if (auto it = ids.find(key); it != ids.end())
        return it->second;
    auto id = ++nextId;
    ids[key] = id;
    paths[id] = path;
    return id;
}
string Protocol::pathFor(uint64_t id) {
    std::lock_guard guard(nodes);
    auto it = paths.find(id);
    require(it != paths.end(), ESTALE, "Unknown file handle");
    return it->second;
}
void Protocol::forget(const string &path) {
    std::lock_guard guard(nodes);
    auto it = ids.find(folded(path));
    if (it == ids.end())
        return;
    creates.erase(it->second);
    paths.erase(it->second);
    ids.erase(it);
}
void Protocol::moved(const string &from, const string &to) {
    if (folded(from) != folded(to))
        forget(to);
    std::lock_guard guard(nodes);
    auto a = folded(from);
    for (auto &[id, name] : paths) {
        auto key = folded(name);
        if (key == a || key.starts_with(a + "/")) {
            ids.erase(key);
            name = to + name.substr(from.size());
            ids[folded(name)] = id;
        }
    }
}
void Protocol::directory(Input &in, Output &out, uint64_t id, const string &path, bool plus) {
    auto cookie = in.u64(), verifier = in.u64();
    auto dirCount = in.u32();
    auto maximum = std::min<uint32_t>(plus ? in.u32() : dirCount, maxIO);
    auto a = library.info(path);
    require(a.directory, ENOTDIR, "Directory required");
    std::shared_ptr<Listing> page;
    if (!cookie) {
        page = std::make_shared<Listing>(Listing{id, library.list(path)});
        if (path.empty() && hasIcon())
            page->names.emplace_back(iconName);
        std::lock_guard guard(listingsLock);
        verifier = ++viewId;
        listings[verifier] = page;
        while (listings.size() > 64)
            listings.erase(listings.begin());
    } else {
        std::lock_guard guard(listingsLock);
        auto it = listings.find(verifier);
        require(it != listings.end() && it->second->directory == id, badCookie, "Directory listing expired");
        page = it->second;
    }
    auto &names = page->names;
    require(cookie <= names.size(), badCookie, "Invalid continuation");
    out.u32(0).post(a, id).u64(verifier);
    size_t directoryBytes = 0;
    auto start = cookie;
    while (cookie < names.size()) {
        auto &name = names[cookie];
        size_t n = 24 + padded(name.size());
        if (directoryBytes + n > dirCount || out.bytes.size() + n + (plus ? 8 : 0) + 8 > maximum)
            break;
        auto childId = path.empty() && name == iconName && hasIcon() ? iconID : idFor(childOf(path, name));
        out.u32(1).u64(childId).blob(name.data(), name.size()).u64(++cookie);
        // Attribute and handle fields are optional. Leave them absent to
        // avoid opening every file on a large remote share during ls.
        if (plus)
            out.u32(0).u32(0);
        directoryBytes += n;
    }
    require(cookie > start || cookie == names.size(), tooSmall, "Directory buffer too small");
    out.u32(0).u32(cookie == names.size());
    if (cookie == names.size() && start == 0) {
        std::lock_guard guard(listingsLock);
        listings.erase(verifier);
    }
}
void Protocol::operation(uint32_t proc, Input &in, Output &out) {
    if (proc == Null)
        return;
    if (proc == ReadLink || proc == Symlink || proc == Mknod || proc == Link)
        fail(ENOTSUP, "Links and devices are not supported");
    auto id = in.handle(session);
    if (id == iconID && iconInfo) {
        auto &a = *iconInfo;
        switch (proc) {
        case GetAttr:
            out.u32(0).attr(a, id);
            return;
        case Access:
            out.u32(0).post(a, id).u32(in.u32() & 1);
            return;
        case Read: {
            auto off = std::min<uint64_t>(in.u64(), a.size);
            Bytes data(std::min<uint64_t>({in.u32(), maxIO, uint64_t(a.size) - off}));
            readAll(icon.get(), data.data(), data.size(), off);
            out.u32(0).post(a, id).u32(data.size()).u32(off + data.size() == uint64_t(a.size))
                .blob(data.data(), data.size());
            return;
        }
        default:
            fail(EROFS, "The vsFS drive icon is read-only");
        }
    }
    auto path = pathFor(id);
    auto writableChild = [&](const string &base, const string &name) {
        // REMOVE may translate ENOENT to success on a retried RPC.
        require(!base.empty() || !hasIcon() || name.size() != strlen(iconName) || folded(name) != ".volumeicon.icns",
                EACCES, "The vsFS drive icon is read-only");
        return childOf(base, name);
    };
    switch (proc) {
    case GetAttr:
        out.u32(0).attr(library.info(path), id);
        break;
    case SetAttr: {
        auto c = in.changes();
        if (in.flag())
            c.guard = in.timeValue();
        out.u32(0).wcc(library.change(path, c), id);
        break;
    }
    case Lookup: {
        auto name = in.text();
        if (path.empty() && iconInfo && name.size() == strlen(iconName) && folded(name) == ".volumeicon.icns") {
            out.u32(0).handle(session, iconID).post(*iconInfo, iconID).u32(0);
            break;
        }
        auto child = name == "." ? path : name == ".." ? parentOf(path) : childOf(path, name);
        auto a = library.info(child);
        auto childId = idFor(child);
        out.u32(0).handle(session, childId).post(a, childId).u32(0);
        break;
    }
    case Access: {
        auto a = library.info(path);
        uint32_t allowed = a.directory ? 31 : 13 | ((a.mode & 0100) ? 32 : 0);
        out.u32(0).post(a, id).u32(in.u32() & allowed);
        break;
    }
    case Read: {
        auto off = in.u64();
        auto count = std::min(in.u32(), maxIO);
        require(off <= maxFile, EFBIG, "Invalid read offset");
        auto [attr, data] = library.read(path, off, count);
        out.u32(0)
            .post(attr, id)
            .u32(data.size())
            .u32(off + data.size() >= uint64_t(attr.size))
            .blob(data.data(), data.size());
        break;
    }
    case Write: {
        auto off = in.u64();
        auto count = in.u32(), stable = in.u32();
        auto data = in.blob(maxIO);
        require(off <= maxFile && count == data.size() && stable <= 2, EINVAL, "Invalid write parameters");
        auto a = library.write(path, off, data, stable != 0);
        out.u32(0).wcc(a, id).u32(count).u32(stable ? 2 : 0).u64(session);
        break;
    }
    case Create:
    case Mkdir: {
        auto child = writableChild(path, in.text());
        auto mode = proc == Mkdir ? 1 : in.u32();
        require(mode <= 2, EINVAL, "Unknown create mode");
        Changes changes;
        uint64_t verifier = 0;
        if (mode == 2)
            verifier = in.u64();
        else
            changes = in.changes();
        auto childId = idFor(child);
        bool repeated = mode == 2 && creates.contains(childId) && creates.at(childId) == verifier;
        auto a = repeated ? library.info(child) : library.create(child, proc == Mkdir, mode != 0, changes);
        if (mode == 2)
            creates[childId] = verifier;
        out.u32(0).u32(1).handle(session, childId).post(a, childId).u64(0);
        break;
    }
    case Remove:
    case Rmdir: {
        auto child = writableChild(path, in.text());
        library.remove(child, proc == Rmdir);
        forget(child);
        out.u32(0).u64(0);
        break;
    }
    case Rename: {
        auto from = writableChild(path, in.text());
        auto dest = pathFor(in.handle(session));
        auto to = writableChild(dest, in.text());
        library.move(from, to);
        moved(from, to);
        out.u32(0).u64(0).u64(0);
        break;
    }
    case Readdir:
    case ReaddirPlus:
        directory(in, out, id, path, proc == ReaddirPlus);
        break;
    case FSStat: {
        auto s = library.capacity();
        // The volume reports COLD. HOT admission is enforced at write time.
        out.u32(0)
            .post(library.info(path), id)
            .u64(totalSpace(s))
            .u64(uint64_t(s.f_bfree) * s.f_bsize)
            .u64(freeSpace(s))
            .u64(s.f_files)
            .u64(s.f_ffree)
            .u64(s.f_ffree)
            .u32(1);
        break;
    }
    case FSInfo:
        out.u32(0).post(library.info(path), id);
        for (int i = 0; i < 2; ++i)
            out.u32(maxIO).u32(ioSize).u32(4096);
        out.u32(32768).u64(maxFile).u32(0).u32(1).u32(8 | 16);
        break;
    case PathConf:
        out.u32(0).post(library.info(path), id).u32(1).u32(NAME_MAX).u32(1).u32(1).u32(1).u32(1);
        break;
    case Commit:
        in.u64();
        in.u32();
        out.u32(0).wcc(library.commit(path), id).u64(session);
        break;
    default:
        fail(ENOTSUP, "Unsupported NFS operation");
    }
}
Bytes Protocol::reply(const Bytes &packet) {
    if (packet.size() < 4)
        return {};
    Input in(packet);
    auto xid = in.u32();
    Output out;
    out.u32(xid).u32(1).u32(0).u32(0).u32(0); // accepted, AUTH_NONE verifier
    try {
        if (in.u32() != 0 || in.u32() != 2)
            throw Malformed{};
        auto program = in.u32(), version = in.u32(), proc = in.u32();
        auto auth = in.u32();
        auto credentials = in.blob(4096);
        in.u32();
        in.blob(4096);
        if (auth == 1) {
            Input c(credentials);
            c.u32();
            c.text(256);
            auto uid = c.u32();
            if (uid != getuid() && uid != 0) {
                Output denied;
                return denied.u32(xid).u32(1).u32(1).u32(1).u32(5).bytes;
            }
        } else if (proc != Null)
            throw Malformed{};
        if (program != nfsProgram && program != mountProgram)
            return out.u32(1).bytes;
        if (version != 3 && !(program == mountProgram && proc == 3))
            return out.u32(2).u32(3).u32(3).bytes;
        if (program == mountProgram) {
            if (proc == 0 || proc == 3)
                return out.u32(0).bytes;
            if (proc != 1)
                return out.u32(3).bytes;
            if (in.text() != "/" + nameOf(baseOf(library.config().mount)))
                return out.u32(0).u32(13).bytes;
            return out.u32(0).u32(0).handle(session, 2).u32(1).u32(1).bytes;
        }
        if (proc > Commit)
            return out.u32(3).bytes;
        bool exclusive = proc == Create || proc == Mkdir || proc == Remove || proc == Rmdir || proc == Rename;
        bool remember = exclusive || proc == SetAttr || proc == Write;
        std::unique_lock writer(namespaceLock, std::defer_lock);
        std::shared_lock reader(namespaceLock, std::defer_lock);
        if (exclusive)
            writer.lock();
        else
            reader.lock();
        string request;
        if (remember) {
            request = sha(packet.data(), packet.size());
            std::lock_guard guard(recentLock);
            auto it = mutations.find(xid);
            if (it != mutations.end() && it->second.request == request)
                return it->second.reply;
        }
        out.u32(0);
        auto start = out.bytes.size();
        try {
            operation(proc, in, out);
        } catch (const Error &e) {
            out.bytes.resize(start);
            out.error(proc, e.code);
            if (e.code != ENOENT && e.code != EEXIST && e.code != ENOTSUP && e.code != EACCES)
                std::cerr << "vsFS NFS " << proc << ": " << e.what() << '\n';
        }
        if (remember) {
            std::lock_guard guard(recentLock);
            if (!mutations.contains(xid))
                order.push_back(xid);
            mutations[xid] = {std::move(request), out.bytes};
            if (order.size() > 512) {
                mutations.erase(order.front());
                order.pop_front();
            }
        }
    } catch (const Malformed &) {
        out.bytes.resize(20);
        out.u32(4); // GARBAGE_ARGS
    } catch (const std::exception &e) {
        out.bytes.resize(20);
        out.u32(5);
        std::cerr << "vsFS RPC: " << e.what() << '\n';
    }
    return std::move(out.bytes);
}
} // namespace vsfs
