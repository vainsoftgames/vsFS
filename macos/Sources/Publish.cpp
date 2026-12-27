#include "Storage.hpp"
#include <sys/clonefile.h>
#include <sstream>

namespace vsfs {
namespace {
std::optional<struct stat> at(int parent, const string &name) {
    struct stat s{};
    if (fstatat(parent, name.c_str(), &s, AT_SYMLINK_NOFOLLOW)) {
        if (errno == ENOENT)
            return {};
        systemError("Inspect COLD destination");
    }
    require(S_ISDIR(s.st_mode) || S_ISREG(s.st_mode), EACCES, "Refusing a link or special file on COLD");
    return s;
}
string verify(int parent, const string &name, int64_t length, struct stat *checked = nullptr) {
    FD fd(openat(parent, name.c_str(), readFlags), "Verify " + name);
    struct stat s = fd.stat();
    require(S_ISREG(s.st_mode) && s.st_size == length, EIO, "Published size mismatch");
    string result = stream(fd.get(), length);
    auto current = at(parent, name);
    require(current && version(*current) == version(s) && version(fd.stat()) == version(s), ESTALE,
            "File changed during verification");
    if (checked)
        *checked = s;
    return result;
}
// A process can exit between creating the NAS lock and publishing its
// upload. The random pending ID is durable on HOT, which has an exclusive
// local owner. Reclaim only that exact ID. Never age out a foreign lock.
void recoverAttempt(int dir, const string &lock, const string &temp, const string &id) {
    auto old = at(dir, lock);
    if (!old)
        return;
    require(S_ISREG(old->st_mode) && old->st_size == static_cast<int64_t>(id.size()), EBUSY,
            "Another publisher is syncing this file");
    FD claim(openat(dir, lock.c_str(), readFlags), "Check interrupted publish");
    string value(id.size(), ' ');
    readAll(claim.get(), value.data(), value.size(), 0);
    auto final = at(dir, lock);
    require(value == id && final && version(*final) == version(claim.stat()) &&
                version(*final) == version(*old),
            EBUSY, "Another publisher is syncing this file");
    claim.finish();
    if (unlinkat(dir, temp.c_str(), 0) && errno != ENOENT)
        systemError("Remove interrupted upload");
    if (unlinkat(dir, lock.c_str(), 0) && errno != ENOENT)
        systemError("Release interrupted publication lock");
}
void installNew(int dir, const string &temp, const string &name) {
    if (renameatx_np(dir, temp.c_str(), dir, name.c_str(), RENAME_EXCL) == 0)
        return;
    if (errno != ENOTSUP && errno != EINVAL && errno != ENOSYS)
        systemError("Install new file");
    // Some SMB servers support atomic rename but do not offer RENAME_EXCL.
    // The exclusive sibling lock serializes participating vsFS publishers.
    require(!at(dir, name), EEXIST, "Destination appeared during upload");
    if (renameat(dir, temp.c_str(), dir, name.c_str()))
        systemError("Publish new file");
}
} // namespace

// The mounted volume stays writable throughout long transfers. APFS provides
// a private, read-only point-in-time copy. A changed revision cancels the
// upload before its final rename, and never clears the newer pending data.
FD Library::snapshot(const Pending &p, struct stat &original) {
    std::shared_lock guard(tree);
    require(current(p), ECANCELED, "File changed");
    FD source = local(p);
    source.sync();
    original = source.stat();
    auto objects = privateDir(hot.get(), "objects");
    auto temp = ".fill-" + nonce();
    if (fclonefileat(source.get(), objects.get(), temp.c_str(), 0))
        systemError("Snapshot pending file on APFS");
    Finally erase([&] { unlinkat(objects.get(), temp.c_str(), 0); });
    FD snapshot(openat(objects.get(), temp.c_str(), readFlags), "Open HOT snapshot");
    require(snapshot.stat().st_size == original.st_size, EIO, "Incomplete APFS snapshot");
    return snapshot;
}
void Library::preserve(const Pending &p, const FD &source, const struct stat &meta, const string &digest) {
    auto history = privateDir(hot.get(), "versions");
    auto label = baseOf(p.path);
    if (label.size() > 170)
        label = sha(p.path);
    string id = std::to_string(time(nullptr)) + "-" + nonce();
    string name = id + "-" + label;
    if (fclonefileat(source.get(), history.get(), name.c_str(), 0))
        systemError("Keep displaced HOT version");
    FD saved(openat(history.get(), name.c_str(), readFlags), "Open local backup");
    saved.sync();
    require(saved.stat().st_size == meta.st_size && stream(saved.get(), meta.st_size) == digest, EIO,
            "Local version backup failed verification");
    string details = "{\"path\":" + quote(p.path) + ",\"file\":" + quote(name) +
                     ",\"sha256\":" + quote(digest) +
                     ",\"modified\":" + std::to_string(meta.st_mtimespec.tv_sec) + "}\n";
    FD info(openat(history.get(), (id + ".json").c_str(), newFlags, 0600), "Record local backup");
    writeAll(info.get(), details.data(), details.size(), 0);
    info.sync();
    history.sync();
    ++metrics.archived;
}
static int compareModified(const struct stat &hot, const struct stat &cold) {
    auto a = hot.st_mtimespec, b = cold.st_mtimespec;
    if (a.tv_sec != b.tv_sec)
        return a.tv_sec > b.tv_sec ? 1 : -1;
    if (a.tv_nsec != b.tv_nsec)
        return a.tv_nsec > b.tv_nsec ? 1 : -1;
    return 0;
}
static void keepTime(const FD &out, const struct stat &meta) {
    timespec times[2] = {{0, UTIME_OMIT}, meta.st_mtimespec};
    if (futimens(out.get(), times) && errno != ENOTSUP && errno != EPERM && errno != EACCES &&
        errno != EINVAL)
        systemError("Preserve file time");
}

bool Library::publish(const Pending &p, bool automatic) {
    auto name = cold.nativeName(baseOf(p.path));
    auto dir = cold.dir(parentOf(p.path));
    int parent = dir.get();
    auto old = at(parent, name);
    // Reserve only this name during a NAS namespace change. Reads, new files
    // and subsequent writes can continue on HOT even if the kernel stalls.
    auto reserveName = [&] {
        std::unique_lock guard(tree);
        require(cold.online(), ENETDOWN, "NAS disconnected. HOT retained");
        require(current(p), ECANCELED, "New local changes will be synced later");
        committing = folded(p.path);
    };
    auto releaseName = [&] {
        std::unique_lock guard(tree);
        committing.clear();
    };
    if (p.directory) {
        Finally release(releaseName);
        reserveName();
        if (old)
            require(S_ISDIR(old->st_mode), EEXIST, "A file has this folder's name");
        else if (mkdirat(parent, name.c_str(), 0700))
            systemError("Create COLD directory");
        auto installed = at(parent, name);
        require(installed && S_ISDIR(installed->st_mode), ESTALE, "Published folder changed");
        std::unique_lock guard(tree);
        require(current(p), ECANCELED, "Newer folder changes are pending");
        adopt(p, *installed);
        return false;
    }
    auto lockName = ".vsfs-lock-" + sha(folded(name));
    auto temp = ".vsfs-upload-" + p.id;
    recoverAttempt(parent, lockName, temp, p.id);
    struct stat s{}, checked{};
    FD input = snapshot(p, s);
    const int64_t length = s.st_size;
    string localDigest, remoteDigest;
    // Check the version on both sides before choosing a direction. A COLD
    // change during the quiet interval gets its own time to settle.
    if (old) {
        require(S_ISREG(old->st_mode), EISDIR, "A folder has this name");
        // SMB can report the timestamp from before close until the first open.
        // Compare the two writers only after that open has revalidated the file.
        {
            FD latest(openat(parent, name.c_str(), readFlags), "Check latest NAS revision");
            *old = latest.stat();
            require(S_ISREG(old->st_mode), EISDIR, "A folder has this name");
        }
        if (automatic && version(*old) != p.base && p.observed != version(*old)) {
            auto age = std::clamp<int64_t>(time(nullptr) - old->st_mtimespec.tv_sec, 0, cfg.syncDelay);
            if (age < cfg.syncDelay) {
                std::unique_lock guard(tree);
                if (auto *live = current(p)) {
                    live->observed = version(*old);
                    live->retry = Clock::now() + std::chrono::seconds(cfg.syncDelay - age);
                }
                fail(ECANCELED, "Waiting for NAS changes to settle");
            }
        }
        if (old->st_size == length) {
            localDigest = stream(input.get(), length);
            remoteDigest = verify(parent, name, length, &checked);
            require(version(*old) == version(checked), ESTALE, "NAS changed during comparison");
            if (remoteDigest == localDigest) {
                // Also handles an earlier successful commit whose acknowledgement was lost.
                if (version(checked) == p.base && !p.digest.empty() && p.digest != localDigest)
                    cache->forget(p.path);
                cache->seed(p.path, checked, input.get());
                auto final = at(parent, name);
                require(final && version(*final) == version(checked), ESTALE, "NAS changed while checking");
                std::unique_lock guard(tree);
                require(current(p), ECANCELED, "File changed while checking");
                adopt(p, checked);
                return false;
            }
        }
        bool sameBase =
            version(*old) == p.base && (p.digest.empty() || remoteDigest.empty() || p.digest == remoteDigest);
        int order = compareModified(s, *old);
        // Equal clocks and different bytes: prefer the single changed
        // writer. If both changed, retain the NAS copy plus a local archive.
        if (order < 0 || (order == 0 && !sameBase)) {
            activity(p.path, 0, old->st_size, "download");
            if (localDigest.empty())
                localDigest = stream(input.get(), length);
            ensureCurrent(p);
            if (remoteDigest.empty()) {
                remoteDigest = verify(parent, name, old->st_size, &checked);
                require(version(*old) == version(checked), ESTALE, "NAS changed during comparison");
            }
            if (remoteDigest != localDigest)
                preserve(p, input, s, localDigest);
            if (version(checked) == p.base && !p.digest.empty() && p.digest != remoteDigest)
                cache->forget(p.path);
            cache->promote(p.path, checked);
            auto final = at(parent, name);
            require(final && version(*final) == version(checked), ESTALE, "NAS changed while receiving");
            std::unique_lock guard(tree);
            require(current(p), ECANCELED, "Local file changed while receiving");
            adopt(p, checked);
            return true;
        }
    }

    // Cooperating vsFS instances take an exclusive sibling lock. Directory
    // entries and hashes are rechecked even when the client owns the lock.
    ensureCurrent(p);
    int raw = openat(parent, lockName.c_str(), newFlags, 0600);
    if (raw < 0 && errno == EEXIST)
        fail(EBUSY, "Another publisher owns " + lockName);
    if (raw < 0)
        systemError("Create publication lock");
    Finally unlock([&] { unlinkat(parent, lockName.c_str(), 0); });
    FD claim(raw);
    writeAll(claim.get(), p.id.data(), p.id.size(), 0);
    claim.sync();
    claim.finish();
    int fd = openat(parent, temp.c_str(), newFlags, 0600);
    if (fd < 0)
        systemError("Create NAS upload");
    Finally clean([&] { unlinkat(parent, temp.c_str(), 0); });
    FD output(fd);
    auto digest = stream(input.get(), length, output.get(), [&](int64_t sent) {
        ensureCurrent(p);
        activity(p.path, sent, length);
    });
    metrics.uploaded += length;
    output.sync();
    keepTime(output, s);
    output.finish();
    require(verify(parent, temp, length) == digest, EIO, "Upload checksum mismatch");
    ensureCurrent(p);

    string backup;
    bool keepBackup = false;
    Finally cleanBackup([&] {
        if (!keepBackup && !backup.empty())
            unlinkat(parent, backup.c_str(), 0);
    });
    if (old) {
        FD original(openat(parent, name.c_str(), readFlags), "Open original for backup");
        require(version(original.stat()) == version(*old), ESTALE, "NAS changed during upload");
        string candidate = ".vsfs-previous-" + nonce() + "-" + (name.size() <= 190 ? name : sha(name));
        FD saved(openat(parent, candidate.c_str(), newFlags, 0600), "Create previous-version backup");
        backup = candidate;
        auto hash = stream(original.get(), old->st_size, saved.get(), [&](int64_t) { ensureCurrent(p); });
        saved.sync();
        keepTime(saved, *old);
        saved.finish();
        require(remoteDigest.empty() || hash == remoteDigest, ESTALE, "NAS checksum changed during upload");
        require(verify(parent, backup, old->st_size) == hash, EIO,
                "Previous-version backup failed verification");
        require(version(original.stat()) == version(*old), ESTALE, "NAS changed while backing up");
    }

    {
        Finally release(releaseName);
        reserveName();
        auto final = at(parent, name);
        ensureCurrent(p);
        if (!old) {
            require(!final, EEXIST, "A NAS version appeared. Comparing again");
            installNew(parent, temp, name);
        } else {
            require(final && version(*final) == version(*old), ESTALE, "NAS changed while backing up");
            keepBackup = true;
            if (renameat(parent, temp.c_str(), parent, name.c_str()))
                systemError("Publish verified edit");
        }
        clean.cancel();
        auto installed = at(parent, name);
        require(installed && installed->st_size == length, EIO, "Published file not visible yet");
        std::unique_lock guard(tree);
        auto *live = &overlay.at(committing);
        require(live->id == p.id, ECANCELED, "A local replacement is pending");
        db.query("UPDATE pending SET base=?,digest=? WHERE id=?",
                 [&](auto &q) { q.bind(1, version(*installed)).bind(2, digest).bind(3, p.id).next(); });
        live->base = version(*installed);
        live->digest = digest;
        require(cold.online(), ENETDOWN, "NAS disconnected. HOT retained");
        require(current(p), ECANCELED, "Newer local bytes remain queued");
    }
    require(verify(parent, name, length, &checked) == digest, EIO,
            "Published checksum mismatch. HOT retained");
    cache->seed(p.path, checked, input.get());
    {
        auto final = at(parent, name);
        require(final && version(*final) == version(checked), ESTALE, "NAS changed after verification");
        std::unique_lock guard(tree);
        require(current(p), ECANCELED, "A later edit is pending");
        adopt(p, checked);
    }
    return false;
}
void Library::adopt(const Pending &p, const struct stat &meta) {
    // Called only after confirming the final NAS bytes. If interrupted after
    // the DB commit the orphan is recoverable, never automatically deleted.
    require(cold.online(), ENETDOWN, "NAS disconnected during verification. HOT retained");
    saveMetadata(p.path, meta);
    erase(p);
    overlay.erase(folded(p.path));
    invalidate(p.path);
    touchParent(p.path);
    if (unlinkat(files.get(), p.id.c_str(), p.directory ? AT_REMOVEDIR : 0) && errno != ENOENT)
        systemError("Published successfully. Extra HOT copy retained in pending/" + p.id);
}

} // namespace vsfs
