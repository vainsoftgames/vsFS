// Test-only replacement for Storage.o. Simulate an unresponsive SMB read,
// a revoked descriptor and a late poll result without disrupting a real NAS.
// Build via Tests/stalls.sh. Nothing here is linked into the app.
#include "Storage.hpp"
#include <cassert>
#include <filesystem>
#include <fstream>
#include <future>
#include <iostream>
#include <thread>
#include <sys/clonefile.h>

using namespace vsfs;
using namespace std::chrono_literals;
namespace fs = std::filesystem;

static std::atomic<bool> stallFile{false}, stallProbe{false}, revoked{false};
static std::atomic<int> sleeping{0};
static std::atomic<bool> stallRename{false};
static std::atomic<ino_t> target{0};
static void stall() {
    ++sleeping;
    std::this_thread::sleep_for(7s);
    --sleeping;
}
static int lookup(int fd, const char *path, struct stat *s, int flags) {
    if (string(path) == "warm" && revoked.exchange(false)) {
        errno = EBADF;
        return -1;
    }
    int rc = fstatat(fd, path, s, flags);
    if (!rc && string(path) == "warm" && stallFile.exchange(false))
        stall();
    return rc;
}
static int spaceOf(int fd, struct statfs *s) {
    int rc = fstatfs(fd, s);
    struct stat probe{};
    if (stallProbe && !fstat(fd, &probe) && probe.st_ino == target && stallProbe.exchange(false))
        stall();
    return rc;
}
#define fstatat lookup
#define fstatfs spaceOf
#include "../Sources/Storage.cpp"
#undef fstatat
#undef fstatfs

static int commitName(int fd, const char *from, int dest, const char *to, unsigned flags) {
    int rc = renameatx_np(fd, from, dest, to, flags);
    if (rc == 0 && stallRename.exchange(false))
        stall();
    return rc;
}
#define renameatx_np commitName
#include "../Sources/Publish.cpp"
#undef renameatx_np

template <typename F> void waitFor(F ready, int seconds = 15) {
    auto end = Clock::now() + std::chrono::seconds(seconds);
    while (!ready()) {
        assert(Clock::now() < end);
        std::this_thread::sleep_for(15ms);
    }
}
static string read(Library &v) {
    auto bytes = v.read("warm", 0, 64).second;
    return string(bytes.begin(), bytes.end());
}
int main() {
    char scratch[] = "/private/tmp/vsfs-stalls-XXXXXX";
    assert(mkdtemp(scratch));
    string base = scratch;
    std::cout << "FIXTURE " << base << std::endl;
    Finally cleanup([&] { fs::remove_all(base); });
    Config cfg{base + "/HOT", base + "/COLD", base + "/drive", 8 * MiB, 16 * MiB, 86400, true, true};
    fs::create_directory(cfg.cold);
    auto identity = resolveRoots(cfg).first;
    struct stat folder{};
    assert(!stat(cfg.cold.c_str(), &folder));
    target = folder.st_ino;
    auto path = cfg.cold + "/warm";
    std::ofstream(path) << "original";
    {
        Library v(cfg, identity);
        assert(read(v) == "original");
        stallFile = true;
        auto begin = Clock::now();
        auto blocked = std::async(std::launch::async, [&] { return v.info("warm").size; });
        waitFor([] { return sleeping.load() == 1; }, 2);
        assert(blocked.wait_for(3500ms) == std::future_status::ready);
        assert(blocked.get() == 8 && !v.online() && sleeping);
        auto elapsed = Clock::now() - begin;
        begin = Clock::now();
        v.create("draft", false, true, {});
        v.write("draft", 0, {'h', 'i'}, true);
        assert(read(v) == "original" && v.info("draft").size == 2);
        assert(Clock::now() - begin < 1s && !v.due() && sleeping);
        std::ofstream(path) << "different generation";
        waitFor([&] { v.pollStorage(); return v.online(); }, 3);
        assert(read(v) == "different generation" && sleeping);
        waitFor([] { return !sleeping; });
        assert(read(v) == "different generation");
        std::cout << "PASS  7s stalled lookup fell back after "
                  << std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count()
                  << " ms. Local save and read while blocked, late result discarded\n";
        revoked = true;
        assert(v.info("warm").size == 20 && !v.online());
        waitFor([&] { v.pollStorage(); return v.online(); });
        assert(v.sync(false).sent == 1 && fs::file_size(cfg.cold + "/draft") == 2);
        std::cout << "PASS  revoked SMB descriptor, clean reattach and publication\n";

        v.create("upload", false, true, {});
        v.write("upload", 0, {'1'}, true);
        stallRename = true;
        auto commit = std::async(std::launch::async, [&] { return v.sync(false); });
        waitFor([] { return sleeping.load() == 1; }, 3);
        auto parked = base + "/parked";
        fs::rename(cfg.cold, parked);
        waitFor([&] { v.pollStorage(); return !v.online(); }, 4);
        begin = Clock::now();
        assert(read(v) == "different generation");
        v.create("other", false, true, {});
        v.write("other", 0, {'o', 'k'}, true);
        v.write("upload", 1, {'2'}, true);
        assert(v.read("upload", 0, 10).second == Bytes({'1','2'}));
        assert(Clock::now() - begin < 1s && sleeping);
        assert(commit.get().sent == 0);
        assert(!v.online());
        fs::rename(parked, cfg.cold);
        waitFor([&] { v.pollStorage(); return v.online(); });
        assert(v.sync(false).sent == 2);
        assert(fs::file_size(cfg.cold + "/other") == 2 && fs::file_size(cfg.cold + "/upload") == 2);
        std::cout << "PASS  lost rename acknowledgement, HOT access during blocked upload, later edit won\n";
    }
    {
        auto c = cfg;
        stallProbe = true;
        auto start = Clock::now();
        auto old = resolveRoots(c, true).first;
        assert(c.offlineStart && identity == old && sleeping && Clock::now() - start < 3500ms);
        Library v(c, old);
        assert(!v.online() && read(v) == "different generation");
        waitFor([&] { v.pollStorage(); return v.online(); }, 3);
        assert(sleeping);
        waitFor([] { return !sleeping; });
        std::cout << "PASS  unresponsive startup used previous binding, returned to online automatically\n";
        stallProbe = true;
        waitFor([&] { v.pollStorage(); return !v.online(); }, 5);
        assert(sleeping && read(v) == "different generation");
        // The stale check is still asleep. A newly verified binding must
        // restore the library without waiting for that descriptor.
        waitFor([&] { v.pollStorage(); return v.online(); }, 4);
        assert(sleeping && read(v) == "different generation");
        waitFor([] { return !sleeping; });
        v.pollStorage();
        assert(v.online() && read(v) == "different generation");
        std::cout << "PASS  hung background check, cached reads, verified reattach before late response\n";
    }
}

