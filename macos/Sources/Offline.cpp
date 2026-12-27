#include "ReadGuard.hpp"
#include <CoreFoundation/CoreFoundation.h>
#include <NetFS/NetFS.h>
#include <arpa/inet.h>
#include <cstring>
#include <future>
#include <sstream>
#include <memory>

namespace vsfs {
using namespace std::chrono_literals;
namespace {
enum class Reason { waiting, verifying, signIn, wrongShare };

bool safeFolder(const string &path, const string &root) {
    return root.starts_with("/Volumes/") && root.size() > 9 && root.find('/', 9) == string::npos &&
           (path == root || path.starts_with(root + "/"));
}

string originOf(const string &identity) {
    auto end = identity.find('\n', 6);
    if (!identity.starts_with("smbfs\n") || end == string::npos)
        return {};
    auto origin = identity.substr(6, end - 6);
    if (origin.starts_with("//"))
        origin.erase(0, 2);
    return origin;
}

// Only reconnect the previously mounted private SMB endpoint. No user,
// password or credential goes into the profile, index, command line or log.
string reconnectURL(const string &identity, const string &mount, const string &path) {
    if (!safeFolder(path, mount))
        return {};
    auto origin = originOf(identity);
    auto slash = origin.find('/');
    if (slash == string::npos || !slash || slash > 253)
        return {};
    auto host = origin.substr(0, slash);
    auto share = origin.substr(slash + 1);
    if (share.empty() || share.size() > 255 || share == "." || share == ".." ||
        share.find_first_of("\\/\r\n@") != string::npos || share.find('\0') != string::npos ||
        host.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789.-_") !=
            string::npos)
        return {};
    in_addr ip{};
    if (inet_pton(AF_INET, host.c_str(), &ip) == 1) {
        auto n = ntohl(ip.s_addr);
        if ((n >> 24) != 10 && (n >> 20) != 0xac1 && (n >> 16) != 0xc0a8)
            return {};
    } else {
        auto local = folded(host);
        if (!local.ends_with(".local") && !local.ends_with(".local."))
            return {};
    }
    string result = "smb://" + host + "/";
    constexpr char digits[] = "0123456789ABCDEF";
    for (unsigned char c : share) {
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') ||
            c == '-' || c == '.' || c == '_') {
            result += c;
        } else {
            result += '%';
            result += digits[c >> 4];
            result += digits[c & 15];
        }
    }
    return result;
}

int mountSaved(const string &url) {
    CFURLRef target = CFURLCreateWithBytes(nullptr, reinterpret_cast<const UInt8 *>(url.data()),
                                           url.size(), kCFStringEncodingUTF8, nullptr);
    if (!target)
        return EINVAL;
    Finally releaseURL([&] { CFRelease(target); });
    auto opts = CFDictionaryCreateMutable(nullptr, 0, &kCFTypeDictionaryKeyCallBacks,
                                          &kCFTypeDictionaryValueCallBacks);
    if (!opts)
        return ENOMEM;
    Finally releaseOptions([&] { CFRelease(opts); });
    CFDictionarySetValue(opts, kNAUIOptionKey, kNAUIOptionNoUI);
    CFArrayRef paths = nullptr;
    int result = NetFSMountURLSync(target, nullptr, nullptr, nullptr, opts, nullptr, &paths);
    if (paths)
        CFRelease(paths);
    return result;
}

// Keep the original share identity check. A path reused for a replacement
// folder must also fail even if its spelling and NAS name are identical.
string anchor(const struct stat &root, const struct statfs &fs) {
    string source = fs.f_mntfromname;
    auto at = source.find('@');
    string account = at == string::npos ? "" : source.substr(0, at);
    return sha(account + "\n" + std::to_string(root.st_ino) + "\n" +
               std::to_string(root.st_birthtimespec.tv_sec) + "\n" +
               std::to_string(root.st_birthtimespec.tv_nsec));
}

string checkedIdentity(const string &path, const struct stat &root, const struct statfs &fs, bool local) {
    auto identity = sourceIdentity(path, fs);
    if (local && (fs.f_flags & MNT_LOCAL))
        identity += "\n" + std::to_string(root.st_ino);
    return identity;
}

struct Probe {
    std::shared_ptr<Cold> candidate;
    struct stat root {};
    struct statfs space {};
    Reason reason = Reason::waiting;
    bool attempted = false;
};

Probe probeFolder(const string &path, const string &identity, const string &expected,
                  const string &mount, const string &url, bool local, bool tryMount) {
    Probe p;
    try {
        if (!local && !isMounted(mount)) {
            if (!tryMount || url.empty())
                return p;
            p.attempted = true;
            auto result = mountSaved(url);
            if (result && result != EEXIST) {
                if (result == EAUTH || result == EACCES || result == EPERM || result == -5997)
                    p.reason = Reason::signIn;
                return p;
            }
            if (!isMounted(mount))
                return p;
        }
        if (canonical(path) != path) {
            p.reason = Reason::wrongShare;
            return p;
        }
        auto candidate = std::make_shared<Cold>(path);
        p.space = FD(fcntl(candidate->fd(), F_DUPFD_CLOEXEC, 0)).space();
        p.root = candidate->stat("");
        if ((!local && (string(p.space.f_fstypename) != "smbfs" || mount != p.space.f_mntonname ||
                        (p.space.f_flags & MNT_LOCAL))) ||
            checkedIdentity(path, p.root, p.space, local) != identity || anchor(p.root, p.space) != expected) {
            p.reason = Reason::wrongShare;
            return p;
        }
        if (totalSpace(p.space) > 0)
            p.candidate = std::move(candidate);
    } catch (const Error &e) {
        if (e.code == EAUTH || e.code == EACCES || e.code == EPERM)
            p.reason = Reason::signIn;
        else if (e.code == ELOOP || e.code == EXDEV || e.code == ENOTDIR)
            p.reason = Reason::wrongShare;
    }
    return p;
}

struct stat decodeMetadata(const string &stamp, int64_t mode, int64_t changed, int64_t nsec) {
    struct stat s {};
    std::istringstream input(stamp);
    char a, b, c, d, e;
    input >> s.st_ino >> a >> s.st_size >> b >> s.st_mtimespec.tv_sec >> c >> s.st_mtimespec.tv_nsec >>
        d >> s.st_birthtimespec.tv_sec >> e >> s.st_birthtimespec.tv_nsec;
    s.st_mode = static_cast<mode_t>(mode);
    s.st_ctimespec = {changed, static_cast<long>(nsec)};
    require(!input.fail() && version(s) == stamp && (S_ISREG(s.st_mode) || S_ISDIR(s.st_mode)) &&
                s.st_size >= 0 && s.st_size <= maxFile && s.st_mtimespec.tv_nsec >= 0 &&
                s.st_mtimespec.tv_nsec < 1000000000 && s.st_birthtimespec.tv_nsec >= 0 &&
                s.st_birthtimespec.tv_nsec < 1000000000 && nsec >= 0 && nsec < 1000000000,
            EIO, "Invalid cached file metadata");
    return s;
}

void storeSpace(Database &db, const string &key, const string &mount, const struct statfs &fs) {
    db.query("INSERT OR REPLACE INTO offline_volume VALUES(1,?,?,?,?,?,?,?,?)", [&](auto &q) {
        q.bind(1, key).bind(2, mount).bind(3, fs.f_bsize).bind(4, fs.f_blocks).bind(5, fs.f_bfree)
            .bind(6, fs.f_bavail).bind(7, fs.f_files).bind(8, fs.f_ffree).next();
    });
}
} // namespace

