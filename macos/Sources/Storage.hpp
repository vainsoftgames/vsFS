#pragma once

#include <CommonCrypto/CommonDigest.h>
#include <dirent.h>
#include <fcntl.h>
#include <sqlite3.h>
#include <sys/file.h>
#include <sys/mount.h>
#include <sys/stat.h>
#include <unistd.h>
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <condition_variable>
#include <cstdint>
#include <functional>
#include <list>
#include <map>
#include <memory>
#include <mutex>
#include <optional>
#include <shared_mutex>
#include <stdexcept>
#include <string>
#include <unordered_map>
#include <utility>
#include <vector>

namespace vsfs {
using std::string;
using std::vector;
using Bytes = vector<uint8_t>;
using Clock = std::chrono::steady_clock;
constexpr int64_t MiB = 1LL << 20;
constexpr size_t maxDirectoryBytes = 32 * MiB;
constexpr int64_t blockBytes = 4 * MiB;
constexpr int64_t sliceBytes = MiB / 2;
constexpr int64_t maxFile = INT64_MAX / 2;

struct PreparedRoot;
struct Config {
    string hot, cold, mount;
    int64_t budget, reserve;
    int64_t expirationSeconds;
    bool fixture, hidden;
    string remoteURL = "";
    string sessionKey = "";
    bool reservedPort = false;
    int64_t syncDelay = 15;
    string peerID = "";
    string replicas = "";
    bool offlineStart = false;
    std::shared_ptr<PreparedRoot> prepared{};
    const string &displayCold() const { return remoteURL.empty() ? cold : remoteURL; }
};

struct Error : std::runtime_error {
    int code;
    Error(int code, const string &message) : runtime_error(message), code(code) {}
};
[[noreturn]] void fail(int code, const string &message);
[[noreturn]] void systemError(const string &action, int code = errno);
void require(bool condition, int code, const string &why);
string quote(const string &s);
string nonce();
string canonical(const string &s);
string plannedPath(const string &path);
string folded(const string &s);
bool excluded(const string &component);
bool privateMetadata(const string &path);
string nameOf(const string &raw);
string parentOf(const string &path);
string baseOf(const string &path);
string childOf(const string &path, const string &name);
void validatePolicy(int64_t budget, int64_t reserve, int64_t expiry);
std::pair<string, string> resolveRoots(Config &config, bool resume = false);
string offlineIdentity(const Config &cfg);
string resumeRoot(Config &cfg);
class Database;
void verifyAnchor(Database &db, const string &path);
string sourceIdentity(const string &path, const struct statfs &fs);
bool disconnected(int error);
void prepareMount(const Config &config, bool create = true);
bool isMounted(const string &path, const string &source = "");

class FD {
    int value = -1;

  public:
    FD() = default;
    explicit FD(int fd, const string &why = "Open");
    ~FD() {
        if (value >= 0)
            close(value);
    }
    FD(const FD &) = delete;
    FD &operator=(const FD &) = delete;
    FD(FD &&other) noexcept : value(std::exchange(other.value, -1)) {}
    FD &operator=(FD &&other) noexcept {
        std::swap(value, other.value);
        return *this;
    }
    int get() const { return value; }
    struct stat stat() const;
    struct statfs space() const;
    void sync() const;
    void finish();
};
constexpr int dirFlags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;
constexpr int readFlags = O_RDONLY | O_NOFOLLOW | O_CLOEXEC | O_NONBLOCK;
constexpr int newFlags = O_RDWR | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC;

class Finally {
    std::function<void()> action;

  public:
    explicit Finally(std::function<void()> fn) : action(std::move(fn)) {}
    Finally(const Finally &) = delete;
    ~Finally() {
        if (action)
            action();
    }
    void cancel() { action = nullptr; }
};

void writeAll(int fd, const void *data, size_t len, int64_t offset);
void readAll(int fd, void *data, size_t len, int64_t offset);
string hex(const uint8_t *data, size_t len);
string sha(const void *data, size_t len);
inline string sha(const string &s) {
    return sha(s.data(), s.size());
}
string stream(int input, int64_t size, int output = -1, const std::function<void(int64_t)> &progress = {});
string version(const struct stat &s);
int64_t freeSpace(const struct statfs &s);
int64_t totalSpace(const struct statfs &s);
FD privateDir(int parent, const string &name);
void enumerate(int dir, const std::function<void(const dirent &)> &visit);

// Resolve every component relative to a held directory. Neither a linked
// ancestor nor a replaced final name may redirect a read or a publication.
class Cold {
    FD root;
    dev_t device = 0;
    bool smb = false;
    std::atomic<bool> connected{false};
    std::shared_ptr<std::atomic<unsigned>> reads;

