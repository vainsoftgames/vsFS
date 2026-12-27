#include "Bridge.h"
#include "NFS.hpp"
#include "NFS41.hpp"
#include <arpa/inet.h>
#include <csignal>
#include <cstring>
#include <iostream>
#include <poll.h>
#include <spawn.h>
#include <sstream>
#include <sys/socket.h>
#include <sys/un.h>
#include <sys/wait.h>
#include <sys/xattr.h>
#include <thread>
#include <crt_externs.h>

namespace vsfs {
namespace {
constexpr size_t maxRecord = 4 * MiB;
volatile sig_atomic_t interrupted = 0;
void stopRequested(int) {
    interrupted = 1;
}

class Tasks {
    std::mutex mutex;
    // Each outstanding WRITE ties up macOS socket buffers until our reply.
    // Pulling more requests off the socket only builds a backlog behind
    // Library::write's exclusive lock. Leave room for concurrent volumes.
    static constexpr size_t maxQueued = 8;
    std::condition_variable work, space;
    std::deque<std::function<void()>> queue;
    bool finished = false;
    vector<std::thread> workers;
    void worker() {
        for (;;) {
            std::unique_lock lock(mutex);
            work.wait(lock, [&] { return finished || !queue.empty(); });
            if (queue.empty())
                return;
            auto next = std::move(queue.front());
            queue.pop_front();
            space.notify_one();
            lock.unlock();
            try {
                next();
            } catch (const std::exception &e) {
                std::cerr << "vsFS task: " << e.what() << '\n';
            }
        }
    }