bool disconnected(int n) {
    switch (n) {
    case ENETDOWN: case ENETUNREACH: case EHOSTDOWN: case EHOSTUNREACH: case ENETRESET:
    case ETIMEDOUT: case ECONNABORTED: case ECONNREFUSED: case ECONNRESET: case ENOTCONN:
    case EPIPE: case EBADF: case ENXIO: case ENODEV: case ESHUTDOWN: case EIO:
        return true;
    default:
        return false;
    }
}

struct Recovery {
    bool enabled = false, local = false;
    string identity, key, mount, url;
    std::mutex spaceLock;
    struct statfs space {};
    std::atomic<Reason> reason{Reason::waiting};
    std::atomic<int64_t> reconnects{0};
    Clock::time_point next{}, nextMount{}, started{}, saved{}, checkMount{};
    bool startedOnline = false;
    // Keep at most one superseded check. A hung SMB call may outlive the
    // old mount, so let a fresh descriptor prove the new session independently.
    std::future<Probe> probe, abandoned;
    bool mayMount = false, oldMountPending = false;
    unsigned attempts = 0;
};

// An offline start requires a private, already initialized HOT folder and
// an exact path binding. A disconnected NAS cannot create a new library.
string offlineIdentity(const Config &cfg) {
    auto path = cfg.hot + "/.vsfs-mac/index.sqlite";
    if (access(path.c_str(), F_OK) || cfg.cold.starts_with("nfs://"))
        return {};
    try {
        FD hot(open(cfg.hot.c_str(), dirFlags));
        auto s = hot.stat();
        auto volume = hot.space();
        if (s.st_uid != getuid() || (s.st_mode & 0022) || !(volume.f_flags & MNT_LOCAL) ||
            string(volume.f_fstypename) != "apfs")
            return {};
        FD home(openat(hot.get(), ".vsfs-mac", dirFlags));
        if (home.stat().st_uid != getuid() || (home.stat().st_mode & 0077))
            return {};
        Database db(path, true);
        string identity;
        db.query("SELECT root,mount FROM source JOIN offline_volume USING(id) WHERE id=1", [&](auto &q) {
            if (!q.next())
                return;
            auto value = q.text(0);
            if (value.starts_with("smbfs\n") && safeFolder(cfg.cold, q.text(1)) &&
                value.ends_with("\n" + cfg.cold) && !originOf(value).empty())
                identity = value;
            else if (cfg.fixture && value.starts_with("apfs\n") &&
                     value.find("\n" + cfg.cold + "\n") != string::npos)
                identity = value;
        });
        return identity;
    } catch (const Error &) {
        return {};
    }
}