  public:
    explicit Cold(const string &path);
    bool online() const { return connected.load(); }
    void offline() { connected = false; }
    void restore(Cold &replacement);
    void boundReads() { reads = std::make_shared<std::atomic<unsigned>>(0); }
    template <typename Job>
    auto reading(Job work, std::chrono::milliseconds limit = std::chrono::milliseconds(2000)) const;
    string nativeName(const string &name) const;
    int fd() const { return root.get(); }
    FD dir(const string &relative) const;
    FD openFile(const string &path) const;
    struct stat stat(const string &path) const;
    std::optional<struct stat> maybe(const string &path) const;
    void confirm(const string &path, const FD &file, const string &expected) const;
};

class Statement {
    sqlite3_stmt *q = nullptr;

  public:
    Statement(sqlite3 *db, const char *sql);
    ~Statement() { sqlite3_finalize(q); }
    Statement(const Statement &) = delete;
    Statement &bind(int n, const string &s);
    Statement &bind(int n, int64_t value);
    bool next();
    string text(int n) const;
    int64_t number(int n) const { return sqlite3_column_int64(q, n); }
};

class Database {
    sqlite3 *db = nullptr;
    std::recursive_mutex gate;

  public:
    explicit Database(const string &path, bool readOnly = false);
    Database(const Database &) = delete;
    ~Database() {
        if (db)
            sqlite3_close(db);
    }
    void exec(const char *sql);
    void query(const char *sql, const std::function<void(Statement &)> &f);
    void transaction(const std::function<void()> &f);
    void prepare(const string &identity);
};

struct Metrics {
    std::atomic<int64_t> hits{0}, fills{0}, bypasses{0}, coldRead{0}, hotRead{0}, staged{0}, uploaded{0},
        evicted{0}, activeFills{0}, seeded{0}, reusedForEdit{0}, refreshed{0}, published{0}, pulled{0},
        archived{0};
};

class Peer {
    uint64_t session = 0;

  public:
    Peer() = default;
    Peer(const Peer &) = delete;
    ~Peer();
    void stop();
    void start(const Config &cfg, Database &db);
    bool active() const { return session != 0; }
    uint64_t handle() const { return session; }
    static bool fetch(uint64_t session, const string &path, const struct stat &meta, int64_t offset, Bytes &data);
    void learn(const string &path, const struct stat &meta, int64_t offset, const string &object,
               const Bytes &data, uint64_t elapsed) const;
    std::array<uint64_t, 6> stats() const;
};

struct ReplicaEntry {
    string path, token;
    int64_t size = 0, modified = 0;
};
class Replicas {
    uint64_t session = 0;
  public:
    Replicas() = default;
    Replicas(const Replicas &) = delete;
    ~Replicas();
    bool active() const { return session != 0; }
    void start(const Config &cfg);
    bool entry(uint64_t index, ReplicaEntry &item) const;
    bool read(const string &token, int64_t offset, Bytes &data) const;
    // Six counters followed by four health metrics per server (at most four).
    std::array<int64_t, 22> stats() const;
};

class Cache {
    struct Object {
        string digest, stamp;
        int64_t size, touched, saved;
        std::list<string>::iterator position;
        unsigned users = 0;
    };
    const Config &cfg;
    Database &db;
    Cold &cold;
    Metrics &metrics;
    FD objects;
    std::mutex mutex;
    std::array<std::mutex, 97> fillLocks;
    std::unordered_map<string, uint64_t> readMasks;
    // SQLite persists last-use time. In memory, retain exact order even when
    // many chunks of a large file are read in the same second.
    std::list<string> lru;
    std::unordered_map<string, Object> index;
    int64_t used = 0, reserved = 0;
    bool makeSpace(int64_t bytes, bool dirty);
    void drop(const string &key);
    bool hit(const string &key, uint8_t *out, int64_t off, size_t count);
    void part(const string &path, const struct stat &meta, int64_t offset, uint8_t *out, size_t count,
              int seedFD = -1, int64_t lastUse = 0, bool small = false);

