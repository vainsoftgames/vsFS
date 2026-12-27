#pragma once
#include "Storage.hpp"
#include <deque>

namespace vsfs {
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
    struct Listing {
        uint64_t directory;
        vector<string> names;
    };
    std::mutex listingsLock;
    uint64_t viewId = 0;
    std::map<uint64_t, std::shared_ptr<Listing>> listings;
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