struct PreparedRoot {
    Probe proof;
};

// Resume only a previously verified binding. When the share is still listed
// but the kernel is waiting on the server, no main-thread SMB calls are needed.
// The exact descriptor that passed the check becomes the active root.
string resumeRoot(Config &cfg) {
    auto identity = offlineIdentity(cfg);
    if (identity.empty())
        return {};
    string key, mount;
    Database db(cfg.hot + "/.vsfs-mac/index.sqlite", true);
    db.query("SELECT anchor,mount FROM offline_volume WHERE id=1", [&](auto &q) {
        require(q.next(), EIO, "Missing offline binding");
        key = q.text(0);
        mount = q.text(1);
    });
    auto local = cfg.fixture && identity.starts_with("apfs\n");
    if (!local && !isMounted(mount)) {
        cfg.offlineStart = true;
        return identity;
    }
    try {
        // Limit detached work across repeated restart attempts.
        static auto starts = std::make_shared<std::atomic<unsigned>>(0);
        auto proof = boundedRead(starts, 2s, [path = cfg.cold, identity, key, mount, local] {
            return probeFolder(path, identity, key, mount, "", local, false);
        });
        cfg.offlineStart = !proof.candidate;
        cfg.prepared = std::make_shared<PreparedRoot>(PreparedRoot{std::move(proof)});
    } catch (const Error &e) {
        if (!disconnected(e.code))
            throw;
        cfg.offlineStart = true;
    }
    return identity;
}

void verifyAnchor(Database &db, const string &path) {
    bool known = false;
    db.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='offline_volume'",
             [&](auto &q) { known = q.next(); });
    if (!known)
        return;
    db.query("SELECT anchor,mount FROM offline_volume WHERE id=1", [&](auto &q) {
        if (!q.next())
            return;
        FD folder(open(path.c_str(), dirFlags), "Check original NAS folder");
        auto fs = folder.space();
        require(q.text(0) == anchor(folder.stat(), fs) && q.text(1) == fs.f_mntonname,
                EXDEV, "The original NAS folder is not mounted. HOT has been preserved");
    });
}

