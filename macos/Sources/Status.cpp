#include "Storage.hpp"
#include <sstream>
#include <set>

namespace vsfs {
static void appendPending(std::ostringstream &out, const Pending &p, int64_t size, const string &problem,
                          const string &root, int64_t delay = 0) {
    out << "{\"path\":" << quote(p.path) << ",\"size\":" << size
        << ",\"kind\":" << quote(p.directory ? "folder" : (p.base.empty() ? "new" : "edit")) << ",\"wait\":"
        << (delay ? std::max<int64_t>(
                        0, std::chrono::ceil<std::chrono::seconds>(p.eligible(delay) - Clock::now()).count())
                  : 0)
        << ",\"open\":" << (p.waitingForClose ? "true" : "false")
        << ",\"incomplete\":" << (p.incomplete ? "true" : "false") << ",\"problem\":"
        << quote(p.incomplete ? "Save failed. A fresh save will resume automatic sync." : problem)
        << ",\"hotFile\":" << quote(root + "/pending/" + p.id) << '}';
}
string Library::status(bool mounted, const string &message, bool ok) {
    std::shared_lock guard(tree);
    auto [bytes, blocks] = cache->usage();
    auto fs = hot.space();
    std::ostringstream out;
    out << "{\"ok\":" << (ok ? "true" : "false") << ",\"message\":" << quote(message)
        << ",\"mounted\":" << (mounted ? "true" : "false") << ",\"hotPath\":" << quote(cfg.hot)
        << ",\"coldPath\":" << quote(cfg.displayCold()) << ",\"mountPath\":" << quote(cfg.mount)
        << ",\"hotFree\":" << freeSpace(fs) << ",\"hotTotal\":" << totalSpace(fs)
        << ",\"cacheBytes\":" << bytes << ",\"cacheBlocks\":" << blocks << ",\"hits\":" << metrics.hits
        << ",\"fills\":" << metrics.fills << ",\"bypasses\":" << metrics.bypasses
        << ",\"activeFills\":" << metrics.activeFills << ",\"evicted\":" << metrics.evicted
        << ",\"coldRead\":" << metrics.coldRead << ",\"hotRead\":" << metrics.hotRead
        << ",\"staged\":" << metrics.staged << ",\"uploaded\":" << metrics.uploaded
        << ",\"reusedForEdit\":" << metrics.reusedForEdit << ",\"seeded\":" << metrics.seeded
        << ",\"conflicts\":" << conflicts.size() << ",\"name\":" << quote(baseOf(cfg.mount))
        << ",\"expirationSeconds\":" << cfg.expirationSeconds;
    out << recoveryStatus();
    if (!cfg.replicas.empty()) {
        auto counters = replicas.stats();
        int64_t approved = 0;
        if (replicas.active())
            db.query("SELECT count(*) FROM replica_files WHERE config=?",
                     [&](auto &q) { if (q.bind(1, replicaGroup).next()) approved = q.number(0); });
        out << ",\"haActive\":" << (replicas.active() ? "true" : "false")
            << ",\"haConfigured\":" << counters[0] << ",\"haOnline\":" << counters[1]
            << ",\"haAgreed\":" << counters[2] << ",\"haApproved\":" << approved
            << ",\"haRead\":" << counters[3] << ",\"haFailovers\":" << counters[4]
            << ",\"haErrors\":" << counters[5] << ",\"haNodes\":[";
        std::istringstream hosts(cfg.replicas);
        string line;
        static const char *const states[] = {"checking", "online", "offline", "stale"};
        for (size_t i = 0; i < 4 && std::getline(hosts, line); ++i) {
            if (i)
                out << ',';
            const auto pos = 6 + 4 * i;
            const auto code = counters[pos];
            const bool valid = counters[0] > int64_t(i) && code >= 0 && code < 4;
            out << "{\"address\":" << quote(line.substr(0, line.find('@')))
                << ",\"state\":" << quote(valid ? states[code] : "unavailable")
                << ",\"lastSeenSeconds\":" << (valid ? counters[pos + 1] : -1)
                << ",\"retrySeconds\":" << counters[pos + 2] << ",\"failures\":" << counters[pos + 3] << '}';
        }
        out << ']';
    }
    if (!cfg.peerID.empty()) {
        const auto peer = cache->peer.stats();
        out << ",\"peerActive\":" << (cache->peer.active() ? "true" : "false")
            << ",\"peerConnections\":" << peer[0] << ",\"peerRead\":" << peer[1]
            << ",\"peerServed\":" << peer[2] << ",\"peerMisses\":" << peer[3]
            << ",\"peerSkipped\":" << peer[4] << ",\"peerFailures\":" << peer[5];
    }
    // Report the last FSSTAT capacity, without blocking status or eject on
    // a remote filesystem that stopped responding.
    out << ",\"coldFree\":" << coldFree << ",\"coldTotal\":" << coldTotal << ",\"cacheLimit\":" << cfg.budget
        << ",\"reserve\":" << cfg.reserve << ",\"unindexed\":" << unindexed;
    out << ",\"syncDelaySeconds\":" << cfg.syncDelay << ",\"lastSync\":" << quote(lastSync)
        << ",\"lastPath\":" << quote(lastPath) << ",\"lastSyncTime\":" << lastSyncTime
        << ",\"published\":" << metrics.published << ",\"pulled\":" << metrics.pulled
        << ",\"archived\":" << metrics.archived << ",\"refreshed\":" << metrics.refreshed;
    {
        std::lock_guard guard(activityLock);
        out << ",\"direction\":" << quote(direction);
        out << ",\"syncing\":" << quote(syncingPath) << ",\"progress\":" << progress << ",\"goal\":" << goal;
    }
    out << ",\"pending\":[";
    int64_t pendingBytes = 0;
    bool comma = false;
    for (auto &[key, p] : overlay) {
        if (privateMetadata(p.path))
            continue;
        if (comma)
            out << ',';
        comma = true;
        auto it = conflicts.find(p.path);
        auto size = p.directory ? 0 : local(p).stat().st_size;
        pendingBytes += size;
        appendPending(out, p, size, it == conflicts.end() ? "" : it->second, cfg.hot + "/.vsfs-mac",
                      cfg.syncDelay);
    }
    out << "],\"pendingBytes\":" << pendingBytes << '}';
    return out.str();
}

string offlineStatus(const Config &cfg, const string &message, const struct statfs *cold) {
    string root = cfg.hot + "/.vsfs-mac";
    string path = root + "/index.sqlite";
    std::ostringstream out;
    out << "{\"ok\":true,\"mounted\":false,\"message\":" << quote(message)
        << ",\"hotPath\":" << quote(cfg.hot) << ",\"coldPath\":" << quote(cfg.displayCold())
        << ",\"mountPath\":" << quote(cfg.mount);
    struct statfs fs{};
    auto parent = cfg.hot;
    while (statfs(parent.c_str(), &fs) && errno == ENOENT && parent.size() > 1)
        parent = parentOf(parent);
    out << ",\"hotFree\":" << freeSpace(fs) << ",\"hotTotal\":" << totalSpace(fs);
    if (!cfg.cold.starts_with("nfs://") && !offlineIdentity(cfg).empty())
        out << ",\"canResumeOffline\":true";
    if (cold)
        out << ",\"coldFree\":" << freeSpace(*cold) << ",\"coldTotal\":" << totalSpace(*cold);
    int64_t bytes = 0, count = 0, dirty = 0, unindexed = 0;
    std::set<string> registered;
    out << ",\"pending\":[";
    if (access(path.c_str(), F_OK) == 0) {
        Database db(path, true);
        db.query("SELECT COALESCE(SUM(size),0),COUNT(*) FROM objects", [&](auto &q) {
            if (q.next()) {
                bytes = q.number(0);
                count = q.number(1);
            }
        });
        bool comma = false;
        std::set<string> incomplete;
        bool available = false;
        db.query("SELECT 1 FROM sqlite_master WHERE type='table' AND name='incomplete'",
                 [&](auto &q) { available = q.next(); });
        if (available)
            db.query("SELECT id FROM incomplete", [&](auto &q) {
                while (q.next())
                    incomplete.insert(q.text(0));
            });
        db.query("SELECT path,id,base,digest,directory FROM pending ORDER BY name", [&](auto &q) {
            while (q.next()) {
                Pending p{q.text(0), q.text(1), q.text(2), q.text(3), q.number(4) != 0};
                p.incomplete = incomplete.contains(p.id);
                registered.insert(p.id);
                if (privateMetadata(p.path))
                    continue;
                require(p.id.size() == 32 && p.id.find_first_not_of("0123456789abcdef") == string::npos, EIO,
                        "Unexpected pending ID");
                if (comma)
                    out << ',';
                comma = true;
                struct stat s{};
                auto missing = lstat((root + "/pending/" + p.id).c_str(), &s);
                auto n = p.directory ? 0 : s.st_size;
                appendPending(out, p, n, missing ? "HOT item missing" : "", root);
                dirty += n;
            }
        });
    } else if (errno != ENOENT)
        systemError("Read HOT status");
    int raw = open((root + "/pending").c_str(), dirFlags);
    if (raw >= 0) {
        FD files(raw);
        enumerate(files.get(), [&](const dirent &e) {
            if (!registered.contains(e.d_name))
                ++unindexed;
        });
    } else if (errno != ENOENT)
        systemError("Read pending HOT directory");
    out << "],\"unindexed\":" << unindexed << ",\"cacheBytes\":" << bytes << ",\"cacheBlocks\":" << count
        << ",\"pendingBytes\":" << dirty << '}';
    return out.str();
}
} // namespace vsfs
