#include "Bridge.h"
#include "Storage.hpp"
#include <dlfcn.h>
#include <mach-o/dyld.h>

namespace vsfs {
namespace {
// Load the bundled, signed library only for an explicit pairing operation.
// The Go runtime must remain loaded until process exit.
struct API {
    using ID = int (*)(const char *, const char *, char *);
    using Start = uint64_t (*)(const char *, const char *, const char *, const char *, int);
    using Stop = void (*)(uint64_t);
    using Fetch = int (*)(uint64_t, const char *, uint64_t, uint64_t, uint64_t, uint64_t, void *, uint32_t);
    using Learn = void (*)(uint64_t, const char *, uint64_t, uint64_t, uint64_t, uint64_t, const char *,
                           const void *, uint32_t, uint64_t);
    using Restore = void (*)(uint64_t, const char *, const char *, const char *, const char *, uint64_t,
                             uint32_t);
    using Stats = int (*)(uint64_t, uint64_t *);
    using HAStart = uint64_t (*)(const char *, const char *, const char *, int);
    using HAEntry = int (*)(uint64_t, uint64_t, char *, char *, int64_t *, int64_t *);
    using HARead = int (*)(uint64_t, const char *, int64_t, void *, uint32_t);
    HAStart haStart = nullptr;
    HAEntry haEntry = nullptr;
    HARead haRead = nullptr;
    Stop haStop = nullptr;
    using HAStatus = int (*)(uint64_t, int64_t *, uint32_t);
    HAStatus haStats = nullptr;
    ID id = nullptr;
    Start start = nullptr;
    Stop stop = nullptr;
    Fetch fetch = nullptr;
    Learn learn = nullptr;
    Restore restore = nullptr;
    Stats stats = nullptr;
    API() {
        char path[PATH_MAX];
        uint32_t size = sizeof(path);
        if (_NSGetExecutablePath(path, &size))
            return;
        auto parent = parentOf(canonical(path));
        if (!parent.ends_with(".app/Contents/MacOS"))
            return;
        auto file = parentOf(parent) + "/Frameworks/libvsfspeer.dylib";
        void *lib = dlopen(file.c_str(), RTLD_LOCAL | RTLD_NOW | RTLD_FIRST);
        if (!lib)
            return;
        haStart = reinterpret_cast<HAStart>(dlsym(lib, "VsHAStart"));
        haEntry = reinterpret_cast<HAEntry>(dlsym(lib, "VsHAEntry"));
        haStop = reinterpret_cast<Stop>(dlsym(lib, "VsHAStop"));
        haRead = reinterpret_cast<HARead>(dlsym(lib, "VsHARead"));
        haStats = reinterpret_cast<HAStatus>(dlsym(lib, "VsHAStatus"));
        id = reinterpret_cast<ID>(dlsym(lib, "VsPeerID"));
        start = reinterpret_cast<Start>(dlsym(lib, "VsPeerStart"));
        stop = reinterpret_cast<Stop>(dlsym(lib, "VsPeerStop"));
        fetch = reinterpret_cast<Fetch>(dlsym(lib, "VsPeerFetch"));
        learn = reinterpret_cast<Learn>(dlsym(lib, "VsPeerLearn"));
        restore = reinterpret_cast<Restore>(dlsym(lib, "VsPeerRestore"));
        stats = reinterpret_cast<Stats>(dlsym(lib, "VsPeerStats"));
    }
};
const API &api() {
    static const API handle;
    return handle;
}
uint64_t ticks(timespec t) {
    if (t.tv_sec < 0 || t.tv_sec > 253402300799LL || t.tv_nsec < 0 || t.tv_nsec >= 1000000000)
        return 0;
    return (uint64_t(t.tv_sec) + 11644473600ULL) * 10000000 + uint64_t(t.tv_nsec) / 100;
}
} // namespace

Replicas::~Replicas() {
    if (session)
        api().haStop(session);
}
void Replicas::start(const Config &cfg) {
    if (cfg.replicas.empty() || !cfg.remoteURL.empty())
        return;
    const auto &p = api();
    if (p.haStart && p.haStop && p.haEntry && p.haRead && p.haStats)
        session = p.haStart(cfg.hot.c_str(), cfg.cold.c_str(), cfg.replicas.c_str(), cfg.fixture);
}
bool Replicas::entry(uint64_t index, ReplicaEntry &item) const {
    std::array<char, 4096> path{};
    std::array<char, 65> token{};
    if (!session || !api().haEntry(session, index, path.data(), token.data(), &item.size, &item.modified))
        return false;
    item.path = path.data();
    item.token = token.data();
    return item.token.size() == 64 && !item.path.empty() && item.size >= 0 && item.modified > 0;
}
bool Replicas::read(const string &token, int64_t offset, Bytes &data) const {
    return session && token.size() == 64 && data.size() <= blockBytes &&
           api().haRead(session, token.c_str(), offset, data.data(), uint32_t(data.size())) == 1;
}
std::array<int64_t, 22> Replicas::stats() const {
    std::array<int64_t, 22> counters{};
    if (session)
        api().haStats(session, counters.data(), uint32_t(counters.size()));
    return counters;
}

void Peer::start(const Config &cfg, Database &db) {
    if (cfg.peerID.empty() || !cfg.remoteURL.empty())
        return;
    const auto &p = api();
    if (!p.start || !p.stop || !p.fetch || !p.learn || !p.restore || !p.stats)
        return;
    auto objects = cfg.hot + "/.vsfs-mac/objects";
    session = p.start(cfg.hot.c_str(), cfg.cold.c_str(), objects.c_str(), cfg.peerID.c_str(), cfg.fixture);
    if (session) {
        db.query("SELECT r.path,r.stamp,o.key,o.digest,r.start,o.size FROM ranges r "
                 "JOIN objects o ON r.key=o.key WHERE NOT EXISTS "
                 "(SELECT 1 FROM peer_fills f WHERE f.key=r.key) ORDER BY o.touched DESC LIMIT 65536", [&](auto &q) {
            while (q.next()) {
                auto path = q.text(0);
                if (!privateMetadata(path) && q.number(4) >= 0 && q.number(5) > 0 && q.number(5) <= blockBytes)
                    p.restore(session, path.c_str(), q.text(1).c_str(), q.text(2).c_str(), q.text(3).c_str(),
                              q.number(4), uint32_t(q.number(5)));
            }
        });
    }
}

Peer::~Peer() { stop(); }
void Peer::stop() {
    if (session)
        api().stop(std::exchange(session, 0));
}

bool Peer::fetch(uint64_t session, const string &path, const struct stat &m, int64_t offset, Bytes &data) {
    return session && !privateMetadata(path) &&
           api().fetch(session, path.c_str(), m.st_size, ticks(m.st_mtimespec), ticks(m.st_birthtimespec),
                       offset, data.data(), uint32_t(data.size())) == 1;
}
void Peer::learn(const string &path, const struct stat &m, int64_t offset, const string &object,
                 const Bytes &data, uint64_t elapsed) const {
    if (session && !privateMetadata(path))
        api().learn(session, path.c_str(), m.st_size, ticks(m.st_mtimespec), ticks(m.st_birthtimespec),
                    offset, object.c_str(), data.data(), uint32_t(data.size()), elapsed);
}
std::array<uint64_t, 6> Peer::stats() const {
    std::array<uint64_t, 6> counters{};
    if (session)
        api().stats(session, counters.data());
    return counters;
}
} // namespace vsfs

extern "C" char *vsfs_peer_id(const char *hot, const char *cold) {
    try {
        auto fn = vsfs::api().id;
        char result[65]{};
        if (fn && hot && cold && hot[0] == '/' && cold[0] == '/' &&
            fn(vsfs::plannedPath(hot).c_str(), vsfs::canonical(cold).c_str(), result) == 1)
            return strdup(result);
    } catch (const std::exception &) {
    }
    return nullptr;
}