void Library::prepareRecovery(const string &identity) {
    recovery = std::make_shared<Recovery>();
    auto &r = *recovery;
    r.identity = identity;
    r.local = cfg.fixture && identity.starts_with("apfs\n");
    r.enabled = r.local || (identity.starts_with("smbfs\n") && cfg.remoteURL.empty());
    if (!r.enabled) {
        capacity();
        return;
    }
    cold.boundReads();
    db.query("SELECT anchor,mount,bsize,blocks,free,available,files,ffree FROM offline_volume WHERE id=1",
             [&](auto &q) {
        if (!q.next())
            return;
        r.key = q.text(0);
        r.mount = q.text(1);
        require(r.key.size() == 64 && q.number(2) > 0 && q.number(2) <= 1 << 26 &&
                    q.number(3) > 0 && q.number(3) <= INT64_MAX / q.number(2) &&
                    q.number(4) >= 0 && q.number(4) <= q.number(3) &&
                    q.number(5) >= 0 && q.number(5) <= q.number(3),
                EIO, "Invalid saved COLD capacity");
        r.space.f_bsize = q.number(2);
        r.space.f_blocks = q.number(3);
        r.space.f_bfree = q.number(4);
        r.space.f_bavail = q.number(5);
        r.space.f_files = q.number(6);
        r.space.f_ffree = q.number(7);
    });
    if (cfg.offlineStart) {
        require(!r.key.empty() && (r.local || safeFolder(cfg.cold, r.mount)), ENODEV,
                "Connect this library once before mounting offline");
        r.nextMount = Clock::now() + 2s;
        if (cfg.prepared)
            r.reason = cfg.prepared->proof.reason;
    } else {
        if (cfg.prepared)
            cold.restore(*cfg.prepared->proof.candidate);
        auto info = cfg.prepared ? cfg.prepared->proof.root : cold.stat("");
        auto fs = cfg.prepared ? cfg.prepared->proof.space : FD(fcntl(cold.fd(), F_DUPFD_CLOEXEC, 0)).space();
        require(checkedIdentity(cfg.cold, info, fs, r.local) == identity, EXDEV, "COLD changed during mount");
        const bool first = r.key.empty();
        require(first || (r.key == anchor(info, fs) && r.mount == fs.f_mntonname),
                EXDEV, "The original NAS folder is not mounted. HOT has been preserved");
        r.key = anchor(info, fs);
        r.mount = fs.f_mntonname;
        r.space = fs;
        db.transaction([&] {
            storeSpace(db, r.key, r.mount, fs);
            saveMetadata("", info);
            // Upgrade existing clean blocks without fetching file data or
            // traversing COLD. A newer observed generation wins on the next check.
            if (first) {
                db.query("SELECT r.path,r.stamp FROM ranges r JOIN objects o USING(key) "
                         "ORDER BY o.touched,o.rowid", [&](auto &q) {
                    string last;
                    while (q.next()) {
                        auto path = q.text(0);
                        auto stamp = q.text(1);
                        if (path.empty() || privateMetadata(path) || last == path + '\0' + stamp)
                            continue;
                        auto item = decodeMetadata(stamp, S_IFREG | 0600, 0, 0);
                        item.st_ctimespec = item.st_mtimespec;
                        saveMetadata(path, item);
                        last = path + '\0' + stamp;
                    }
                });
            }
        });
        r.saved = Clock::now();
    }
    cfg.prepared.reset();
    if (!r.local)
        r.url = reconnectURL(identity, r.mount, cfg.cold);
    coldTotal = totalSpace(r.space);
    coldFree = freeSpace(r.space);
}

void Library::saveMetadata(const string &path, const struct stat &s) {
    if (!recovery->enabled || (!path.empty() && privateMetadata(path)))
        return;
    auto stamp = version(s);
    auto key = folded(path);
    bool present = false, same = false;
    db.query("SELECT path,stamp,mode FROM offline_nodes WHERE name=?", [&](auto &q) {
        present = q.bind(1, key).next();
        same = present && q.text(0) == path && q.text(1) == stamp && q.number(2) == s.st_mode;
    });
    if (same)
        return;
    // Direct opens need their parent chain even if Finder never listed it.
    if (!present && !path.empty()) {
        auto parent = parentOf(path);
        while (!parent.empty() && parent != "/") {
            auto folder = s;
            folder.st_mode = S_IFDIR | 0700;
            folder.st_size = 4096;
            db.query("INSERT OR IGNORE INTO offline_nodes VALUES(?,?,?,?,?,?,?)", [&](auto &q) {
                q.bind(1, folded(parent)).bind(2, parent).bind(3, folded(parentOf(parent)))
                    .bind(4, version(folder)).bind(5, folder.st_mode).bind(6, folder.st_ctimespec.tv_sec)
                    .bind(7, folder.st_ctimespec.tv_nsec).next();
            });
            parent = parentOf(parent);
        }
    }
    db.query("INSERT OR REPLACE INTO offline_nodes VALUES(?,?,?,?,?,?,?)", [&](auto &q) {
        q.bind(1, key).bind(2, path).bind(3, path.empty() ? "" : folded(parentOf(path)))
            .bind(4, stamp).bind(5, s.st_mode).bind(6, s.st_ctimespec.tv_sec)
            .bind(7, s.st_ctimespec.tv_nsec).next();
    });
}