  public:
    explicit Tasks(size_t count) {
        for (size_t i = 0; i < count; ++i)
            workers.emplace_back([this] { worker(); });
    }
    void submit(std::function<void()> task) {
        std::unique_lock lock(mutex);
        space.wait(lock, [&] { return queue.size() < maxQueued; });
        queue.push_back(std::move(task));
        work.notify_one();
    }
    ~Tasks() {
        {
            std::lock_guard lock(mutex);
            finished = true;
        }
        work.notify_all();
        for (auto &t : workers)
            t.join();
    }
};
sockaddr_un address(const string &path) {
    sockaddr_un a{};
    a.sun_len = sizeof(a);
    a.sun_family = AF_UNIX;
    require(path.size() < sizeof(a.sun_path), ENAMETOOLONG, "Socket path is too long");
    memcpy(a.sun_path, path.c_str(), path.size() + 1);
    return a;
}
void options(int fd) {
    int yes = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &yes, sizeof(yes));
    fcntl(fd, F_SETFD, FD_CLOEXEC);
    timeval timeout{15, 0};
    setsockopt(fd, SOL_SOCKET, SO_SNDTIMEO, &timeout, sizeof(timeout));
}
FD listenAt(const string &path) {
    FD sock(socket(AF_UNIX, SOCK_STREAM, 0), "Create private socket");
    options(sock.get());
    auto addr = address(path);
    if (bind(sock.get(), reinterpret_cast<sockaddr *>(&addr), sizeof(addr)))
        systemError("Bind private socket");
    if (chmod(path.c_str(), 0600))
        systemError("Restrict socket permissions");
    if (listen(sock.get(), 12))
        systemError("Listen on private socket");
    return sock;
}
bool ready(int fd, int ms) {
    pollfd f{fd, POLLIN, 0};
    int r = poll(&f, 1, ms);
    if (r < 0 && errno != EINTR)
        systemError("Wait for socket");
    return r > 0 && f.revents;
}
void sendAll(int fd, const void *bytes, size_t size) {
    auto p = static_cast<const uint8_t *>(bytes);
    while (size) {
        auto n = send(fd, p, size, 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            systemError("Send local response", n == 0 ? ECONNRESET : errno);
        p += n;
        size -= n;
    }
}
bool receive(int fd, void *bytes, size_t size) {
    auto p = static_cast<uint8_t *>(bytes);
    while (size) {
        auto n = recv(fd, p, size, 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0)
            return false;
        p += n;
        size -= n;
    }
    return true;
}

struct Connection {
    FD fd;
    std::mutex writes;
    std::atomic<bool> done{false};
    std::thread loop;
    explicit Connection(FD socket) : fd(std::move(socket)) {}
    void sendPacket(const Bytes &reply) {
        if (reply.empty() || done)
            return;
        std::lock_guard guard(writes);
        auto header = htonl(uint32_t(reply.size()) | 0x80000000);
        sendAll(fd.get(), &header, 4);
        sendAll(fd.get(), reply.data(), reply.size());
    }
};
class NFSEndpoint {
    FD server;
    Protocol protocol;
    Tasks tasks{6};
    std::atomic<bool> stopping{false};
    vector<std::shared_ptr<Connection>> clients;
    std::thread listener;
    void readPackets(std::shared_ptr<Connection> client) {
        Finally done([&] { client->done = true; });
        try {
            while (!stopping) {
                Bytes packet;
                for (size_t fragment = 0;; ++fragment) {
                    uint32_t header;
                    if (!receive(client->fd.get(), &header, 4))
                        return;
                    header = ntohl(header);
                    auto n = header & 0x7fffffffU;
                    auto pos = packet.size();
                    if (fragment > 64 || n > maxRecord - pos)
                        return;
                    packet.resize(pos + n);
                    if (n && !receive(client->fd.get(), packet.data() + pos, n))
                        return;
                    if (header & 0x80000000U)
                        break;
                }
                tasks.submit([this, client, packet = std::move(packet)] {
                    client->sendPacket(protocol.reply(packet));
                });
            }
        } catch (const std::exception &e) {
            std::cerr << "vsFS stream: " << e.what() << '\n';
        }
    }
    void connections() {
        try {
            while (!stopping) {
                if (!ready(server.get(), 150))
                    continue;
                int raw = accept(server.get(), nullptr, nullptr);
                if (raw < 0)
                    continue;
                FD fd(raw);
                options(raw);
                std::erase_if(clients, [](auto &c) {
                    if (!c->done)
                        return false;
                    c->loop.join();
                    return true;
                });
                if (clients.size() >= 16)
                    continue;
                auto client = std::make_shared<Connection>(std::move(fd));
                clients.push_back(client);
                client->loop = std::thread([this, client] { readPackets(client); });
            }
        } catch (const std::exception &e) {
            std::cerr << "vsFS listener: " << e.what() << '\n';
        }
    }

  public:
    NFSEndpoint(Library &library, const string &path)
        : server(listenAt(path)), protocol(library), listener([this] { connections(); }) {}
    bool hasIcon() const { return protocol.hasIcon(); }
    ~NFSEndpoint() {
        stopping = true;
        listener.join();
        for (auto &c : clients)
            shutdown(c->fd.get(), SHUT_RDWR);
        for (auto &c : clients)
            c->loop.join();
    }
};
struct Runtime {
    string path;
    Runtime() {
        char pattern[] = "/private/tmp/vsfs-XXXXXX";
        if (!mkdtemp(pattern))
            systemError("Create private vsFS session folder");
        path = pattern;
    }
    ~Runtime() {
        unlink((path + "/nfs").c_str());
        unlink((path + "/control").c_str());
        rmdir(path.c_str());
    }
};
void spawnMount(const Config &cfg, const string &socket, const string &source) {
    // macOS rejects non-ASCII export names when mount_nfs is given -o nfc.
    // Name normalization happens in nameOf() at the private server boundary.
    // Keep 512 KiB reads. Cap each async write at 256 KiB so a default
    // 128-request window stays below this Mac's 42.7 MiB jumbo mbuf pool.
    // These are local socket options only. They do not configure the NAS.
    string flags = "vers=3,proto=ticotsord,port=" + socket + ",mountport=" + socket +
                   ",locallocks,noquota,nodev,nosuid,nocallumnt,soft,intr,retrycnt=0,nonfc,"
                   "acregmin=0,acregmax=0,acdirmin=1,acdirmax=1,nonegnamecache,readahead=3,rsize=524288,wsize=262144,"
                   "dsize=32768,nordirplus,deadtimeout=60";
    if (cfg.hidden)
        flags += ",nobrowse";
    vector<string> args = {"/sbin/mount_nfs", "-o", flags, source, cfg.mount};
    vector<char *> argv;
    for (auto &arg : args)
        argv.push_back(arg.data());
    argv.push_back(nullptr);
    pid_t pid;
    int e = posix_spawn(&pid, argv.front(), nullptr, nullptr, argv.data(), *_NSGetEnviron());
    if (e)
        systemError("Start macOS mount helper", e);
    int status;
    while (waitpid(pid, &status, 0) < 0) {
        if (errno != EINTR)
            systemError("Wait for mount helper");
    }
    require(WIFEXITED(status) && WEXITSTATUS(status) == 0, EIO,
            "macOS could not mount the drive. Check the empty local folder and NAS connection");
    require(isMounted(cfg.mount), EIO, "macOS did not attach the vsFS volume");
}
static string mountedSource(const string &path) {
    struct statfs value{};
    if (statfs(path.c_str(), &value))
        systemError("Check drive identity");
    require(path == value.f_mntonname && string(value.f_fstypename) == "nfs", EIO, "Unexpected mount");
    return value.f_mntfromname;
}
// Finder reads the big-endian kHasCustomIcon bit from the root. macOS
// stores this xattr in ._. through the private mount. Like other AppleDouble
// files it stays local, preserving any existing Finder flags and metadata.
static void markVolumeIcon(const string &mount, const string &source) {
    int fd = open(mount.c_str(), dirFlags);
    if (fd < 0)
        return;
    FD root(fd);
    struct statfs fs{};
    if (fstatfs(fd, &fs) || mount != fs.f_mntonname || source != fs.f_mntfromname ||
        strcmp(fs.f_fstypename, "nfs") != 0)
        return;
    std::array<unsigned char, 32> data{};
    constexpr auto key = "com.apple.FinderInfo";
    auto count = fgetxattr(fd, key, data.data(), data.size(), 0, 0);
    if ((count != ssize_t(data.size()) && !(count == -1 && errno == ENOATTR)) || (data[8] & 4))
        return;
    data[8] |= 4;
    if (fsetxattr(fd, key, data.data(), data.size(), 0, count < 0 ? XATTR_CREATE : XATTR_REPLACE))
        std::cerr << "vsFS could not mark the custom volume icon: " << strerror(errno) << '\n';
}
struct Session {
    string path, key, privateMount;
};
Session previous(const Config &cfg) {
    auto marker = cfg.hot + "/.vsfs-mac/live";
    int raw = open(marker.c_str(), readFlags);
    if (raw < 0 && errno == ENOENT)
        return {};
    FD f(raw, "Read live session");
    auto s = f.stat();
    require(S_ISREG(s.st_mode) && s.st_uid == getuid() && s.st_size > 0 && s.st_size < 256, EACCES,
            "Invalid HOT session file");
    string value(s.st_size, '\0');
    readAll(raw, value.data(), value.size(), 0);
    Session session;
    std::istringstream lines(value);
    std::getline(lines, session.path);
    std::getline(lines, session.key);
    std::getline(lines, session.privateMount);
    const string &path = session.path;
    const string prefix = "/private/tmp/vsfs-";
    require(path.starts_with(prefix) && path.size() == prefix.size() + 6 &&
                path.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
                                       prefix.size()) == string::npos,
            EINVAL, "Invalid session path");
    struct stat dir{};
    if (lstat(path.c_str(), &dir) == 0)
        require(S_ISDIR(dir.st_mode) && dir.st_uid == getuid() && !(dir.st_mode & 0077), EACCES,
                "Unsafe session folder");
    else if (errno != ENOENT)
        systemError("Inspect previous session");
    return session;
}
// A terminated process may leave the kernel volume attached. Never rely on
// a stale PID or an unavailable socket to decide that a volume can be ejected.
// Acquire the same lock as the live library, then match the exact private
// mount source and profile. No force-unmount, no edits to pending files.
bool recover(const Config &cfg) {
    string root = cfg.hot + "/.vsfs-mac/";
    if (access((root + "live").c_str(), F_OK))
        return false;
    FD lock(open((root + "lock").c_str(), O_RDWR | O_CLOEXEC | O_NOFOLLOW), "Check HOT ownership");
    require(lock.space().f_flags & MNT_LOCAL, EINVAL,
            "Use local HOT storage to recover an interrupted session");
    if (flock(lock.get(), LOCK_EX | LOCK_NB))
        fail(EBUSY, "This HOT folder is already in use");
    auto old = previous(cfg);
    if (old.path.empty())
        return false;
    require(old.key == cfg.sessionKey, EXDEV,
            "Reopen the original volume to recover the interrupted session");
    auto source = "<" + old.path + "/nfs>:/" + nameOf(baseOf(cfg.mount));
    if (isMounted(cfg.mount, source) && unmount(cfg.mount.c_str(), 0))
        systemError("Close open files on the interrupted vsFS volume and try again");
    if (!old.privateMount.empty()) {
        auto remote = Export::parse(cfg.cold, cfg.fixture);
        NFSMount::recover(old.privateMount, remote.endpoint());
    }
    for (auto name : {"/nfs", "/control"}) {
        auto socket = old.path + name;
        struct stat s{};
        if (!lstat(socket.c_str(), &s) && S_ISSOCK(s.st_mode) && s.st_uid == getuid())
            unlink(socket.c_str());
    }
    rmdir(old.path.c_str());
    if (unlink((root + "live").c_str()) && errno != ENOENT)
        systemError("Clear old session record");
    return true;
}
string control(const Config &cfg, const string &command) {
    auto session = previous(cfg);
    auto &path = session.path;
    if (path.empty())
        return "";
    auto addr = address(path + "/control");
    FD socketFD(socket(AF_UNIX, SOCK_STREAM, 0), "Contact vsFS");
    options(socketFD.get());
    if (connect(socketFD.get(), reinterpret_cast<sockaddr *>(&addr), sizeof(addr))) {
        if (errno == ENOENT || errno == ECONNREFUSED)
            return "";
        systemError("Connect to vsFS");
    }
    uid_t uid;
    gid_t gid;
    require(!getpeereid(socketFD.get(), &uid, &gid) && uid == getuid(), EACCES, "Wrong session owner");
    // A config edited while a drive is running must never push into the
    // previous library just because it points at the same HOT directory.
    string request = cfg.sessionKey + " " + command;
    if (command == "apply") {
        request += " " + std::to_string(cfg.budget) + " " + std::to_string(cfg.reserve) + " " +
                   std::to_string(cfg.expirationSeconds) + " " + std::to_string(cfg.syncDelay);
    }
    sendAll(socketFD.get(), request.data(), request.size());
    shutdown(socketFD.get(), SHUT_WR);
    string response;
    char chunk[8192];
    for (;;) {
        auto n = recv(socketFD.get(), chunk, sizeof(chunk), 0);
        if (n < 0 && errno == EINTR)
            continue;
        if (n < 0)
            systemError("Read command result");
        if (!n)
            break;
        response.append(chunk, n);
        require(response.size() <= 64 * MiB, EFBIG, "Control reply too large");
    }
    require(!response.empty(), EIO, "Lost the connection to vsFS");
    return response;
}
void writeMarker(const string &marker, const string &runtime) {
    string temp = marker + "-" + nonce();
    FD file(open(temp.c_str(), newFlags, 0600), "Register vsFS session");
    Finally undo([&] { unlink(temp.c_str()); });
    writeAll(file.get(), runtime.data(), runtime.size(), 0);
    file.sync();
    if (rename(temp.c_str(), marker.c_str()))
        systemError("Register live session");
}
void replyTo(int client, const string &message) {
    try {
        sendAll(client, message.data(), message.size());
    } catch (const Error &) { /* The client exited. Do not interrupt a publication. */
    }
}
string serve(Library &library, bool cli) {
    auto &cfg = library.config();
    Runtime runtime;
    string socket = runtime.path + "/nfs";
    auto name = nameOf(baseOf(cfg.mount));
    require(name.find_first_of(":,\r\n") == string::npos, EINVAL, "Invalid volume name");
    string source = "<" + socket + ">:/" + name;
    NFSEndpoint nfs(library, socket);
    FD commands = listenAt(runtime.path + "/control");
    auto marker = cfg.hot + "/.vsfs-mac/live";
    prepareMount(cfg);
    if (cli)
        interrupted = 0;
    auto oldInt = cli ? signal(SIGINT, stopRequested) : nullptr;
    auto oldTerm = cli ? signal(SIGTERM, stopRequested) : nullptr;
    Finally reset([&] {
        if (cli) {
            signal(SIGINT, oldInt);
            signal(SIGTERM, oldTerm);
        }
    });
    spawnMount(cfg, socket, source);
    auto mounted = mountedSource(cfg.mount);
    Finally rollback([&] {
        try {
            if (isMounted(cfg.mount, mounted))
                unmount(cfg.mount.c_str(), 0);
        } catch (...) {
        }
    });
    if (nfs.hasIcon())
        markVolumeIcon(cfg.mount, source);
    writeMarker(marker,
                runtime.path + "\n" + cfg.sessionKey + "\n" + (cfg.remoteURL.empty() ? "" : cfg.cold));
    Finally unregister([&] { unlink(marker.c_str()); });
    if (cli)
        std::cout << library.status(true, library.online() ? "Mounted" : "Mounted offline. Sync will resume after reconnect") << std::endl;
    bool stop = false;
    std::atomic<bool> syncing{false};
    std::thread publisher;
    Finally join([&] {
        if (publisher.joinable())
            publisher.join();
    });
    std::mutex watchLock;
    std::condition_variable watchWake;
    bool watchStop = false;
    std::thread watcher([&] {
        std::unique_lock lock(watchLock);
        while (!watchWake.wait_for(lock, std::chrono::seconds(2), [&] { return watchStop; })) {
            lock.unlock();
            try {
                library.watch();
            } catch (const std::exception &e) {
                std::cerr << "vsFS refresh: " << e.what() << '\n';
            }
            lock.lock();
        }
    });
    auto stopWatch = [&] {
        {
            std::lock_guard lock(watchLock);
            watchStop = true;
        }
        watchWake.notify_all();
        if (watcher.joinable())
            watcher.join();
    };
    Finally stopWatcher(stopWatch);
    auto nextSync = Clock::now();
    auto runSync = [&](std::shared_ptr<FD> client) {
        require(!syncing, EBUSY, "A sync is already running");
        if (publisher.joinable())
            publisher.join();
        syncing = true;
        publisher = std::thread([&, client] {
            Finally done([&] { syncing = false; });
            try {
                auto result = library.sync(!client);
                if (client)
                    replyTo(client->get(), library.status(true, result.summary(), result.problems.empty()));
            } catch (const std::exception &e) {
                if (client)
                    replyTo(client->get(), response(false, e.what()));
                else
                    std::cerr << "vsFS sync: " << e.what() << '\n';
            }
        });
    };
    auto interval = [&] {
        return std::chrono::seconds(
            cfg.expirationSeconds > 0 ? std::clamp<int64_t>(cfg.expirationSeconds / 4, 1, 30) : 30);
    };
    auto nextClean = Clock::now() + interval();
    auto nextCheck = Clock::now() + std::chrono::seconds(1);
    auto detach = [&] {
        require(!syncing, EBUSY, "Wait for sync to finish before unmounting");
        if (isMounted(cfg.mount, mounted) && unmount(cfg.mount.c_str(), 0)) {
            if (errno == EBUSY)
                fail(EBUSY, "Drive in use. Close open files and Finder windows, then try again");
            systemError("Unmount drive");
        }
        stop = true;
    };
    while (!stop) {
        if (cli && interrupted && !syncing) {
            interrupted = 0;
            try {
                detach();
                break;
            } catch (const Error &e) {
                std::cerr << "vsFS: " << e.what() << '\n';
            }
        }
        if (Clock::now() >= nextCheck) {
            if (!isMounted(cfg.mount, mounted))
                break; // Finder ejected it
            nextCheck = Clock::now() + std::chrono::seconds(1);
        }
        try {
            library.pollStorage();
        } catch (const std::exception &e) {
            std::cerr << "vsFS connection: " << e.what() << '\n';
        }
        if (Clock::now() >= nextClean) {
            try {
                library.clean(false);
            } catch (const Error &e) {
                std::cerr << "vsFS cleanup: " << e.what() << '\n';
            }
            nextClean = Clock::now() + interval();
        }
        if (!syncing && Clock::now() >= nextSync) {
            if (library.due())
                runSync(nullptr);
            nextSync = Clock::now() + std::chrono::milliseconds(250);
        }
        if (!ready(commands.get(), 200))
            continue;
        int raw = accept(commands.get(), nullptr, nullptr);
        if (raw < 0)
            continue;
        auto client = std::make_shared<FD>(raw);
        options(raw);
        uid_t uid;
        gid_t gid;
        if (getpeereid(raw, &uid, &gid) || uid != getuid())
            continue;
        if (!ready(raw, 1000))
            continue;
        char buffer[192];
        size_t length = 0;
        while (length < sizeof(buffer) && ready(raw, 1000)) {
            auto n = recv(raw, buffer + length, sizeof(buffer) - length, 0);
            if (n <= 0)
                break;
            length += n;
        }
        if (!length || length == sizeof(buffer))
            continue;
        string request(buffer, length);
        try {
            require(request.starts_with(cfg.sessionKey + " "), EXDEV,
                    "HOT is mounted with different settings. Select the original volume first");
            auto action = request.substr(cfg.sessionKey.size() + 1);
            if (action == "unmount") {
                detach();
                replyTo(raw, response(true, "Unmounted"));
            } else if (action == "status" || action == "pending" || action == "doctor") {
                if (action == "doctor") {
                    library.info("");
                    library.capacity();
                }
                replyTo(raw, library.status(true, library.online() ? "Mounted" : "Mounted offline. Sync will resume after reconnect"));
            } else if (action.starts_with("apply ")) {
                require(!syncing, EBUSY, "Wait for sync before changing HOT settings");
                std::istringstream input(action.substr(6));
                int64_t budget, reserve, expiry, delay;
                require(bool(input >> budget >> reserve >> expiry >> delay) && input.eof(), EINVAL,
                        "Invalid cache policy");
                library.policy(budget, reserve, expiry, delay);
                nextClean = Clock::now() + interval();
                replyTo(raw, library.status(true, "Cache and sync settings applied"));
            } else if (action == "evict") {
                library.clean(true);
                replyTo(raw, library.status(true, "Cleared unused cache blocks"));
            } else if (action == "push" || action == "push-edits") {
                runSync(client);
            } else
                fail(EINVAL, "Unknown command");
        } catch (const std::exception &e) {
            replyTo(raw, response(false, e.what()));
        }
    }
    stopWatch();
    if (publisher.joinable())
        publisher.join();
    if (cfg.expirationSeconds == -1 && library.online())
        library.clean(true);
    rollback.cancel();
    return response(true, "Unmounted");
}
string perform(Config cfg, const string &cmd) {
    cfg.sessionKey = sha(cfg.hot + '\0' + cfg.cold + '\0' + cfg.mount);
    if (cmd != "serve" && cmd != "app-mount") {
        auto result = control(cfg, cmd);
        if (!result.empty())
            return result;
        if (cmd == "status" || cmd == "pending")
            return offlineStatus(cfg);
        if (cmd == "unmount" && recover(cfg))
            return response(true, "Interrupted session released. Pending data retained");
        require(cmd == "doctor", ENODEV, "Mount the drive first");
    } else {
        recover(cfg);
    }
    std::optional<NFSMount> remote;
    if (cfg.cold.starts_with("nfs://")) {
        cfg.remoteURL = cfg.cold;
        auto endpoint = Export::parse(cfg.cold, cfg.fixture);
        remote.emplace(endpoint, cmd == "doctor", cfg.reservedPort);
        cfg.cold = remote->path();
    }
    auto [identity, kind] = resolveRoots(cfg, cmd == "serve" || cmd == "app-mount");
    // A mounted NFS directory can also be selected via the folder chooser.
    // The peer generation format is specific to SMB. Keep those mounts local.
    if ((!cfg.fixture && kind != "smbfs") || !cfg.remoteURL.empty()) {
        cfg.peerID.clear();
        cfg.replicas.clear();
    }
    if (cmd == "doctor") {
        // A preflight must not bind a new cache to an unconfirmed choice,
        // sweep existing objects or leave an empty volume in the home folder.
        prepareMount(cfg, false);
        FD hot(open(cfg.hot.c_str(), dirFlags), "Open HOT");
        auto test = ".vsfs-probe-" + nonce();
        FD probe(openat(hot.get(), test.c_str(), newFlags, 0600), "Test HOT access");
        if (unlinkat(hot.get(), test.c_str(), 0))
            systemError("Remove HOT probe");
        string path = cfg.hot + "/.vsfs-mac/index.sqlite";
        if (access(path.c_str(), F_OK) == 0) {
            Database db(path, true);
            db.query("SELECT root FROM source WHERE id=1", [&](auto &q) {
                require(q.next() && q.text(0) == identity, EXDEV,
                        "This HOT folder belongs to another COLD library. Choose a separate HOT folder");
            });
            if (kind == "smbfs")
                verifyAnchor(db, cfg.cold);
            db.query("PRAGMA quick_check(1)", [](auto &q) {
                require(q.next() && q.text(0) == "ok", EIO,
                        "Preserve HOT for recovery. Its index needs attention");
            });
        } else if (errno != ENOENT)
            systemError("Check HOT index");
        Cold cold(cfg.cold);
        FD listing = cold.dir("");
        auto volume = listing.space();
        return offlineStatus(cfg, "Ready. COLD uses " + kind + " and HOT uses local APFS", &volume);
    }
    Library library(cfg, identity);
    return serve(library, cmd == "serve");
}
} // namespace
} // namespace vsfs
extern "C" char *vsfs_run(const char *action, const char *hot, const char *cold, const char *mountPoint,
                          int64_t cacheBytes, int64_t reserveBytes, int64_t expirationSeconds,
                          int32_t fixture, int32_t hidden, int32_t reservedPort, int64_t syncDelay,
                          const char *peerID, const char *replicas) {
    try {
        vsfs::Config cfg{hot,          cold,       mountPoint, cacheBytes, reserveBytes, expirationSeconds,
                         fixture != 0, hidden != 0};
        cfg.reservedPort = reservedPort != 0;
        vsfs::require(syncDelay >= 1 && syncDelay <= 3600, EINVAL,
                      "Set sync delay between 1 and 3600 seconds");
        cfg.syncDelay = syncDelay;
        if (peerID)
            cfg.peerID = peerID;
        if (replicas)
            cfg.replicas = replicas;
        return strdup(vsfs::perform(std::move(cfg), action).c_str());
    } catch (const std::exception &e) {
        return strdup(vsfs::response(false, e.what()).c_str());
    }
}
// Only walk the virtual namespace. Never follow a symlink, another mount,
// a hidden metadata path, or a directory left behind after eject.
extern "C" int32_t vsfs_link_item(const char *mountPoint, const char *relative) {
    using namespace vsfs;
    try {
        if (!mountPoint || !relative)
            return -1;
        string path(relative);
        FD dir(open(mountPoint, dirFlags), "Open vsFS drive");
        auto fs = dir.space();
        string source(fs.f_mntfromname);
        if (string(mountPoint) != fs.f_mntonname || strcmp(fs.f_fstypename, "nfs") ||
            !source.starts_with("</private/tmp/vsfs-") || source.find("/nfs>:/") == string::npos)
            return -1;
        auto device = dir.stat().st_dev;
        if (path.empty())
            return 1;
        size_t pos = 0;
        while (pos < path.size()) {
            auto end = path.find('/', pos);
            auto item = nameOf(path.substr(pos, end - pos));
            if (privateMetadata(item))
                return -1;
            struct stat s{};
            if (fstatat(dir.get(), item.c_str(), &s, AT_SYMLINK_NOFOLLOW) ||
                s.st_dev != device || (!S_ISDIR(s.st_mode) && !S_ISREG(s.st_mode)))
                return -1;
            if (end == string::npos)
                return S_ISDIR(s.st_mode) ? 1 : 0;
            dir = FD(openat(dir.get(), item.c_str(), dirFlags), "Open vsFS subfolder");
            if (dir.stat().st_dev != device)
                return -1;
            pos = end + 1;
        }
    } catch (...) {
        return -1;
    }
    return -1;
}
extern "C" void vsfs_free(char *response) {
    free(response);
}
