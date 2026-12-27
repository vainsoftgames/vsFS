#pragma once
#include "Storage.hpp"

namespace vsfs {
struct Export {
    string host, path;
    uint16_t port = 2049;
    string endpoint() const;
    static Export parse(const string &url, bool fixture = false);
};
struct Share {
    string path;
    bool visible;
    // Only inferred when the list contains literal addresses. A hint, not a grant.
    std::optional<bool> clientListed = std::nullopt;
};
vector<Share> exportedPaths(const string &report, const string &client = "");
class NFSMount {
    string parent;
    string point;
    string source;
    bool reserved;
    void release() noexcept;

  public:
    NFSMount(const Export &remote, bool readOnly, bool reservedPort = false);
    NFSMount(const NFSMount &) = delete;
    ~NFSMount();
    static void recover(const string &point, const string &source);
    const string &path() const { return point; }
};
string discoverShares(const string &address, bool reservedPort);
} // namespace vsfs