void Library::removeMetadata(const string &path) {
    if (!recovery->enabled || path.empty() || privateMetadata(path))
        return;
    invalidate(path);
    auto key = folded(path);
    // Also remove descendants of a removed or inaccessible directory.
    db.query("DELETE FROM offline_nodes WHERE name=? OR (name>=? AND name<?)", [&](auto &q) {
        q.bind(1, key).bind(2, key + "/").bind(3, key + "0").next();
    });
}

std::optional<struct stat> Library::savedMetadata(const string &path, string *spelling) {
    std::optional<struct stat> result;
    if (!recovery->enabled || (!path.empty() && privateMetadata(path)))
        return result;
    db.query("SELECT path,stamp,mode,changed,nanos FROM offline_nodes WHERE name=?", [&](auto &q) {
        if (q.bind(1, folded(path)).next()) {
            require(folded(q.text(0)) == folded(path), EIO, "Unexpected offline path");
            result = decodeMetadata(q.text(1), q.number(2), q.number(3), q.number(4));
            if (spelling)
                *spelling = q.text(0);
        }
    });
    return result;
}

bool Library::tracksOffline() const { return recovery->enabled; }

void Library::lostCold(int error) {
    if (recovery->enabled && disconnected(error))
        cold.offline();
}

std::optional<struct stat> Library::published(const string &path) {
    if (cold.online()) {
        std::optional<struct stat> result;
        try {
            result = cold.reading([path](const Cold &source) { return source.maybe(path); });
        } catch (const Error &e) {
            lostCold(e.code);
            if (cold.online()) {
                if (e.code == EACCES || e.code == EPERM || e.code == ELOOP)
                    removeMetadata(path);
                throw;
            }
        }
        if (cold.online()) {
            if (result) {
                saveMetadata(path, *result);
                if (S_ISREG(result->st_mode))
                    remember(path, *result);
            } else
                removeMetadata(path);
            return result;
        }
    }
    return savedMetadata(path);
}

struct statfs Library::capacity() const {
    if (recovery->enabled) {
        std::lock_guard guard(recovery->spaceLock);
        return recovery->space;
    }
    struct statfs fs {};
    if (fstatfs(cold.fd(), &fs))
        systemError("Read COLD capacity");
    coldFree = freeSpace(fs);
    coldTotal = totalSpace(fs);
    return fs;
}

string Library::recoveryStatus() const {
    auto &r = *recovery;
    if (!r.enabled)
        return {};
    string code = "online";
    const bool online = cold.online();
    if (!online) {
        switch (r.reason.load()) {
        case Reason::wrongShare: code = "differentLibrary"; break;
        case Reason::signIn: code = "signIn"; break;
        case Reason::verifying: code = "reconnecting"; break;
        default: code = "offline";
        }
    }
    std::ostringstream result;
    result << ",\"canResumeOffline\":true,\"coldOnline\":" << (online ? "true" : "false")
           << ",\"coldState\":" << quote(code) << ",\"reconnects\":" << r.reconnects;
    if (!online && !r.url.empty() && code != "differentLibrary")
        result << ",\"reconnectURL\":" << quote(r.url);
    return result.str();
}

