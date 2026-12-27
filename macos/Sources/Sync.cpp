#include "Storage.hpp"
#include <libproc.h>
#include <sstream>

namespace vsfs {
namespace {
bool openForUse(const string &path) {
    // NFSv3 does not have OPEN/CLOSE notifications. Ask macOS about
    // references to just this file for this user. Watchers are excluded.
    // Never hold a library lock here: the kernel can call us back to stat.
    pid_t reference = 0;
    return proc_listpidspath(PROC_UID_ONLY, getuid(), path.c_str(), PROC_LISTPIDSPATH_EXCLUDE_EVTONLY,
                             &reference, sizeof(reference)) > 0;
}
bool manifest(const Pending &p) {
    return !p.directory && ("/" + folded(p.path)).find("/manifests/") != string::npos;
}
} // namespace
string SyncResult::summary() const {
    std::ostringstream out;
    out << "Sent " << sent << " to COLD. Received " << pulled << " from COLD.";
    if (skipped)
        out << " " << skipped << " still in use or waiting.";
    if (!problems.empty())
        out << " " << problems.front();
    return out.str();
}
void Library::activity(const string &path, int64_t done, int64_t total, const string &flow) {
    std::lock_guard guard(activityLock);
    syncingPath = path;
    direction = path.empty() ? "" : flow;
    progress = done;
    goal = total;
}
// The caller holds tree. A name alone is not enough after a replace or rename.
Pending *Library::current(const Pending &p) {
    auto it = overlay.find(folded(p.path));
    if (it == overlay.end() || it->second.id != p.id || it->second.revision != p.revision)
        return nullptr;
    return &it->second;
}
void Library::ensureCurrent(const Pending &p) {
    std::shared_lock guard(tree);
    require(cold.online(), ENETDOWN, "NAS offline. HOT retained");
    require(current(p), ECANCELED, "Newer work is pending");
}
bool Library::due() {
    if (!cold.online())
        return false;
    std::shared_lock guard(tree, std::try_to_lock);
    if (!guard)
        return false;
    auto now = Clock::now();
    for (auto &[key, p] : overlay)
        if (!p.incomplete && !privateMetadata(p.path) && now >= p.eligible(cfg.syncDelay))
            return true;
    return false;
}
SyncResult Library::sync(bool automatic) {
    std::lock_guard publishGate(publisherLock);
    require(cold.online(), ENETDOWN, "NAS offline. Changes remain on HOT and will sync after reconnect");
    SyncResult result;
    vector<Pending> todo;
    {
        std::shared_lock guard(tree);
        for (auto &[key, p] : overlay) {
            if (privateMetadata(p.path))
                continue;
            if (p.incomplete || (automatic && Clock::now() < p.eligible(cfg.syncDelay))) {
                ++result.skipped;
                continue;
            }
            todo.push_back(p);
        }
    }
    std::stable_partition(todo.begin(), todo.end(), [](const auto &p) { return !manifest(p); });
    for (auto &p : todo) {
        if (!cold.online()) {
            result.problems.push_back("NAS offline. Remaining files are safe on HOT");
            break;
        }
        {
            std::unique_lock guard(tree);
            auto *live = current(p);
            if (!live) {
                ++result.skipped;
                continue;
            }
            bool blocked = overlay.contains(folded(parentOf(p.path)));
            if (manifest(p)) {
                blocked = blocked || std::any_of(overlay.begin(), overlay.end(), [](auto &entry) {
                              return !privateMetadata(entry.second.path) && !manifest(entry.second);
                          });
            }
            if (blocked) {
                live->retry = Clock::now() + std::chrono::seconds(2);
                ++result.skipped;
                continue;
            }
        }
        if (!p.directory && openForUse(cfg.mount + "/" + p.path)) {
            std::unique_lock guard(tree);
            if (auto *live = current(p)) {
                live->waitingForClose = true;
                live->retry = Clock::now() + std::chrono::seconds(2);
            }
            ++result.skipped;
            continue;
        }
        activity(p.path, 0, 0, "checking");
        Finally clear([&] { activity("", 0, 0); });
        try {
            bool incoming;
            try {
                incoming = publish(p, automatic);
            } catch (const Error &first) {
                // Re-evaluate both sides once on a moving SMB attribute stamp.
                // Further changes go through the normal delayed retry path.
                if (first.code != ESTALE)
                    throw;
                ensureCurrent(p);
                incoming = publish(p, automatic);
            }
            std::unique_lock guard(tree);
            conflicts.erase(p.path);
            if (incoming) {
                ++result.pulled;
                ++metrics.pulled;
            } else {
                ++result.sent;
                ++metrics.published;
            }
            lastPath = p.path;
            lastSync = incoming ? "COLD to HOT" : "HOT to COLD";
            lastSyncTime = time(nullptr);
        } catch (const std::exception &e) {
            std::unique_lock guard(tree);
            auto *live = current(p);
            const auto *error = dynamic_cast<const Error *>(&e);
            if (error)
                lostCold(error->code);
            if (!live || (error && error->code == ECANCELED)) {
                ++result.skipped;
                continue;
            }
            // Fail closed. Retain all pending bytes and retry without
            // requiring the user to resolve temporary NAS problems.
            live->waitingForClose = false;
            auto retry = std::min(300U, 5U << std::min(6U, live->attempts++));
            live->retry = Clock::now() + std::chrono::seconds(retry);
            conflicts[p.path] = e.what();
            result.problems.push_back(p.path + ": " + e.what());
        }
    }
    return result;
}

void Library::watch() {
    if (!cold.online())
        return;
    enrollReplicas();
    // Refresh only previously read ranges. Do not turn discovery, listing
    // or polling into a mirror of an entire remote filesystem.
    vector<string> paths;
    {
        std::shared_lock guard(tree);
        if (!cold.online())
            return;
        paths = cache->tracked(watchCursor);
    }
    size_t remaining = 8;
    for (auto &path : paths) {
        if (!remaining)
            break;
        try {
            std::shared_lock guard(tree);
            if (overlay.contains(folded(path))) {
                observations.erase(path);
                continue;
            }
            if (!cold.online())
                break;
            auto info = published(path);
            if (!cold.online())
                break;
            if (info && !S_ISREG(info->st_mode))
                info.reset();
            auto stamp = info ? version(*info) : "";
            if (!cache->stale(path, stamp)) {
                observations.erase(path);
                continue;
            }
            auto it = observations.find(path);
            if (it == observations.end() || it->second.stamp != stamp) {
                if (observations.size() > 8192)
                    observations.clear();
                observations[path] = {stamp, Clock::now()};
                invalidate(path);
                continue;
            }
            if (Clock::now() - it->second.since < std::chrono::seconds(cfg.syncDelay))
                continue;
            auto before = metrics.refreshed.load();
            auto n = cache->refresh(path, info, remaining);
            remaining -= n;
            if (!cache->stale(path, stamp))
                observations.erase(path);
            if (n && info && metrics.refreshed.load() != before) {
                guard.unlock();
                std::unique_lock update(tree);
                lastPath = path;
                lastSync = "COLD to HOT";
                lastSyncTime = time(nullptr);
            }
        } catch (const Error &e) {
            lostCold(e.code);
            // Ordinary file access checks COLD independently. A failed
            // background refresh never changes the pending namespace.
        }
    }
}
} // namespace vsfs
