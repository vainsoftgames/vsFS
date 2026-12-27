#include "Storage.hpp"
#include "Directory.hpp"
#include "NFS.hpp"
#include "NFS41.hpp"
#include <cassert>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <thread>

using namespace vsfs;
namespace fs = std::filesystem;

struct Fixture {
    string base;
    Config cfg;
    string id;
    Fixture() {
        char scratch[] = "/private/tmp/vsfs-core-XXXXXX";
        auto p = mkdtemp(scratch);
        assert(p);
        base = p;
        cfg = {base + "/HOT", base + "/COLD", base + "/drive", 8 * MiB, 16 * MiB, 30 * 86400, true, true};
        fs::create_directory(cfg.cold);
        id = resolveRoots(cfg).first;
    }
    ~Fixture() { fs::remove_all(base); }
};
static void put(const string &path, const string &data) {
    std::ofstream f(path, std::ios::binary);
    f << data;
    f.close();
    assert(f);
}
static string get(const string &path) {
    std::ifstream f(path, std::ios::binary);
    assert(f.good());
    return {std::istreambuf_iterator<char>(f), std::istreambuf_iterator<char>()};
}
template <class F> void rejects(F f) {
    try {
        f();
    } catch (const Error &) {
        return;
    }
    throw std::runtime_error("Expected rejection");
}
static string asText(const Bytes &b) {
    return string(b.begin(), b.end());
}
template <class F> void rejectsOversize(F f) {
    try {
        f();
    } catch (const Error &e) {
        assert(e.code == EFBIG);
        return;
    }
    throw std::runtime_error("Expected a listing limit error");
}
static void listingLimits() {
    Fixture f;
    put(f.cfg.cold + "/saved", "original");
    {
        Library v(f.cfg, f.id);
        assert(v.info("saved").size == 8);
        fs::remove(f.cfg.cold + "/saved");
        put(f.cfg.cold + "/one", "1");
        put(f.cfg.cold + "/two", "2");
        Cold cold(f.cfg.cold);
        for (bool bulk : {false, true}) {
            auto bytes = maxDirectoryBytes - directory::read(cold, "", bulk).budget.bytes;
            assert(directory::read(cold, "", bulk, {bytes}).names.size() == 2);
            rejectsOversize([&] { directory::read(cold, "", bulk, {bytes - 1}); });
            rejectsOversize([&] { directory::read(cold, "", bulk, {maxDirectoryBytes, 1}); });
        }
        auto bytes = maxDirectoryBytes - directory::read(cold, "", v.tracksOffline()).budget.bytes;
        rejectsOversize([&] { v.list("", bytes - 1); });
        v.create("draft", false, true, {});
        rejectsOversize([&] { v.list("", bytes); });
        assert(v.online());
    }
    // Neither failed scan may remove "saved" or publish a partial index.
    fs::rename(f.cfg.cold, f.base + "/parked");
    auto missing = f.cfg;
    auto identity = resolveRoots(missing, true).first;
    Library offline(missing, identity);
    assert(!offline.online());
    assert(offline.list("") == vector<string>({"draft", "saved"}));
    DirectoryView staged;
    staged.put("draft", "draft");
    rejectsOversize([&] { offline.list("", maxDirectoryBytes - staged.budget.bytes); });

    DirectorySnapshots cache(384);
    auto first = std::make_shared<DirectorySnapshots::Listing>(2, vector<string>{"one"});
    auto second = std::make_shared<DirectorySnapshots::Listing>(2, vector<string>{"two"});
    cache.retain(1, first);
    assert(cache.find(1, 2) == first && !cache.find(1, 3));
    cache.retain(2, second);
    assert(!cache.find(1, 2) && cache.find(2, 2) == second);
    auto large = std::make_shared<DirectorySnapshots::Listing>(2, vector<string>{"small"});
    large->names[0].reserve(512);
    rejectsOversize([&] { cache.retain(3, large); });
    assert(cache.find(2, 2) == second && !cache.find(3, 2));
    std::cout << "PASS  complete directory listings, preserved offline index and bounded NFS snapshots\n";
}
static void reads() {
    Fixture f;
    auto cold = f.cfg.cold;
    auto root = f.cfg.hot + "/.vsfs-mac";
    put(cold + "/α.txt", "abcdef");
    put(cold + "/big", string(12 * MiB, 'x') + "tail");
    fs::create_symlink("/etc/hosts", cold + "/link");
    fs::create_directory_symlink("/etc", cold + "/escape");
    put(cold + "/.vsfs-upload-x", "secret");
    {
        Library v(f.cfg, f.id);
        assert(v.list("").size() == 2);
        assert(v.info("α.txt").size == 6);
        assert(v.status(true, "").find("\"fills\":0") != string::npos);
        rejects([&] { v.read("link", 0, 1); });
        rejects([&] { v.info("escape/hosts"); });
        rejects([&] { v.info("../HOT"); });
        rejects([&] { v.info(".vsfs-upload-x"); });
        rejects([&] { v.remove("big", false); });
        rejects([&] { Library other(f.cfg, f.id); });
        vector<std::thread> readers;
        for (int i = 0; i < 16; i++)
            readers.emplace_back([&] { assert(asText(v.read("α.txt", 2, 999).second) == "cdef"); });
        for (auto &r : readers)
            r.join();
        assert(v.status(true, "").find("\"fills\":1,") != string::npos);
        assert(v.read("α.txt", 10, 5).second.empty());
        assert(asText(v.read("big", 12 * MiB - 2, 6).second) == "xxtail");
        for (int i = 0; i < 3; i++)
            assert(v.read("big", i * 4 * MiB, 4).second == Bytes(4, 'x'));
        size_t used = 0;
        for (auto &e : fs::directory_iterator(root + "/objects"))
            used += e.file_size();
        assert(used <= 8 * MiB);
        v.clean(true);
        assert(fs::is_empty(root + "/objects"));
        assert(asText(v.read("α.txt", 0, 6).second) == "abcdef");
    }
    {
        Library v(f.cfg, f.id);
        assert(asText(v.read("α.txt", 0, 6).second) == "abcdef");
        assert(v.status(true, "").find("\"hits\":1,") != string::npos);
        for (auto &e : fs::directory_iterator(root + "/objects"))
            put(e.path(), "fault!");
        assert(asText(v.read("α.txt", 0, 6).second) == "abcdef");
        put(cold + "/α.txt", "changed");
        assert(v.info("α.txt").size == 7);
        assert(asText(v.read("α.txt", 0, 7).second) == "changed");
    }
    {
        f.cfg.reserve = 1LL << 50;
        Library v(f.cfg, f.id);
        assert(asText(v.read("big", 0, 2).second) == "xx");
        assert(v.status(true, "").find("\"bypasses\":1,") != string::npos);
        rejects([&] { v.create("no-space", false, true, {}); });
    }
    std::cout
        << "PASS  metadata, concurrent fill, offsets, boundaries, quota, restart, integrity, confinement\n";
}
static void writes() {
    Fixture f;
    auto cold = f.cfg.cold;
    put(cold + "/old", "abc");
    {
        Library v(f.cfg, f.id);
        v.create("folder", true, true, {});
        v.create("folder/new", false, true, {});
        v.write("folder/new", 0, {'a', 'b', 'c'}, false);
        v.commit("folder/new");
        v.move("folder", "renamed");
        v.move("renamed/new", "renamed/résumé");
        v.write("old", 1, {'Z'}, true);
        v.clean(true);
        assert(!fs::exists(cold + "/renamed"));
        assert(get(cold + "/old") == "abc");
        assert(asText(v.read("old", 0, 5).second) == "aZc");
        rejects([&] { v.remove("old", false); });
        rejects([&] { v.remove("renamed", true); });
        v.create("tmp", false, true, {});
        v.remove("tmp", false);
    }
    assert(offlineStatus(f.cfg).find("\"pendingBytes\":6") != string::npos);
    {
        Library v(f.cfg, f.id);
        assert(asText(v.read("renamed/résumé", 0, 5).second) == "abc");
        auto report = v.sync(false);
        assert(report.problems.empty() && report.sent == 3 && report.skipped == 0);
        assert(get(cold + "/renamed/résumé") == "abc");
        assert(get(cold + "/old") == "aZc");
        bool backup = false;
        for (auto &e : fs::directory_iterator(cold))
            if (e.path().filename().string().starts_with(".vsfs-previous-"))
                backup = get(e.path()) == "abc";
        assert(backup);
        v.write("old", 0, {'C'}, true);
        put(cold + "/old", "elsewhere");
        assert(v.sync(false).pulled == 1);
        assert(get(cold + "/old") == "elsewhere");
        assert(asText(v.read("old", 0, 100).second) == "elsewhere");
        bool archived = false;
        for (auto &e : fs::directory_iterator(f.cfg.hot + "/.vsfs-mac/versions"))
            if (e.path().extension() != ".json" && get(e.path()) == "CZc")
                archived = true;
        assert(archived);
        v.create("fresh", false, true, {});
        v.write("fresh", 0, {'!'}, true);
        put(cold + "/fresh", "collision");
        assert(v.sync(false).pulled == 1);
        assert(get(cold + "/fresh") == "collision");
        v.create("same", false, true, {});
        v.write("same", 0, {'!'}, true);
        put(cold + "/same", "!");
        assert(v.sync(false).sent == 1);
        assert(v.sync(false).sent == 0);
    }
    rejects([&] { Library wrong(f.cfg, "another-library"); });
    auto bad = f.cfg;
    bad.mount = bad.cold + "/mount";
    rejects([&] { resolveRoots(bad); });
    bad = f.cfg;
    bad.fixture = false;
    rejects([&] { resolveRoots(bad); });
    std::cout
        << "PASS  durable staging, rename, restart, automatic direction, backup, conflicts, idempotency, "
           "path guards\n";
}
static void tiesAndFailure() {
    Fixture f;
    auto target = f.cfg.cold + "/test";
    put(target, "original");
    timespec dates[2] = {{0, UTIME_OMIT}, {1622222222, 25000}};
    assert(utimensat(AT_FDCWD, target.c_str(), dates, 0) == 0);
    Changes time;
    time.mtime = dates[1];
    {
        Library v(f.cfg, f.id);
        v.write("test", 0, {'X'}, true);
        v.change("test", time);
        assert(v.sync(false).sent == 1);
        assert(get(target) == "Xriginal");
        assert(asText(v.read("test", 0, 8).second) == "Xriginal");
        v.write("test", 0, {'Y'}, true);
        v.change("test", time);
        put(target, "external");
        assert(utimensat(AT_FDCWD, target.c_str(), dates, 0) == 0);
        assert(v.sync(false).pulled == 1);
        assert(get(target) == "external");
        assert(asText(v.read("test", 0, 8).second) == "external");
        v.write("test", 0, {'Z'}, true);
        v.policy(4 * MiB, 1LL << 50, 0, 1);
        rejects([&] { v.write("test", 11, {'?'}, true); });
        assert(v.sync(false).skipped == 1 && get(target) == "external");
        assert(v.status(true, "").find("\"incomplete\":true") != string::npos);
    }
    assert(offlineStatus(f.cfg).find("\"incomplete\":true") != string::npos);
    {
        Library v(f.cfg, f.id);
        assert(v.sync(false).skipped == 1 && get(target) == "external");
        Changes clean;
        clean.size = 0;
        v.change("test", clean);
        v.write("test", 0, {'o', 'k'}, true);
        assert(v.sync(false).sent == 1 && get(target) == "ok");
        rejects([&] { v.policy(4 * MiB, 16 * MiB, 10, 0); });
        rejects([&] { v.policy(4 * MiB, 16 * MiB, 10, 3601); });
    }
    std::cout << "PASS  equal clocks, failed partial write protection through restart, fresh save recovery\n";
}
static void cachePolicy() {
    Fixture f;
    put(f.cfg.cold + "/large", string(9 * sliceBytes, 'a'));
    Library lib(f.cfg, f.id);
    auto read = [&](int block) { assert(lib.read("large", sliceBytes * block, 1).second[0] == 'a'); };
    for (int i = 0; i < 9; ++i)
        read(i);
    read(0);
    assert(lib.status(true, "").find("\"fills\":9,") != string::npos);
    lib.policy(4 * MiB, 16 * MiB, 0);
    read(0);
    assert(lib.status(true, "").find("\"fills\":9,") != string::npos);
    read(1);
    assert(lib.status(true, "").find("\"fills\":10,") != string::npos);
    rejects([&] { lib.policy(0, 0, -5); });
    lib.policy(4 * MiB, 1LL << 50, 0);
    assert(lib.status(true, "").find("\"cacheBytes\":0,") != string::npos);
    read(2);
    assert(lib.status(true, "").find("\"bypasses\":1,") != string::npos);
    std::cout << "PASS  exact LRU order under pressure and live cache resizing\n";
}
static void wifi() {
    Fixture f;
    f.cfg.budget = 32 * MiB;
    string data(3 * blockBytes + 371, 'm');
    for (size_t i = 0; i < data.size(); ++i)
        data[i] = char((i / 353 + i) % 113);
    put(f.cfg.cold + "/sample", data);
    put(f.cfg.cold + "/partial", data);
    put(f.cfg.cold + "/replace", data);
    {
        Library lib(f.cfg, f.id);
        // Sniffing a single byte never triggers a full-window fetch.
        assert(lib.read("sample", 0, 1).second[0] == data[0]);
        assert(lib.status(true, "").find("\"coldRead\":524288,") != string::npos);
        for (int64_t off = 0; off < (int64_t)data.size(); off += sliceBytes)
            assert(asText(lib.read("sample", off, sliceBytes).second) == data.substr(off, sliceBytes));
        auto report = lib.status(true, "");
        assert(report.find("\"coldRead\":" + std::to_string(data.size()) + ",") != string::npos);
        assert(report.find("\"fills\":11,") != string::npos);
        assert(asText(lib.read("partial", sliceBytes * 3, 77).second) == data.substr(3 * sliceBytes, 77));
    }
    {
        Library lib(f.cfg, f.id);
        auto info = lib.info("replace");
        Changes noOp;
        noOp.mtime = info.modified;
        lib.change("replace", noOp);
        assert(lib.status(true, "").find("\"pending\":[]") != string::npos);
        Changes reset;
        reset.size = 0;
        lib.change("replace", reset);
        assert(lib.status(true, "").find("\"coldRead\":0,") != string::npos);
        lib.write("sample", 99, {'Z'}, true);
        auto report = lib.status(true, "");
        assert(report.find("\"coldRead\":0,") != string::npos);
        assert(report.find("\"reusedForEdit\":" + std::to_string(data.size()) + ",") != string::npos);
        lib.write("partial", 99, {'Z'}, true);
        assert(lib.status(true, "").find("\"coldRead\":" + std::to_string(data.size() - sliceBytes) + ",") !=
               string::npos);
        data[99] = 'Z';
        for (auto path : {"sample", "partial"})
            for (int64_t off = 0; off < (int64_t)data.size(); off += MiB)
                assert(asText(lib.read(path, off, MiB).second) == data.substr(off, MiB));
    }
    std::cout
        << "PASS  adaptive seeks and streams, no-op attributes, fast truncate, partial and full HOT reuse\n";
}
static void offline() {
    Fixture f;
    auto source = f.cfg.cold, parked = f.base + "/saved", root = f.cfg.hot + "/.vsfs-mac";
    auto unavailable = f.cfg;
    unavailable.cold += "-missing";
    rejects([&] { resolveRoots(unavailable, true); });
    assert(!fs::exists(unavailable.cold));
    put(source + "/partial", string(2 * MiB, 'c'));
    put(source + "/bad", "valid");
    put(source + "/attribute", "delayed");
    put(source + "/listed", "seen in listing");
    put(source + "/removed", "old");
    fs::create_directory(source + "/Listed Dir");
    put(source + "/deleted", "old");
    fs::create_directories(source + "/a/b");
    put(source + "/a/b/warm", "safe");
    put(source + "/changed", "older");
    {
        Library v(f.cfg, f.id);
        v.list("");
        fs::remove(source + "/removed");
        v.list("");
        assert(v.info("attribute").size == 7);
        assert(asText(v.read("partial", 0, 1).second) == "c");
        assert(asText(v.read("bad", 0, 6).second) == "valid");
        assert(asText(v.read("a/b/warm", 0, 8).second) == "safe");
        assert(asText(v.read("deleted", 0, 3).second) == "old");
        fs::remove(source + "/deleted");
        rejects([&] { v.info("deleted"); });
        assert(asText(v.read("changed", 0, 5).second) == "older");
        put(source + "/changed", "new generation");
        assert(v.info("changed").size == 14);
    }
    for (auto &o : fs::directory_iterator(root + "/objects"))
        if (get(o.path()) == "valid")
            put(o.path(), "fault");
    fs::rename(source, parked);
    rejects([&] { resolveRoots(unavailable, true); });
    auto missing = f.cfg;
    auto identity = resolveRoots(missing, true).first;
    assert(missing.offlineStart && identity == f.id && !fs::exists(source));
    missing.expirationSeconds = -1;
    {
        Library v(missing, identity);
        assert(!v.online() && !v.due() && v.capacity().f_blocks > 0);
        v.watch();
        v.clean(false);
        rejects([&] { v.clean(true); });
        assert(v.info("a").directory && v.info("a/b").directory);
        assert(v.info("Listed Dir").directory && v.info("listed").size == 15);
        rejects([&] { v.info("removed"); });
        rejects([&] { v.read("listed", 0, 3); });
        assert(asText(v.read("a/b/warm", 0, 100).second) == "safe");
        assert(asText(v.read("partial", 0, 16).second) == string(16,'c'));
        rejects([&] { v.read("partial", sliceBytes - 1, 2); });
        rejects([&] { v.read("attribute", 0, 1); });
        rejects([&] { v.read("changed", 0, 4); });
        rejects([&] { v.read("bad", 0, 5); });
        rejects([&] { v.info("deleted"); });
        rejects([&] { v.write("partial", 0, {'?'}, true); });
        rejects([&] { v.write("attribute", 1, {'?'}, true); });
        assert(fs::is_empty(root + "/pending"));
        assert(v.status(true, "").find("\"pending\":[]") != string::npos);
        v.policy(4 * MiB, 1LL << 50, 0, 1);
        rejects([&] { v.create("lowspace", false, true, {}); });
        assert(asText(v.read("a/b/warm", 0, 100).second) == "safe");
        v.policy(4 * MiB, 16 * MiB, 0, 1);
        Changes truncate;
        truncate.size = 0;
        v.change("attribute", truncate);
        v.write("attribute", 0, {'n','e','w'}, true);
        v.write("a/b/warm", 1, {'X'}, true);
        rejects([&] { v.sync(false); });
        assert(get(parked + "/attribute") == "delayed");
        assert(!fs::exists(source));
    }
    fs::create_directory(source);
    auto wrong = f.cfg;
    auto old = resolveRoots(wrong, true).first;
    assert(wrong.offlineStart && old == f.id);
    {
        Library v(wrong, old);
        assert(!v.online() && v.status(true, "").find("differentLibrary") != string::npos);
        rejects([&] { v.sync(false); });
        assert(fs::is_empty(source) && asText(v.read("a/b/warm", 0, 16).second) == "sXfe");
    }
    fs::remove(source);
    fs::rename(parked, source);
    auto restored = f.cfg;
    auto id = resolveRoots(restored, true).first;
    Library v(restored, id);
    assert(v.online() && v.sync(false).sent == 2);
    assert(get(source + "/attribute") == "new" && get(source + "/a/b/warm") == "sXfe");
    assert(get(source + "/partial") == string(2 * MiB, 'c') && get(source + "/bad") == "valid");
    std::cout << "PASS  offline integrity, partial edits, HOT reserve, replacement folder refusal and recovery\n";
}