void Library::pollStorage() {
    auto &r = *recovery;
    if (!r.enabled)
        return;
    auto now = Clock::now();
    if (!r.local && cold.online() && now >= r.checkMount) {
        r.checkMount = now + 500ms;
        if (!isMounted(r.mount)) {
            cold.offline();
            r.nextMount = now + 2s;
            r.next = now;
        }
    }
    if (!cold.online() && cache->peer.active()) {
        std::unique_lock publishing(publisherLock, std::try_to_lock);
        std::unique_lock guard(tree, std::try_to_lock);
        if (publishing && guard)
            cache->peer.stop();
    }
    if (r.abandoned.valid() && r.abandoned.wait_for(0ms) == std::future_status::ready) {
        r.abandoned = {};
        r.oldMountPending = false;
    }
    if (r.probe.valid()) {
        if (r.probe.wait_for(0ms) != std::future_status::ready) {
            if (now - r.started >= 2s)
                cold.offline();
            if (now - r.started >= 4s && !r.abandoned.valid()) {
                r.abandoned = std::move(r.probe);
                r.oldMountPending = r.mayMount;
                r.next = now;
            }
            return;
        }
        r.next = now + 2s;
        auto p = r.probe.get();
        // A request begun before a lost connection is not proof of a new one.
        // Also discard a result if the app was asleep while it was outstanding.
        if (p.attempted && now - r.started > 4s && !p.candidate)
            r.nextMount = now + std::chrono::seconds(std::min(60U, 5U << std::min(4U, r.attempts++)));
        if ((r.startedOnline && !cold.online()) || now - r.started > 4s) {
            r.next = now;
            cold.offline();
            return;
        }
        if (!p.candidate) {
            cold.offline();
            if (p.reason != Reason::waiting || r.reason != Reason::signIn)
                r.reason = p.reason;
            if (p.attempted) {
                unsigned delay = std::min(60U, 5U << std::min(4U, r.attempts++));
                r.nextMount = now + std::chrono::seconds(delay);
            }
            return;
        }
        bool newSession = !cold.online() || std::memcmp(&r.space.f_fsid, &p.space.f_fsid, sizeof(fsid_t)) != 0;
        if (newSession) {
            cold.offline();
            // Switch roots only between requests. A blocked upload must not
            // delay normal HOT work or prevent noticing a failed probe.
            std::unique_lock publishing(publisherLock, std::try_to_lock);
            std::unique_lock guard(tree, std::try_to_lock);
            if (!guard || !publishing) {
                r.next = now + 300ms;
                return;
            }
            cache->peer.stop();
            db.transaction([&] {
                storeSpace(db, r.key, r.mount, p.space);
                saveMetadata("", p.root);
            });
            r.saved = now;
            {
                std::lock_guard recentGuard(recentLock);
                recent.clear();
            }
            observations.clear();
            watchCursor.clear();
            for (auto &[key, pending] : overlay) {
                pending.attempts = 0;
                pending.retry = {};
                pending.observed.clear();
            }
            cold.restore(*p.candidate);
            ++r.reconnects;
            cache->peer.start(cfg, db);
        }
        r.reason = Reason::waiting;
        r.attempts = 0;
        r.nextMount = {};
        if (now - r.saved > 1min && (freeSpace(p.space) != coldFree.load() || totalSpace(p.space) != coldTotal.load())) {
            storeSpace(db, r.key, r.mount, p.space);
            r.saved = now;
        }
        {
            std::lock_guard spaceGuard(r.spaceLock);
            r.space = p.space;
        }
        coldFree = freeSpace(p.space);
        coldTotal = totalSpace(p.space);
    }
    if (now < r.next)
        return;
    // Only one probe at a time. This worker owns its arguments and never
    // keeps the drive or database alive after eject, even if SMB hangs.
    r.started = now;
    r.startedOnline = cold.online();
    bool attempt = !r.startedOnline && now >= r.nextMount && !r.url.empty() && !r.oldMountPending;
    r.mayMount = attempt;
    if (attempt && r.reason == Reason::waiting)
        r.reason = Reason::verifying;
    std::packaged_task<Probe()> job([path = cfg.cold, identity = r.identity, expected = r.key,
                                     mount = r.mount, url = r.url, local = r.local, attempt] {
        return probeFolder(path, identity, expected, mount, url, local, attempt);
    });
    auto future = job.get_future();
    auto request = std::make_unique<std::packaged_task<Probe()>>(std::move(job));
    dispatch_async_f(dispatch_get_global_queue(QOS_CLASS_UTILITY, 0), request.release(),
                     [](void *context) {
                         std::unique_ptr<std::packaged_task<Probe()>> task(
                             static_cast<std::packaged_task<Probe()> *>(context));
                         (*task)();
                     });
    r.probe = std::move(future);
}
} // namespace vsfs

