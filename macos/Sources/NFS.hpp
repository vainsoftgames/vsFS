#pragma once
#include "Storage.hpp"
#include <deque>

namespace vsfs {
// Only successful multi-page READDIRs need a snapshot. Evict complete
// snapshots so a stale cookie expires instead of seeing a truncated list.
class DirectorySnapshots {
  public:
    struct Listing {
        uint64_t directory;
        vector<string> names;
    };
    using Page = std::shared_ptr<const Listing>;

  private:
    struct Saved {
        Page page;
        size_t bytes;
    };
    std::mutex lock;
    std::map<uint64_t, Saved> pages;
    const size_t limit;
    size_t retained = 0;

  public:
    explicit DirectorySnapshots(size_t bytes = maxDirectoryBytes) : limit(std::min(bytes, maxDirectoryBytes)) {}

    void retain(uint64_t verifier, Page page) {
        size_t cost = sizeof(Listing) + sizeof(Saved) + 128; // map node and shared ownership
        if (cost > limit || page->names.capacity() > (limit - cost) / sizeof(string))
            fail(EFBIG, "Directory snapshot exceeds the vsFS memory limit");
        cost += page->names.capacity() * sizeof(string);
        for (const auto &name : page->names) {
            if (name.capacity() >= limit - cost)
                fail(EFBIG, "Directory snapshot exceeds the vsFS memory limit");
            cost += name.capacity() + 1;
        }
        std::lock_guard guard(lock);
        while (pages.size() >= 64 || retained > limit - cost) {
            retained -= pages.begin()->second.bytes;
            pages.erase(pages.begin());
        }
        pages.emplace(verifier, Saved{std::move(page), cost});
        retained += cost;
    }

    Page find(uint64_t verifier, uint64_t directory) {
        std::lock_guard guard(lock);
        auto it = pages.find(verifier);
        if (it == pages.end() || it->second.page->directory != directory)
            return {};
        return it->second.page;
    }
};

// RFC 1813 over the Mac kernel's private AF_UNIX stream transport. No
// Internet listener, portmapper, privileged daemon or network export.
class Protocol {
    Library &library;
    const uint64_t session;
    // Handle 1 belongs to the read-only bundle resource. The root is 2.
    FD icon;
    std::optional<Attr> iconInfo;
    std::shared_mutex namespaceLock;
    std::mutex nodes;
    uint64_t nextId = 2;
    std::unordered_map<string, uint64_t> ids{{"", 2}};
    std::unordered_map<uint64_t, string> paths{{2, ""}};
    std::unordered_map<uint64_t, uint64_t> creates;
    std::atomic<uint64_t> viewId{0};
    DirectorySnapshots listings;
    std::mutex recentLock;
    struct Saved {
        string request;
        Bytes reply;
    };
    std::unordered_map<uint32_t, Saved> mutations;
    std::deque<uint32_t> order;
    uint64_t idFor(const string &path);
    string pathFor(uint64_t id);
    void forget(const string &path);
    void moved(const string &oldName, const string &newName);
    void operation(uint32_t proc, class Input &in, class Output &out);
    void directory(class Input &in, class Output &out, uint64_t id, const string &path, bool plus);

  public:
    explicit Protocol(Library &v);
    bool hasIcon() const { return iconInfo.has_value(); }
    Bytes reply(const Bytes &packet);
};
} // namespace vsfs
