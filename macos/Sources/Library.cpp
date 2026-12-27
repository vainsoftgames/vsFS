#include "ReadGuard.hpp"
#include "Directory.hpp"
#include <set>
#include <sstream>

namespace vsfs {
namespace {
FD takeLock(int hot) {
    FD lock(openat(hot, "lock", O_RDWR | O_CREAT | O_CLOEXEC | O_NOFOLLOW, 0600), "Lock HOT");
    if (flock(lock.get(), LOCK_EX | LOCK_NB))
        systemError("This HOT folder is already in use");
    return lock;
}
FD openHome(const Config &cfg) {
    FD root(open(cfg.hot.c_str(), dirFlags), "Open HOT");
    return privateDir(root.get(), ".vsfs-mac");
}
bool before(timespec a, timespec b) {
    return a.tv_sec < b.tv_sec || (a.tv_sec == b.tv_sec && a.tv_nsec < b.tv_nsec);
}
bool sameFile(const struct stat &a, const struct stat &b) {
    return a.st_dev == b.st_dev && a.st_ino == b.st_ino && a.st_size == b.st_size &&
           a.st_birthtimespec.tv_sec == b.st_birthtimespec.tv_sec &&
           a.st_birthtimespec.tv_nsec == b.st_birthtimespec.tv_nsec;
}
void verifyPath(const string &path) {
    require(!path.empty() && path.front() != '/' && path.back() != '/' && path.size() <= 4096, EIO,
            "Invalid staged name in HOT database");
    size_t i = 0;
    while (i < path.size()) {
        auto end = path.find('/', i);
        auto part = path.substr(i, end - i);
        require(nameOf(part) == part, EIO, "Unsafe staged path");
        if (end == string::npos)
            break;
        i = end + 1;
    }
}
} // namespace
Attr::Attr(const struct stat &s)
    : directory(S_ISDIR(s.st_mode)), size(directory ? 4096 : s.st_size), modified(s.st_mtimespec),
      changed(s.st_ctimespec), mode(directory ? 0700 : 0600 | (s.st_mode & 0100)) {}
Library::Library(Config config, const string &identity)
    : cfg(std::move(config)), hot(openHome(cfg)), lock(takeLock(hot.get())),
      files(privateDir(hot.get(), "pending")), cold(cfg.offlineStart || cfg.prepared ? "" : cfg.cold),
      db(cfg.hot + "/.vsfs-mac/index.sqlite") {
    db.prepare(identity);
    prepareRecovery(identity);
    std::set<string> registered;
    db.query("SELECT name,path,id,base,digest,directory, EXISTS(SELECT 1 FROM incomplete i WHERE "
             "i.id=pending.id) FROM pending",
             [&](auto &q) {
                 while (q.next()) {
                     Pending p{q.text(1), q.text(2), q.text(3), q.text(4), q.number(5) != 0};
                     p.incomplete = q.number(6) != 0;
                     verifyPath(p.path);
                     require(p.id.size() == 32 &&
                                 p.id.find_first_not_of("0123456789abcdef") == string::npos &&
                                 q.text(0) == folded(p.path),
                             EIO, "Invalid staging record. Preserve HOT for recovery");
                     auto s = local(p).stat();
                     require((p.directory ? S_ISDIR(s.st_mode) : S_ISREG(s.st_mode)) &&
                                 s.st_uid == getuid() && (p.directory || s.st_nlink == 1),
                             EIO, "Unsafe staged file for " + p.path);
                     registered.insert(p.id);
                     overlay.emplace(q.text(0), std::move(p));
                 }
             });
    enumerate(files.get(), [&](const dirent &e) {
        if (!registered.contains(e.d_name)) {
            // Never infer that an unindexed staging file is disposable.
            ++unindexed;
        }
    });
    cache = std::make_unique<Cache>(cfg, db, cold, hot.get(), metrics);
    if (tracksOffline() && !cfg.replicas.empty()) {
        replicaGroup = sha(cfg.replicas);
        replicas.start(cfg);
    }
}
// The HA catalog contains only files on which at least two independently
// pinned servers agree. An entry becomes locally usable only after a live
// SMB open by *this* user. Never authorize a path based only on peer metadata.
void Library::enrollReplicas() {
    if (!replicas.active() || !cold.online() || Clock::now() < nextReplicaPass)
        return;
    auto end = Clock::now() + std::chrono::milliseconds(700);
    for (int n = 0; n < 64 && Clock::now() < end; ++n) {
        ReplicaEntry item;
        if (!replicas.entry(replicaCursor, item)) {
            nextReplicaPass = Clock::now() + std::chrono::seconds(replicaCursor && !cfg.fixture ? 60 : 2);
            replicaCursor = 0;
            break;
        }
        ++replicaCursor;
        std::shared_lock guard(tree);
        if (!cold.online())
            return;
        const auto key = folded(item.path);
        if (overlay.contains(key) || privateMetadata(item.path))
            continue;
        try {
            verifyPath(item.path);
            auto info = cold.reading([path = item.path](const Cold &source) {
                auto file = source.openFile(path);
                auto result = file.stat();
                source.confirm(path, file, version(result));
                return result;
            });
            if (!cold.online())
                return;
            saveMetadata(item.path, info);
            if (info.st_size != item.size ||
                info.st_mtimespec.tv_sec != item.modified / 1000000000 ||
                info.st_mtimespec.tv_nsec / 100 != item.modified % 1000000000 / 100)
                continue;
            auto stamp = version(info);
            db.query("INSERT INTO replica_files VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET "
                     "stamp=excluded.stamp,token=excluded.token,config=excluded.config "
                     "WHERE (stamp,token,config)<>(excluded.stamp,excluded.token,excluded.config)",
                     [&](auto &q) { q.bind(1,key).bind(2,stamp).bind(3,item.token).bind(4,replicaGroup).next(); });
        } catch (const Error &e) {
            lostCold(e.code);
            if (!cold.online())
                return;
            if (e.code == EACCES || e.code == EPERM || e.code == ENOENT || e.code == ELOOP ||
                e.code == ENOTDIR || e.code == EXDEV)
                removeMetadata(item.path);
        }
    }
}

Bytes Library::replicaRead(const string &path, const struct stat &meta, int64_t offset, size_t count) {
    require(replicas.active() && count && count <= blockBytes, ENODATA, "No available offline source");
    string token;
    db.query("SELECT token FROM replica_files WHERE name=? AND stamp=? AND config=?", [&](auto &q) {
        if (q.bind(1, folded(path)).bind(2, version(meta)).bind(3, replicaGroup).next())
            token = q.text(0);
    });
    Bytes result(count);
    require(!token.empty() && replicas.read(token, offset, result), ENODATA,
            "NAS offline. This version is unavailable on the paired replicas");
    return result;
}

FD Library::local(const Pending &p, bool writing) const {
    int flags = p.directory ? dirFlags : (writing ? O_RDWR | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK : readFlags);
    return FD(openat(files.get(), p.id.c_str(), flags), "Open HOT staging for " + p.path);
}
void Library::touchParent(const string &path) {
    timespec now{};
    clock_gettime(CLOCK_REALTIME, &now);
    directoryTimes[folded(parentOf(path))] = now;
}
void Library::changed(Pending &p) {
    p.changed = Clock::now();
    p.retry = {};
    p.attempts = 0;
    p.observed.clear();
    p.waitingForClose = false;
    ++p.revision;
    conflicts.erase(p.path);
}
// If a write or flush failed, never replace a complete NAS file with
// partial data. A new truncate-and-save or replacement resumes syncing.
void Library::setIncomplete(Pending &p, bool value) {
    if (value) {
        changed(p);
        p.incomplete = true;
        db.query("INSERT OR IGNORE INTO incomplete(id) VALUES(?)", [&](auto &q) { q.bind(1, p.id).next(); });
    } else if (p.incomplete) {
        db.query("DELETE FROM incomplete WHERE id=?", [&](auto &q) { q.bind(1, p.id).next(); });
        p.incomplete = false;
    }
}
void Library::remember(const string &path, const struct stat &s) {
    std::lock_guard guard(recentLock);
    if (recent.size() >= 4096)
        recent.clear();
    recent[path] = Recent{s, Clock::now() + std::chrono::milliseconds(750)};
}
void Library::invalidate(const string &path) {
    std::lock_guard guard(recentLock);
    recent.erase(path);
}
struct stat Library::meta(const string &path, bool buffered) {
    auto it = overlay.find(folded(path));
    struct stat s{};
    if (it != overlay.end())
        s = local(it->second).stat();
    else {
        if (buffered && cold.online()) {
            std::lock_guard guard(recentLock);
            auto found = recent.find(path);
            if (found != recent.end() && found->second.until > Clock::now())
                return found->second.value;
        }
        auto found = published(path);
        require(found.has_value(), ENOENT, "No such file in the available library");
        s = *found;
    }
    if (S_ISDIR(s.st_mode)) {
        auto t = directoryTimes.find(folded(path));
        if (t != directoryTimes.end() && before(s.st_mtimespec, t->second))
            s.st_mtimespec = s.st_ctimespec = t->second;
    }
    return s;
}
std::optional<struct stat> Library::maybe(const string &path) {
    try {
        return meta(path);
    } catch (const Error &e) {
        if (e.code == ENOENT)
            return {};
        throw;
    }
}
Attr Library::info(const string &path) {
    std::shared_lock guard(tree);
    return Attr(meta(path));
}
vector<string> Library::list(const string &path, size_t byteLimit) {
    std::shared_lock guard(tree);
    auto key = folded(path);
    auto it = overlay.find(key);
    if (it != overlay.end())
        require(it->second.directory, ENOTDIR, "Not a directory");
    // Account for pending names before reading COLD. No over-limit result
    // can reach the transaction that infers removals from a complete scan.
    DirectoryView staged({std::min(byteLimit, maxDirectoryBytes)});
    for (auto &[k, p] : overlay)
        if (parentOf(k) == key)
            staged.put(baseOf(k), baseOf(p.path));
    DirectoryView page(staged.budget);
    if (cold.online() && (it == overlay.end() || published(path))) {
        try {
            page = cold.reading([path, bulk = tracksOffline(), budget = staged.budget](const Cold &source) {
                return directory::read(source, path, bulk, budget);
            }, std::chrono::seconds(10));
            if (cold.online() && tracksOffline()) {
                // Only process the folder requested by the user. Save bulk
                // metadata in one local transaction. No recursive crawl,
                // payload reads or per-file network round trips.
                db.transaction([&] {
                    // Older indexes may hold more paths than the current
                    // listing limit. Reconcile them in fixed-size batches.
                    int64_t cursor = 0;
                    for (;;) {
                        vector<string> vanished;
                        size_t count = 0;
                        db.query("SELECT rowid,path FROM offline_nodes WHERE parent=? AND name<>'' "
                                 "AND rowid>? ORDER BY rowid LIMIT 256", [&](auto &q) {
                            q.bind(1, key).bind(2, cursor);
                            while (q.next()) {
                                cursor = q.number(0);
                                ++count;
                                auto old = q.text(1);
                                if (folded(parentOf(old)) == key && !page.names.contains(folded(baseOf(old))))
                                    vanished.push_back(std::move(old));
                            }
                        });
                        for (auto &item : vanished)
                            removeMetadata(item);
                        if (count < 256)
                            break;
                    }
                    for (auto &[name, entry] : page.details)
                        saveMetadata(childOf(path, page.names.at(name)), entry);
                });
            }
        } catch (const Error &e) {
            if (e.code == EFBIG)
                throw;
            lostCold(e.code);
            if (cold.online())
                throw;
        }
    }
    if (!cold.online()) {
        // An offline directory contains previously observed entries only.
        // Names come from the local index. Never enumerate a stale share.
        require(S_ISDIR(meta(path).st_mode), ENOTDIR, "Not a folder");
        page = DirectoryView(staged.budget);
        db.query("SELECT path FROM offline_nodes WHERE parent=? AND name<>''", [&](auto &q) {
            q.bind(1, key);
            while (q.next()) {
                auto child = q.text(0);
                verifyPath(child);
                auto name = baseOf(child);
                if (folded(parentOf(child)) == key && !privateMetadata(child))
                    page.put(folded(name), name);
            }
        });
    }
    page.names.merge(staged.names);
    for (auto &[k, name] : staged.names)
        page.names.at(k) = std::move(name);
    vector<string> result;
    result.reserve(page.names.size());
    for (auto &[key, name] : page.names)
        result.push_back(std::move(name));
    return result;
}
std::pair<Attr, Bytes> Library::read(const string &path, int64_t off, size_t count) {
    std::shared_lock guard(tree);
    require(off >= 0 && off <= maxFile && count <= 2 * MiB, EINVAL, "Invalid read range");
    auto s = meta(path, true);
    require(S_ISREG(s.st_mode), EISDIR, "Cannot read a directory");
    count = off < s.st_size ? std::min<size_t>(s.st_size - off, count) : 0;
    auto it = overlay.find(folded(path));
    if (it == overlay.end()) {
        for (int attempt = 0;; ++attempt) {
            try {
                if (!cold.online()) {
                    string spelling;
                    auto known = savedMetadata(path, &spelling);
                    require(known && version(*known) == version(s), ENODATA, "No verified offline version");
                    try {
                        return {Attr(s), cache->localRead(spelling, s, off, count)};
                    } catch (const Error &miss) {
                        if (miss.code != ENODATA || !replicas.active())
                            throw;
                        return {Attr(s), replicaRead(spelling, s, off, count)};
                    }
                }
                return {Attr(s), cache->read(path, s, off, count)};
            } catch (const Error &e) {
                invalidate(path);
                if (disconnected(e.code)) {
                    lostCold(e.code);
                    if (!cold.online() && attempt == 0)
                        continue;
                }
                if (e.code != ESTALE || attempt != 0)
                    throw;
                // SMB may finalize the modification time only on opening
                // a newly closed file. Retry the entire range, never a
                // partial response stitched across different versions.
                auto fresh = meta(path);
                if (!sameFile(s, fresh))
                    throw;
                s = fresh;
            }
        }
    }
    auto fd = local(it->second);
    Bytes bytes(count);
    readAll(fd.get(), bytes.data(), count, off);
    metrics.hotRead += count;
    return {Attr(s), std::move(bytes)};
}
void Library::checkParent(const string &path) {
    verifyPath(path);
    auto folder = meta(parentOf(path));
    require(S_ISDIR(folder.st_mode), ENOTDIR, "Parent is not a directory");
}
void Library::record(const Pending &p) {
    db.query("INSERT INTO pending(name,path,id,base,digest,directory) VALUES(?,?,?,?,?,?)", [&](auto &q) {
        q.bind(1, folded(p.path))
            .bind(2, p.path)
            .bind(3, p.id)
            .bind(4, p.base)
            .bind(5, p.digest)
            .bind(6, p.directory ? 1 : 0)
            .next();
    });
    if (p.incomplete)
        db.query("INSERT INTO incomplete(id) VALUES(?)", [&](auto &q) { q.bind(1, p.id).next(); });
}
void Library::erase(const Pending &p) {
    db.query("DELETE FROM pending WHERE id=?", [&](auto &q) { q.bind(1, p.id).next(); });
}
Pending &Library::stage(const string &path, bool dir, bool truncate, bool exclusive) {
    auto key = folded(path);
    auto it = overlay.find(key);
    if (it != overlay.end()) {
        require(!exclusive, EEXIST, "File already exists");
        require(it->second.directory == dir, dir ? ENOTDIR : EISDIR, "Wrong file type");
        return it->second;
    }
    checkParent(path);
    require(!dir || !privateMetadata(path), EACCES, "Mac metadata must be a file");
    auto old = published(path);
    require(!old || !exclusive, EEXIST, "A published item already exists");
    require(!old || (S_ISREG(old->st_mode) && !dir), EISDIR, "Published folder already exists");
    Pending item{path, nonce(), old ? version(*old) : "", "", dir};
    int64_t needed = old && !truncate ? old->st_size : 0;
    cache->protect(needed + 4096);
    Finally release([&] { cache->release(needed + 4096); });
    if (dir) {
        if (mkdirat(files.get(), item.id.c_str(), 0700))
            systemError("Stage directory");
    } else {
        FD created(openat(files.get(), item.id.c_str(), newFlags, 0600), "Stage " + path);
        created.sync();
    }
    Finally undo([&] { unlinkat(files.get(), item.id.c_str(), dir ? AT_REMOVEDIR : 0); });
    // Do not read large originals merely to overwrite them. Publication
    // still checks the current file and verifies the previous-version copy.
    if (old && (!truncate || (cold.online() && old->st_size <= MiB))) {
        FD out = local(item, true);
        bool staged = false;
        if (cold.online()) {
            try {
                auto opened = cold.reading([path](const Cold &source) { return source.openFile(path).stat(); });
                require(sameFile(*old, opened), ESTALE, "COLD changed during staging");
                item.base = version(opened);
                saveMetadata(path, opened);
                item.digest = cache->stageOriginal(path, opened, true, truncate ? -1 : out.get());
                staged = true;
            } catch (const Error &e) {
                lostCold(e.code);
                if (cold.online())
                    throw;
            }
        }
        if (!staged && !truncate) {
            string spelling;
            auto known = savedMetadata(path, &spelling);
            require(known && version(*known) == item.base, ENODATA, "No verified offline version");
            try {
                item.digest = cache->stageOriginal(spelling, *known, false, out.get());
            } catch (const Error &miss) {
                if (miss.code != ENODATA || !replicas.active())
                    throw;
                // A partial original never becomes a pending file. Rebuild a
                // complete verified snapshot before making the edit visible.
                for (int64_t pos = 0; pos < known->st_size; pos += blockBytes) {
                    auto size = std::min<int64_t>(blockBytes, known->st_size - pos);
                    auto bytes = replicaRead(spelling, *known, pos, size);
                    writeAll(out.get(), bytes.data(), bytes.size(), pos);
                }
                item.digest = stream(out.get(), known->st_size);
            }
        }
        out.sync();
    }
    files.sync();
    record(item);
    undo.cancel();
    invalidate(path);
    touchParent(path);
    return overlay.emplace(key, std::move(item)).first->second;
}
void Library::set(Pending &p, const Changes &c) {
    try {
        changed(p);
        auto fd = local(p, true);
        auto s = fd.stat();
        if (c.size) {
            require(!p.directory, EISDIR, "Cannot resize a folder");
            require(*c.size >= 0 && *c.size <= maxFile, EFBIG, "Invalid file length");
            auto growth = std::max<int64_t>(0, *c.size - s.st_size);
            cache->protect(growth);
            Finally release([&] { cache->release(growth); });
            if (ftruncate(fd.get(), *c.size))
                systemError("Change file size");
        }
        if (c.mode) {
            mode_t mode = p.directory ? 0700 : (0600 | (*c.mode & 0100));
            if (fchmod(fd.get(), mode))
                systemError("Set HOT permissions");
        }
        if (c.mtime) {
            timespec now[2] = {{0, UTIME_OMIT}, *c.mtime};
            if (futimens(fd.get(), now))
                systemError("Set modification time");
        }
        fd.sync();
        p.changed = Clock::now();
        if (c.size == 0)
            setIncomplete(p, false);
    } catch (...) {
        if (!p.directory)
            setIncomplete(p, true);
        throw;
    }
}
Attr Library::create(const string &path, bool dir, bool exclusive, const Changes &c) {
    std::unique_lock guard(tree);
    if (!exclusive && !dir && !c.size && !c.mtime) {
        auto current = maybe(path);
        if (current) {
            require(S_ISREG(current->st_mode), EISDIR, "Directory already exists");
            return Attr(*current);
        }
    }
    auto &p = stage(path, dir, c.size == 0, exclusive || dir);
    set(p, c);
    return Attr(meta(path));
}
Attr Library::change(const string &path, const Changes &c) {
    std::unique_lock guard(tree);
    auto old = meta(path);
    if (c.guard)
        require(!before(old.st_ctimespec, *c.guard) && !before(*c.guard, old.st_ctimespec), EAGAIN,
                "File changed before updating attributes");
    // macOS restores the existing modification time when creating an
    // AppleDouble sidecar. That no-op often precedes a truncate. Staging it
    // as an edit would download the entire old file just to discard it.
    if (!c.mode && !c.size &&
        (!c.mtime ||
         (old.st_mtimespec.tv_sec == c.mtime->tv_sec && old.st_mtimespec.tv_nsec == c.mtime->tv_nsec)))
        return Attr(old);
    if (S_ISDIR(old.st_mode) && !overlay.contains(folded(path)))
        fail(EACCES, "Published directory metadata is protected");
    auto &p = stage(path, S_ISDIR(old.st_mode), c.size == 0, false);
    set(p, c);
    return Attr(meta(path));
}
Attr Library::write(const string &path, int64_t offset, const Bytes &data, bool stable) {
    std::unique_lock guard(tree);
    require(offset >= 0 && offset <= maxFile && data.size() <= 2 * MiB &&
                int64_t(data.size()) <= maxFile - offset,
            EFBIG, "Invalid write range");
    auto &p = stage(path, false, false, false);
    try {
        FD file = local(p, true);
        auto s = file.stat();
        // Reserve physical growth even for a write into a previously sparse hole.
        auto growth = std::max<int64_t>(offset + int64_t(data.size()) - s.st_size, 0);
        if (s.st_blocks * 512LL < s.st_size)
            growth = std::max<int64_t>(growth, data.size());
        cache->protect(growth);
        Finally release([&] { cache->release(growth); });
        changed(p);
        writeAll(file.get(), data.data(), data.size(), offset);
        if (stable)
            file.sync();
        p.changed = Clock::now();
        metrics.staged += data.size();
        return Attr(file.stat());
    } catch (...) {
        setIncomplete(p, true);
        throw;
    }
}
Attr Library::commit(const string &path) {
    std::unique_lock guard(tree);
    auto it = overlay.find(folded(path));
    if (it == overlay.end())
        return Attr(meta(path));
    try {
        auto fd = local(it->second, true);
        fd.sync();
        changed(it->second);
        return Attr(fd.stat());
    } catch (...) {
        setIncomplete(it->second, true);
        throw;
    }
}
void Library::remove(const string &path, bool dir) {
    std::unique_lock guard(tree);
    auto key = folded(path);
    auto it = overlay.find(key);
    if (it == overlay.end()) {
        if (!published(path))
            fail(ENOENT, "No such file");
        fail(EACCES, "Published files are protected");
    }
    auto p = it->second;
    require(key != committing, EBUSY, "This file is being published");
    require(p.base.empty(), EACCES, "Cannot delete a published item");
    require(p.directory == dir, dir ? ENOTDIR : EISDIR, "Wrong item type");
    auto child = overlay.lower_bound(key + "/");
    require(child == overlay.end() || !child->first.starts_with(key + "/"), ENOTEMPTY, "Directory not empty");
    erase(p);
    overlay.erase(it);
    conflicts.erase(p.path);
    touchParent(path);
    invalidate(path);
    if (unlinkat(files.get(), p.id.c_str(), dir ? AT_REMOVEDIR : 0))
        systemError("Remove private staging item " + p.id);
}
void Library::move(const string &from, const string &to) {
    std::unique_lock guard(tree);
    if (from == to)
        return;
    require(privateMetadata(from) == privateMetadata(to), EACCES, "Cannot publish Mac metadata");
    checkParent(to);
    string a = folded(from), b = folded(to);
    require(committing != a && committing != b && !committing.starts_with(a + "/") &&
                !committing.starts_with(b + "/"), EBUSY, "This name is being published");
    auto source = overlay.find(a);
    require(source != overlay.end() && source->second.base.empty(), EACCES,
            "Only new, unpublished items can be renamed");
    require(!b.starts_with(a + "/"), EINVAL, "Cannot move a folder inside itself");
    auto item = source->second;
    std::optional<Pending> replaced;
    if (a != b) {
        auto dest = overlay.find(b);
        if (dest != overlay.end()) {
            require(!dest->second.directory && !item.directory, EEXIST, "Destination exists");
            replaced = dest->second;
            item.base = replaced->base;
            item.digest = replaced->digest;
        } else if (auto current = published(to)) {
            require(S_ISREG(current->st_mode) && !item.directory, EEXIST, "Destination exists");
            item.base = version(*current);
            if (cold.online() && current->st_size <= MiB) {
                try {
                    auto opened = cold.reading([to](const Cold &source) { return source.openFile(to).stat(); });
                    require(sameFile(*current, opened), ESTALE, "Destination changed before rename");
                    item.base = version(opened);
                    saveMetadata(to, opened);
                    item.digest = cache->stageOriginal(to, opened, true, -1);
                } catch (const Error &e) {
                    lostCold(e.code);
                    if (cold.online())
                        throw;
                }
            }
        }
    }
    vector<Pending> moved;
    item.path = to;
    moved.push_back(item);
    for (auto it = overlay.lower_bound(a + "/"); it != overlay.end() && it->first.starts_with(a + "/");
         ++it) {
        auto p = it->second;
        p.path = to + p.path.substr(source->second.path.size());
        verifyPath(p.path);
        moved.push_back(std::move(p));
    }
    db.transaction([&] {
        if (replaced)
            erase(*replaced);
        for (auto &p : moved) {
            erase(p);
            record(p);
        }
    });
    std::erase_if(overlay, [&](auto &kv) { return kv.first == a || kv.first.starts_with(a + "/"); });
    conflicts.erase(from);
    for (auto &p : moved) {
        changed(p);
        overlay[folded(p.path)] = p;
    }
    touchParent(from);
    touchParent(to);
    invalidate(from);
    invalidate(to);
    if (replaced)
        unlinkat(files.get(), replaced->id.c_str(), 0);
}
void Library::policy(int64_t budget, int64_t reserve, int64_t expiry, int64_t delay) {
    require(delay >= 1 && delay <= 3600, EINVAL, "Use an idle time between 1 and 3600 seconds");
    validatePolicy(budget, reserve, expiry);
    // All cache I/O holds tree. Only the command loop may edit policy, and
    // it rejects changes during publication (including seeding).
    std::unique_lock guard(tree);
    cfg.budget = budget;
    cfg.reserve = reserve;
    cfg.expirationSeconds = expiry;
    cfg.syncDelay = delay;
    cache->trim(false);
}
} // namespace vsfs
