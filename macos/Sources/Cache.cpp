#include "ReadGuard.hpp"
#include <set>
#include <bit>

namespace vsfs {
namespace {
bool isHash(const string &s, size_t length) {
    return s.size() == length && s.find_first_not_of("0123456789abcdef") == string::npos;
}
string localStamp(const struct stat &s) {
    return version(s) + ":" + std::to_string(s.st_ctimespec.tv_sec) + ":" +
           std::to_string(s.st_ctimespec.tv_nsec);
}
} // namespace
Cache::Cache(const Config &cfg, Database &db, Cold &cold, int hot, Metrics &metrics)
    : cfg(cfg), db(db), cold(cold), metrics(metrics), objects(privateDir(hot, "objects")) {
    db.query("SELECT key,digest,size,touched FROM objects ORDER BY touched, rowid", [&](auto &q) {
        while (q.next()) {
            auto key = q.text(0);
            require(isHash(key, 64) && isHash(q.text(1), 64) && q.number(2) > 0 && q.number(2) <= blockBytes,
                    EIO, "Invalid clean cache index. Preserve the pending folder and index for recovery");
            auto position = lru.insert(lru.end(), key);
            index.emplace(key, Object{q.text(1), "", q.number(2), q.number(3), q.number(3), position});
            used += q.number(2);
        }
    });
    // Only the private clean-object directory is disposable. Do not sweep
    // unrecognized names and never sweep the pending directory.
    std::set<string> present;
    enumerate(objects.get(), [&](const auto &entry) {
        string key(entry.d_name);
        if (index.contains(key))
            present.insert(key);
        else if (isHash(key, 64) || (key.starts_with(".fill-") && isHash(key.substr(6), 32)))
            unlinkat(objects.get(), key.c_str(), 0);
    });
    vector<string> gone;
    for (auto &[key, o] : index)
        if (!present.contains(key))
            gone.push_back(key);
    for (auto &key : gone)
        drop(key);
    if (cold.online()) {
        trim(cfg.expirationSeconds == -1);
        peer.start(cfg, db);
    }
}
void Cache::drop(const string &key) {
    auto it = index.find(key);
    if (it == index.end() || it->second.users)
        return;
    if (unlinkat(objects.get(), key.c_str(), 0) && errno != ENOENT)
        systemError("Evict clean cache block");
    db.query("DELETE FROM objects WHERE key=?", [&](auto &q) { q.bind(1, key).next(); });
    used -= it->second.size;
    lru.erase(it->second.position);
    index.erase(it);
    ++metrics.evicted;
}
bool Cache::makeSpace(int64_t bytes, bool dirty) {
    if (!dirty && bytes > cfg.budget)
        return false;
    auto enough = [&] {
        return (dirty || used + reserved + bytes <= cfg.budget) &&
               freeSpace(objects.space()) >= cfg.reserve + reserved + bytes;
    };
    if (enough())
        return true;
    // Keep the last local copy available throughout a NAS outage.
    if (!cold.online())
        return false;
    // Decline an impossible staging request before emptying the read cache.
    if (bytes > 0 && freeSpace(objects.space()) + used < cfg.reserve + reserved + bytes)
        return false;
    for (auto pos = lru.begin(); pos != lru.end();) {
        auto current = pos++;
        if (index.at(*current).users)
            continue;
        string victim = *current;
        drop(victim);
        if (enough())
            return true;
    }
    return false;
}
void Cache::protect(int64_t bytes) {
    if (bytes <= 0)
        return;
    std::lock_guard guard(mutex);
    require(makeSpace(bytes, true), ENOSPC, "Not enough free HOT space above the reserve");
    reserved += bytes;
}
void Cache::release(int64_t bytes) {
    if (bytes <= 0)
        return;
    std::lock_guard guard(mutex);
    reserved -= bytes;
}
void Cache::trim(bool all) {
    std::lock_guard guard(mutex);
    if (!cold.online())
        return;
    auto cutoff = time(nullptr) - cfg.expirationSeconds;
    vector<string> victims;
    for (auto &[key, o] : index)
        if (!o.users && (all || (cfg.expirationSeconds > 0 && o.touched <= cutoff)))
            victims.push_back(key);
    for (auto &key : victims)
        drop(key);
    if (!all)
        makeSpace(0, false);
}
std::pair<int64_t, int64_t> Cache::usage() {
    std::lock_guard guard(mutex);
    return {used, static_cast<int64_t>(index.size())};
}
bool Cache::hit(const string &key, uint8_t *out, int64_t off, size_t count) {
    std::unique_lock guard(mutex);
    auto it = index.find(key);
    if (it == index.end())
        return false;
    auto &o = it->second;
    ++o.users;
    lru.splice(lru.end(), lru, o.position);
    auto now = time(nullptr);
    o.touched = now;
    if (now - o.saved >= std::clamp<int64_t>(cfg.expirationSeconds / 8, 1, 30)) {
        try {
            db.query("UPDATE objects SET touched=? WHERE key=?",
                     [&](auto &q) { q.bind(1, now).bind(2, key).next(); });
            o.saved = now;
        } catch (...) {
            --o.users;
            throw;
        }
    }
    // Whole-block edits and individual slices can use different fill locks.
    // Keep stamp access under the index lock and pin the entry during I/O.
    auto lastStamp = o.stamp;
    guard.unlock();
    try {
        FD fd(openat(objects.get(), key.c_str(), readFlags), "Read cached block");
        auto s = fd.stat();
        require(S_ISREG(s.st_mode) && s.st_size == o.size && off + int64_t(count) <= s.st_size, EIO,
                "Cache block changed");
        auto stamp = localStamp(s);
        if (lastStamp != stamp)
            require(stream(fd.get(), s.st_size) == o.digest, EIO, "Cache checksum mismatch");
        readAll(fd.get(), out, count, off);
        if (lastStamp != stamp) {
            require(localStamp(fd.stat()) == stamp, EIO, "Cache block changed during verification");
            std::lock_guard protect(mutex);
            o.stamp = stamp;
        }
    } catch (const Error &) {
        guard.lock();
        --o.users;
        drop(key);
        return false;
    } catch (...) {
        guard.lock();
        --o.users;
        throw;
    }
    guard.lock();
    --o.users;
    ++metrics.hits;
    metrics.hotRead += count;
    return true;
}
void Cache::part(const string &path, const struct stat &meta, int64_t offset, uint8_t *out, size_t count,
                 int seedFD, int64_t lastUse, bool small) {
    // A preview or seek needs a small range. Once a reader has covered
    // three quarters of the preceding window, fetch full windows.
    // Both layouts share the same single-flight lock and version stamp.
    int64_t start = offset / blockBytes * blockBytes;
    int64_t length = std::min<int64_t>(meta.st_size - start, blockBytes);
    auto expected = version(meta);
    const auto prefix = path + '\0' + expected + ':';
    string key = sha(prefix + std::to_string(start));
    constexpr int64_t pieces = blockBytes / sliceBytes;
    static_assert(pieces <= 64 && blockBytes % sliceBytes == 0);
    const auto slot = (offset - start) / sliceBytes;
    if (out && meta.st_size > sliceBytes) {
        std::lock_guard metaLock(mutex);
        if (readMasks.size() >= 4096)
            readMasks.clear();
        readMasks[key] |= uint64_t{1} << slot;
        auto last =
            start ? readMasks.find(sha(prefix + std::to_string(start - blockBytes))) : readMasks.end();
        small = last == readMasks.end() || std::popcount(last->second) < 3 * pieces / 4;
    }
    // A large file starts with independent slices. Avoid queueing the
    // first several concurrent reads behind a single Wi-Fi round trip.
    if ((out || small) && !start && length > sliceBytes) {
        std::lock_guard metaLock(mutex);
        if (!index.contains(key)) {
            start = slot * sliceBytes;
            length = std::min<int64_t>(sliceBytes, meta.st_size - start);
            key = sha(key + "/" + std::to_string(slot));
        }
    }
    std::lock_guard one(fillLocks[std::hash<string>{}(key) % fillLocks.size()]);
    if (out && hit(key, out, offset - start, count))
        return;
    if (!out) {
        std::lock_guard metaLock(mutex);
        if (index.contains(key))
            return;
    }
    if ((out || small) && length > sliceBytes) {
        auto sliceKey = [&](int64_t n) { return sha(key + "/" + std::to_string(n)); };
        // Keep an existing partial window in its original layout. Never
        // retrieve overlapping bytes just because access became sequential.
        if (!small) {
            std::lock_guard metaLock(mutex);
            for (int64_t i = 0; i < pieces && !small; ++i)
                small = index.contains(sliceKey(i));
        }
        if (small) {
            start += slot * sliceBytes;
            length = std::min<int64_t>(sliceBytes, meta.st_size - start);
            key = sliceKey(slot);
            if (out && hit(key, out, offset - start, count))
                return;
        }
    }

    require(cold.online(), ENETDOWN, "NAS offline. HOT retained");
    bool store;
    {
        std::lock_guard guard(mutex);
        if (!out && index.contains(key))
            return;
        store = makeSpace(length, false);
        if (store)
            reserved += length;
    }
    Finally done([&] {
        if (store)
            release(length);
        --metrics.activeFills;
    });
    ++metrics.activeFills;
    Bytes buf;
    uint64_t readNanos = 0;
    bool viaPeer = false;
    if (!out && !store)
        return;
    if (seedFD >= 0) {
        if (!store)
            return;
        buf.resize(length);
        readAll(seedFD, buf.data(), buf.size(), start);
    } else {
        struct Packet {
            Bytes data;
            uint64_t elapsed = 0;
            bool viaPeer = false;
        };
        const auto handle = peer.handle();
        auto result = cold.reading([path, expected, meta, handle, store, count, offset, length, start,
                                    demand = out != nullptr](const Cold &source) {
            FD remote = source.openFile(path);
            require(version(remote.stat()) == expected, ESTALE, "COLD changed before read");
            Packet packet;
            auto &buf = packet.data;
            buf.resize(store ? size_t(length) : count);
            // Peers may serve clean demand reads only. The requesting user must
            // open the SMB file and prove it stayed on the same generation.
            packet.viaPeer = store && demand && handle && Peer::fetch(handle, path, meta, start, buf);
            if (!packet.viaPeer) {
                auto before = handle ? Clock::now() : Clock::time_point{};
                if (store)
                    readAll(remote.get(), buf.data(), buf.size(), start);
                else
                    readAll(remote.get(), buf.data(), count, offset);
                if (handle)
                    packet.elapsed = std::chrono::duration_cast<std::chrono::nanoseconds>(Clock::now() - before).count();
            }
            source.confirm(path, remote, expected);
            return packet;
        }, std::chrono::seconds(5));
        require(cold.online(), ENETDOWN, "NAS disconnected during read");
        viaPeer = result.viaPeer;
        readNanos = result.elapsed;
        buf = std::move(result.data);
        if (!viaPeer)
            metrics.coldRead += buf.size();
        if (!store) {
            ++metrics.bypasses;
            std::copy_n(buf.data(), count, out);
            return;
        }
    }
    try {
        string digest = sha(buf.data(), buf.size());
        auto temp = ".fill-" + nonce();
        FD object(openat(objects.get(), temp.c_str(), newFlags, 0600), "Create cache block");
        Finally clean([&] { unlinkat(objects.get(), temp.c_str(), 0); });
        writeAll(object.get(), buf.data(), buf.size(), 0);
        object.sync();
        require(object.stat().st_size == length, EIO, "Incomplete HOT block");
        auto now = lastUse ? lastUse : time(nullptr);
        {
            std::lock_guard guard(mutex);
            if (renameat(objects.get(), temp.c_str(), objects.get(), key.c_str()))
                systemError("Install cache block");
            clean.cancel();
            Finally undo([&] { unlinkat(objects.get(), key.c_str(), 0); });
            auto stamp = localStamp(object.stat());
            db.transaction([&] {
                db.query("INSERT INTO objects(key,digest,size,touched) VALUES(?,?,?,?)", [&](auto &q) {
                    q.bind(1, key).bind(2, digest).bind(3, length).bind(4, now).next();
                });
                db.query("INSERT INTO ranges(key,path,start,stamp) VALUES(?,?,?,?)", [&](auto &q) {
                    q.bind(1, key).bind(2, path).bind(3, start).bind(4, expected).next();
                });
                // A paired range is useful locally, but must never be advertised
                // as a direct NAS read after restart or a change of pairing.
                if (viaPeer)
                    db.query("INSERT INTO peer_fills(key) VALUES(?)",
                             [&](auto &q) { q.bind(1, key).next(); });
            });
            auto position = lru.insert(lru.end(), key);
            index.emplace(key, Object{digest, stamp, length, now, now, position});
            used += length;
            reserved -= length;
            store = false;
            undo.cancel();
        }
    } catch (const Error &e) {
        // Another application can consume free space after admission. A
        // verified COLD read is still useful even if caching it failed.
        if (e.code != ENOSPC && e.code != EDQUOT)
            throw;
        if (out) {
            ++metrics.bypasses;
            std::copy_n(buf.data() + (offset - start), count, out);
        }
        return;
    }
    if (peer.active() && !viaPeer)
        peer.learn(path, meta, start, key, buf, readNanos);
    if (seedFD >= 0)
        metrics.seeded += length;
    else if (!out)
        metrics.refreshed += length;
    else {
        ++metrics.fills;
        std::copy_n(buf.data() + (offset - start), count, out);
    }
}
// Reconstruct an in-place edit from clean blocks of this exact revision.
// Misses go directly into the pending file. Do not fill the read cache
// with a second copy of an original that is about to change.
string Cache::stageOriginal(const string &path, const struct stat &meta, bool connected, int output) {
    CC_SHA256_CTX digest{};
    CC_SHA256_Init(&digest);
    const auto prefix = path + '\0' + version(meta) + ':';
    Bytes buf(std::min<int64_t>(blockBytes, meta.st_size));
    for (int64_t start = 0; start < meta.st_size; start += blockBytes) {
        auto length = std::min<int64_t>(blockBytes, meta.st_size - start);
        auto key = sha(prefix + std::to_string(start));
        {
            std::lock_guard one(fillLocks[std::hash<string>{}(key) % fillLocks.size()]);
            if (hit(key, buf.data(), 0, length)) {
                metrics.reusedForEdit += length;
            } else {
                // Combine adjacent misses into a single read so a cold file
                // still streams in long contiguous transfers.
                int64_t missing = 0;
                auto fetch = [&](int64_t end) {
                    if (missing < end) {
                        require(connected, ENODATA, "This edit requires bytes not yet cached on HOT");
                        auto bytes = cold.reading([path, expected = version(meta), start, missing, end](const Cold &source) {
                            auto remote = source.openFile(path);
                            require(version(remote.stat()) == expected, ESTALE, "COLD changed during staging");
                            Bytes bytes(end - missing);
                            readAll(remote.get(), bytes.data(), bytes.size(), start + missing);
                            source.confirm(path, remote, expected);
                            return bytes;
                        }, std::chrono::seconds(5));
                        std::copy(bytes.begin(), bytes.end(), buf.begin() + missing);
                        metrics.coldRead += end - missing;
                    }
                };
                for (int64_t pos = 0; pos < length; pos += sliceBytes) {
                    auto n = std::min<int64_t>(sliceBytes, length - pos);
                    if (hit(sha(key + "/" + std::to_string(pos / sliceBytes)), buf.data() + pos, 0, n)) {
                        fetch(pos);
                        metrics.reusedForEdit += n;
                        missing = pos + n;
                    }
                }
                fetch(length);
            }
        }
        CC_SHA256_Update(&digest, buf.data(), static_cast<CC_LONG>(length));
        if (output >= 0)
            writeAll(output, buf.data(), length, start);
    }
    if (connected) {
        auto checked = cold.reading([path](const Cold &source) { return source.stat(path); });
        require(version(checked) == version(meta), ESTALE, "COLD changed before completing edit");
    }
    uint8_t bytes[CC_SHA256_DIGEST_LENGTH];
    CC_SHA256_Final(bytes, &digest);
    return hex(bytes, sizeof(bytes));
}
void Cache::seed(const string &path, const struct stat &meta, int staged) {
    // Use the verified HOT copy as a source. Do not churn the entire cache
    // to prefetch a published item that cannot fit.
    auto limit = meta.st_size > cfg.budget ? blockBytes : meta.st_size;
    for (int64_t start = 0; start < limit; start += blockBytes)
        part(path, meta, start, nullptr, 0, staged);
}
// Follow the working set only. No directory traversal or whole-NAS scans.
vector<string> Cache::tracked(string &after) {
    vector<string> paths;
    db.query("SELECT DISTINCT path FROM ranges WHERE path>? ORDER BY path LIMIT 32", [&](auto &q) {
        q.bind(1, after);
        while (q.next())
            paths.push_back(q.text(0));
    });
    after = paths.size() == 32 ? paths.back() : "";
    return paths;
}
bool Cache::stale(const string &path, const string &stamp) {
    bool result = false;
    db.query("SELECT 1 FROM ranges WHERE path=? AND stamp<>? LIMIT 1",
             [&](auto &q) { result = q.bind(1, path).bind(2, stamp).next(); });
    return result;
}
size_t Cache::refresh(const string &path, const std::optional<struct stat> &meta, size_t limit) {
    // Retain the user's last use, so a background refresh cannot keep
    // inactive files alive. Drop only obsolete clean ranges.
    string stamp = meta ? version(*meta) : "";
    vector<std::pair<string, int64_t>> old;
    db.query("SELECT key,start FROM ranges WHERE path=? AND stamp<>? ORDER BY start LIMIT ?", [&](auto &q) {
        q.bind(1, path).bind(2, stamp).bind(3, limit);
        while (q.next())
            old.emplace_back(q.text(0), q.number(1));
    });
    for (auto &[key, start] : old) {
        if (!cold.online())
            break;
        int64_t touched;
        bool small;
        {
            std::lock_guard guard(mutex);
            auto it = index.find(key);
            if (it == index.end() || it->second.users)
                continue;
            touched = it->second.touched;
            small = it->second.size <= sliceBytes || start % blockBytes != 0;
        }
        if (meta && start >= 0 && start < meta->st_size && start % sliceBytes == 0 &&
            (cfg.expirationSeconds <= 0 || touched > time(nullptr) - cfg.expirationSeconds))
            part(path, *meta, start, nullptr, 0, -1, touched, small);
        std::lock_guard guard(mutex);
        if (cold.online())
            drop(key);
    }
    return old.size();
}
// A backend can reuse the same timestamp and file ID for a new
// same-length revision. A checksum mismatch invalidates all old blocks.
void Cache::forget(const string &path) {
    std::lock_guard guard(mutex);
    vector<string> keys;
    db.query("SELECT key FROM ranges WHERE path=?", [&](auto &q) {
        q.bind(1, path);
        while (q.next())
            keys.push_back(q.text(0));
    });
    for (auto &key : keys)
        drop(key);
}
void Cache::promote(const string &path, const struct stat &meta) {
    auto limit = meta.st_size > cfg.budget ? blockBytes : meta.st_size;
    for (int64_t start = 0; start < limit; start += blockBytes)
        part(path, meta, start, nullptr, 0);
}
// An offline request never reserves space, contacts peers or creates a
// missing range. Verify every piece of the exact last known generation.
Bytes Cache::localRead(const string &path, const struct stat &meta, int64_t offset, size_t count) {
    Bytes out(count);
    const auto prefix = path + '\0' + version(meta) + ':';
    for (size_t pos = 0; pos < count;) {
        int64_t at = offset + pos;
        auto start = at / blockBytes * blockBytes;
        auto n = std::min<size_t>(count - pos, sliceBytes - at % sliceBytes);
        auto key = sha(prefix + std::to_string(start));
        std::lock_guard one(fillLocks[std::hash<string>{}(key) % fillLocks.size()]);
        if (!hit(key, out.data() + pos, at - start, n)) {
            auto slice = sha(key + "/" + std::to_string((at - start) / sliceBytes));
            require(hit(slice, out.data() + pos, at % sliceBytes, n), ENODATA,
                    "NAS offline. This part of the file has not been cached");
        }
        pos += n;
    }
    return out;
}
Bytes Cache::read(const string &path, const struct stat &meta, int64_t offset, size_t count) {
    Bytes out(count);
    for (size_t pos = 0; pos < count;) {
        auto n = std::min(count - pos, size_t(sliceBytes - (offset + pos) % sliceBytes));
        part(path, meta, offset + pos, out.data() + pos, n);
        pos += n;
    }
    return out;
}
} // namespace vsfs