  public:
    Cache(const Config &cfg, Database &db, Cold &cold, int hot, Metrics &metrics);
    Bytes read(const string &path, const struct stat &meta, int64_t offset, size_t count);
    Bytes localRead(const string &path, const struct stat &meta, int64_t offset, size_t count);
    void seed(const string &path, const struct stat &meta, int staged);
    string stageOriginal(const string &path, const struct stat &meta, bool connected, int output);
    vector<string> tracked(string &after);
    bool stale(const string &path, const string &stamp);
    size_t refresh(const string &path, const std::optional<struct stat> &meta, size_t limit);
    void promote(const string &path, const struct stat &meta);
    void forget(const string &path);
    void protect(int64_t bytes);
    void release(int64_t bytes);
    void trim(bool all);
    std::pair<int64_t, int64_t> usage();
    Peer peer;
};

struct Pending {
    string path, id, base, digest;
    bool directory = false;
    Clock::time_point changed = Clock::now(), retry = {};
    uint64_t revision = 0;
    unsigned attempts = 0;
    string observed = "";
    bool waitingForClose = false;
    bool incomplete = false;
    Clock::time_point eligible(int64_t delay) const {
        return std::max(retry, changed + std::chrono::seconds(delay));
    }
};
struct Attr {
    bool directory = false;
    int64_t size = 0;
    timespec modified{}, changed{};
    uint32_t mode = 0;
    explicit Attr(const struct stat &s);
};
struct Changes {
    std::optional<int64_t> size;
    std::optional<timespec> mtime;
    std::optional<uint32_t> mode;
    std::optional<timespec> guard;
};
struct SyncResult {
    int sent = 0, pulled = 0, skipped = 0;
    vector<string> problems;
    string summary() const;
};

struct Recovery;
class Library {
    Config cfg;
    FD hot, lock, files;
    Cold cold;
    Database db;
    std::shared_ptr<Recovery> recovery;
    Replicas replicas;
    string replicaGroup;
    size_t replicaCursor = 0;
    Clock::time_point nextReplicaPass{};
    void enrollReplicas();
    Bytes replicaRead(const string &path, const struct stat &meta, int64_t offset, size_t count);
    std::mutex publisherLock;
    string committing; // folded name guarded by tree, one final NAS operation at a time
    Metrics metrics;
    std::unique_ptr<Cache> cache;
    // Namespace changes exclude requests using an old name. Long fills
    // share this lock, so other readers & metadata queries can continue.
    mutable std::shared_mutex tree;
    std::map<string, Pending> overlay;
    std::unordered_map<string, timespec> directoryTimes;
    void touchParent(const string &path);
    void changed(Pending &p);
    void setIncomplete(Pending &p, bool value);
    Pending *current(const Pending &p);
    void ensureCurrent(const Pending &p);
    FD snapshot(const Pending &p, struct stat &original);
    void preserve(const Pending &p, const FD &source, const struct stat &meta, const string &digest);
    string watchCursor;
    struct Observation {
        string stamp;
        Clock::time_point since;
    };
    std::map<string, Observation> observations;
    struct Recent {
        struct stat value;
        Clock::time_point until;
    };
    std::mutex recentLock;
    std::unordered_map<string, Recent> recent;
    mutable std::mutex activityLock;
    string syncingPath, direction, lastSync, lastPath;
    int64_t lastSyncTime = 0;
    int64_t progress = 0, goal = 0;
    std::map<string, string> conflicts;
    size_t unindexed = 0;
    mutable std::atomic<int64_t> coldFree{0}, coldTotal{0};

    void prepareRecovery(const string &identity);
    void saveMetadata(const string &path, const struct stat &s);
    void removeMetadata(const string &path);
    std::optional<struct stat> savedMetadata(const string &path, string *spelling = nullptr);
    std::optional<struct stat> published(const string &path);
    void lostCold(int error);
    string recoveryStatus() const;
    void remember(const string &path, const struct stat &s);
    void invalidate(const string &path);
    struct stat meta(const string &path, bool buffered = false);
    std::optional<struct stat> maybe(const string &path);
    Pending &stage(const string &path, bool dir, bool truncate, bool exclusive);
    void record(const Pending &p);
    void erase(const Pending &p);
    void set(Pending &p, const Changes &changes);
    void checkParent(const string &path);
    FD local(const Pending &p, bool writing = false) const;
    bool publish(const Pending &p, bool automatic);
    void adopt(const Pending &p, const struct stat &meta);
    void activity(const string &path, int64_t done, int64_t total, const string &flow = "upload");

  public:
    Library(Config config, const string &identity);
    Attr info(const string &path);
    vector<string> list(const string &path, size_t byteLimit = maxDirectoryBytes);
    std::pair<Attr, Bytes> read(const string &path, int64_t off, size_t count);
    Attr create(const string &path, bool dir, bool exclusive, const Changes &changes);
    Attr change(const string &path, const Changes &changes);
    Attr write(const string &path, int64_t off, const Bytes &data, bool stable);
    Attr commit(const string &path);
    void remove(const string &path, bool dir);
    void move(const string &from, const string &to);
    struct statfs capacity() const;
    bool due();
    void watch();
    SyncResult sync(bool automatic);
    void pollStorage();
    bool online() const { return cold.online(); }
    bool tracksOffline() const;
    void clean(bool all) {
        require(!all || online(), EBUSY, "Keep cached files while the NAS is offline");
        if (online())
            cache->trim(all);
    }
    void policy(int64_t budget, int64_t reserve, int64_t expiry, int64_t delay = 15);
    string status(bool mounted, const string &message, bool ok = true);
    const Config &config() const { return cfg; }
};

string response(bool ok, const string &message);
string offlineStatus(const Config &cfg, const string &message = "Unmounted",
                     const struct statfs *cold = nullptr);
} // namespace vsfs