static void remotePaths() {
    auto path = Export::parse("nfs://192.168.0.3/Library/Model Files");
    assert(path.endpoint() == "192.168.0.3:/Library/Model Files" && path.port == 2049);
    assert(Export::parse("nfs://[2001:db8::2]/Media").endpoint() == "[2001:db8::2]:/Media");
    for (auto source :
         {"nfs://nas/Folder", "nfs://0.0.0.0/X", "nfs://192.168.1.10/X/../Y",
          "nfs://192.168.1.10:8833/Library", "nfs://192.168.1.10/X//Y", "nfs://user@10.0.0.1/model"})
        rejects([&] { Export::parse(source); });
    auto paths = exportedPaths("Exports on a server\n/var/nfs/shared/Media Team      client\n"
                               "/Users/Public     (everyone)\n/var/nfs/shared/bad/../x    *\n"
                               "/var/nfs/shared/Very Long Share Name Here 192.168.1.8\n");
    assert(paths.size() == 3 && paths[0].path == "/Media Team" && !paths[0].visible &&
           paths[1].path == "/Users/Public" && paths[2].path == "/Very Long Share Name Here");
    auto clients = exportedPaths("/one           192.168.1.2 192.168.1.3\n/two        192.168.1.4\n"
                                 "/all            (everyone)\n",
                                 "192.168.1.3");
    assert(clients[0].clientListed == true && clients[1].clientListed == false && !clients[2].clientListed);
    string report;
    for (int i = 0; i < 4096; ++i)
        report += "/a\n";
    assert(exportedPaths(report).size() == 4096);
    rejectsOversize([&] { exportedPaths(report + "/b\n"); });
    std::cout << "PASS  IP parsing, UniFi discovery hints, IPv6 and unsafe export rejection\n";
}
int main() {
    try {
        listingLimits();
        reads();
        writes();
        tiesAndFailure();
        cachePolicy();
        wifi();
        offline();
        remotePaths();
        return 0;
    } catch (const std::exception &e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
