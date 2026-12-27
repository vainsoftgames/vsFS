#include "NFS41.hpp"
#include "Bridge.h"
#include <arpa/inet.h>
#include <charconv>
#include <csignal>
#include <crt_externs.h>
#include <cstring>
#include <future>
#include <iostream>
#include <poll.h>
#include <spawn.h>
#include <sstream>
#include <sys/socket.h>
#include <sys/wait.h>

namespace vsfs {
namespace {
// Export paths are already limited to 1 KiB each. Limit the number of
// parsed hints and the combined picker, including names from the v4 root.
constexpr size_t maxShares = 4096;
constexpr size_t maxReportBytes = 4 * MiB;
constexpr auto exportLimit = "The server's export list is too large. Enter an export path manually";

string addressText(const string &input) {
    string ip = input;
    if (ip.starts_with('[') && ip.ends_with(']'))
        ip = ip.substr(1, ip.size() - 2);
    in_addr v4{};
    in6_addr v6{};
    char canonical[INET6_ADDRSTRLEN]{};
    if (inet_pton(AF_INET, ip.c_str(), &v4) == 1) {
        require(v4.s_addr != INADDR_ANY && v4.s_addr != INADDR_BROADCAST && !IN_MULTICAST(ntohl(v4.s_addr)),
                EINVAL, "Use the unicast IP address of the NFS server");
        inet_ntop(AF_INET, &v4, canonical, sizeof(canonical));
    } else if (inet_pton(AF_INET6, ip.c_str(), &v6) == 1) {
        require(!IN6_IS_ADDR_UNSPECIFIED(&v6) && !IN6_IS_ADDR_MULTICAST(&v6), EINVAL,
                "Use a unicast IP address");
        inet_ntop(AF_INET6, &v6, canonical, sizeof(canonical));
    } else
        fail(EINVAL, "Enter the NFS server's numeric IPv4 or IPv6 address");
    return canonical;
}
// Ask the routing table for the address the NAS sees. No packets are sent.
string clientAddress(const string &host) {
    sockaddr_storage peer{};
    socklen_t len = 0;
    auto *a4 = reinterpret_cast<sockaddr_in *>(&peer);
    auto *a6 = reinterpret_cast<sockaddr_in6 *>(&peer);
    if (inet_pton(AF_INET, host.c_str(), &a4->sin_addr) == 1) {
        a4->sin_family = AF_INET;
        a4->sin_port = htons(2049);
        len = a4->sin_len = sizeof(*a4);
    } else if (inet_pton(AF_INET6, host.c_str(), &a6->sin6_addr) == 1) {
        a6->sin6_family = AF_INET6;
        a6->sin6_port = htons(2049);
        len = a6->sin6_len = sizeof(*a6);
    } else
        return "";
    int raw = socket(peer.ss_family, SOCK_DGRAM, 0);
    if (raw < 0)
        return "";
    FD socketFD(raw);
    auto *addr = reinterpret_cast<sockaddr *>(&peer);
    if (connect(raw, addr, len) || getsockname(raw, addr, &len))
        return "";
    char buffer[INET6_ADDRSTRLEN];
    const void *ip =
        peer.ss_family == AF_INET ? static_cast<void *>(&a4->sin_addr) : static_cast<void *>(&a6->sin6_addr);
    return inet_ntop(peer.ss_family, ip, buffer, sizeof(buffer)) ? string(buffer) : "";
}
void checkExportPath(const string &path) {
    require(path.starts_with('/') && path.size() < 1024 && path.find_first_of("\r\n\t\\?#") == string::npos &&
                path.find('\0') == string::npos && path.find("//") == string::npos &&
                (path == "/" || !path.ends_with('/')),
            EINVAL, "Enter a valid NFS export path, such as /vsEarth");
    for (size_t i = 1; i < path.size();) {
        auto next = path.find('/', i);
        nameOf(path.substr(i, next - i));
        if (next == string::npos)
            break;
        i = next + 1;
    }
}
struct Result {
    int code;
    string log;
};
Result run(vector<string> args, int seconds) {
    // No shell expansion of server-supplied share names. The child has a
    // bounded lifetime and both output streams are drained together.
    vector<char *> argv;
    for (auto &arg : args)
        argv.push_back(arg.data());
    argv.push_back(nullptr);
    int pipeFD[2];
    if (pipe(pipeFD))
        systemError("Create NFS helper pipe");
    FD reader(pipeFD[0]), writer(pipeFD[1]);
    posix_spawn_file_actions_t actions;
    int e = posix_spawn_file_actions_init(&actions);
    if (e)
        systemError("Initialize mount helper", e);
    Finally clean([&] { posix_spawn_file_actions_destroy(&actions); });
    posix_spawn_file_actions_adddup2(&actions, writer.get(), STDOUT_FILENO);
    posix_spawn_file_actions_adddup2(&actions, writer.get(), STDERR_FILENO);
    posix_spawn_file_actions_addclose(&actions, reader.get());
    posix_spawn_file_actions_addclose(&actions, writer.get());
    pid_t pid;
    e = posix_spawn(&pid, argv[0], &actions, nullptr, argv.data(), *_NSGetEnviron());
    if (e)
        systemError("Launch " + args[0], e);
    Finally terminate([&] {
        kill(pid, SIGKILL);
        while (waitpid(pid, nullptr, 0) < 0 && errno == EINTR) {
        }
    });
    writer.finish();
    string log;
    auto deadline = Clock::now() + std::chrono::seconds(seconds);
    fcntl(reader.get(), F_SETFL, O_NONBLOCK);
    for (;;) {
        if (Clock::now() > deadline)
            fail(ETIMEDOUT, "The NFS server did not respond in time");
        pollfd p{reader.get(), POLLIN, 0};
        if (poll(&p, 1, 80) < 0 && errno != EINTR)
            systemError("Read mount helper");
        for (;;) {
            char chunk[8192];
            auto n = read(reader.get(), chunk, sizeof(chunk));
            if (n < 0 && errno == EINTR)
                continue;
            if (n <= 0)
                break;
            if (size_t(n) > maxReportBytes - log.size())
                fail(EFBIG, exportLimit);
            log.append(chunk, n);
        }
        int status = 0;
        auto done = waitpid(pid, &status, WNOHANG);
        if (done < 0 && errno != EINTR)
            systemError("Wait for mount helper");
        if (done == pid) {
            terminate.cancel();
            for (;;) {
                char tail[8192];
                auto n = read(reader.get(), tail, sizeof(tail));
                if (n <= 0)
                    break;
                if (size_t(n) > maxReportBytes - log.size())
                    fail(EFBIG, exportLimit);
                log.append(tail, n);
            }
            return {WIFEXITED(status) ? WEXITSTATUS(status) : -1, log};
        }
    }
}
} // namespace
Export Export::parse(const string &url, bool fixture) {
    require(url.starts_with("nfs://"), EINVAL, "Use nfs://IP/share");
    auto start = url.find('/', 6);
    require(start != string::npos, EINVAL, "Choose an NFS share or enter its path");
    auto authority = url.substr(6, start - 6);
    auto path = url.substr(start);
    checkExportPath(path);
    uint16_t port = 2049;
    auto colon = authority.rfind(':');
    if (colon != string::npos && !authority.ends_with(']')) {
        auto text = authority.substr(colon + 1);
        auto result = std::from_chars(text.data(), text.data() + text.size(), port);
        require(result.ec == std::errc{} && result.ptr == text.data() + text.size() && port > 0, EINVAL,
                "Invalid NFS port");
        authority.resize(colon);
    }
    require(authority.find(':') == string::npos || (authority.starts_with('[') && authority.ends_with(']')),
            EINVAL, "Put an IPv6 address in brackets");
    auto host = addressText(authority);
    require(port == 2049 || (fixture && (host == "127.0.0.1" || host == "::1")), EINVAL,
            "Use TCP port 2049 for NFS 4.1");
    return {host, path, port};
}
string Export::endpoint() const {
    return (host.find(':') == string::npos ? host : "[" + host + "]") + ":" + path;
}
vector<Share> exportedPaths(const string &report, const string &client) {
    require(report.size() <= maxReportBytes, EFBIG, exportLimit);
    vector<Share> list;
    std::istringstream lines(report);
    string line;
    while (std::getline(lines, line)) {
        if (!line.starts_with('/'))
            continue;
        auto end = line.find_first_of("\t\r");
        auto pad = line.find("  ");
        if (pad != string::npos)
            end = std::min(end, pad);
        if (end == string::npos) {
            // Long names can run past showmount's padded name column.
            auto pos = line.find(' ');
            while (pos != string::npos) {
                auto next = line.find(' ', pos + 1);
                auto token = line.substr(pos + 1, next - pos - 1);
                if (token == "(everyone)" || token == "*" || token.starts_with('@') ||
                    token.find_first_of(".:/") != string::npos || (pos >= 35 && next == string::npos)) {
                    end = pos;
                    break;
                }
                pos = next;
            }
        }
        auto path = line.substr(0, end);
        if (path == "/" || path == "/var/nfs/shared")
            continue;
        // UniFi reports v3 export names under /var/nfs/shared. Its 4.1
        // namespace is rooted at that directory. Keep the field editable.
        if (path.starts_with("/var/nfs/shared/"))
            path.erase(0, strlen("/var/nfs/shared"));
        try {
            checkExportPath(path);
        } catch (const Error &) {
            continue;
        }
        Share share{path, false};
        if (end != string::npos && !client.empty()) {
            std::istringstream columns(line.substr(end));
            bool any = false, exact = true;
            string item;
            while (columns >> item) {
                any = true;
                try {
                    if (addressText(item) == client) {
                        share.clientListed = true;
                        break;
                    }
                } catch (const Error &) {
                    exact = false;
                }
            }
            if (!share.clientListed && any && exact)
                share.clientListed = false;
        }
        if (list.size() >= maxShares)
            fail(EFBIG, exportLimit);
        list.push_back(std::move(share));
    }
    return list;
}
namespace {
// Only mount_nfs needs privilege for the reserved source port. The command
// is fixed. Pass options and endpoint as positional arguments, never as
// executable text. A new root-owned directory prevents redirecting the
// privileged mount through a user-supplied mount point. Ownership of the
// private parent changes only after the mount has completed.
const char *reservedScript = R"SH(set -eu
dir=$(/usr/bin/mktemp -d /private/tmp/vsfs-cold-XXXXXXXX)
m="$dir/source"
if ! /bin/mkdir -m 700 "$m"; then
    /bin/rmdir "$dir"
    exit 1
fi
if ! /sbin/mount_nfs -o "$1" "$2" "$m"; then
    /bin/rmdir "$m" "$dir"
    exit 1
fi
if ! /usr/sbin/chown -h "$3" "$dir"; then
    /usr/sbin/diskutil unmount "$m" >/dev/null
    /bin/rmdir "$m" "$dir"
    exit 1
fi
printf '%s\n' "$dir")SH";
const char *authorization = R"OSA(on run argv
    set commandLine to "/bin/sh -c " & quoted form of (item 1 of argv) & " vsfs"
    repeat with i from 2 to 4
        set commandLine to commandLine & " " & quoted form of (item i of argv)
    end repeat
    set msg to "vsFS needs permission to mount " & (item 3 of argv) & " over NFS 4.1 using a reserved port."
    return do shell script commandLine with administrator privileges with prompt msg
end run)OSA";
void checkConnection(const Export &remote, const Result &result, bool reserved) {
    if (result.code == 0)
        return;
    auto detail = result.log;
    if (detail.find("(-128)") != string::npos)
        fail(ECANCELED, "NFS authorization canceled. The volume was not mounted.");
    if (result.code == EACCES || detail.find("Permission denied") != string::npos ||
        detail.find("access denied") != string::npos ||
        detail.find("Operation not permitted") != string::npos) {
        auto mac = clientAddress(remote.host);
        string advice = "Check NAS access for " + (mac.empty() ? "this Mac" : mac) + " and the export path.";
        if (!reserved)
            advice += " Some servers require a reserved client port.";
        fail(EACCES, "NFS 4.1 access denied. " + advice);
    }
    if (detail.find("No such file") != string::npos)
        fail(ENOENT, "NFS 4.1 path not found. Verify the export name and subfolder");
    while (!detail.empty() && (detail.back() == '\n' || detail.back() == '\r'))
        detail.pop_back();
    fail(EIO,
         "NFS 4.1 connection failed. " + (detail.empty() ? "Check the NAS and its NFS settings" : detail));
}
} // namespace
NFSMount::NFSMount(const Export &remote, bool readOnly, bool reservedPort) : reserved(reservedPort) {
    string opts = "vers=4.1,tcp,port=" + std::to_string(remote.port) +
                  ",nobrowse,nodev,nosuid,noexec,soft,intr,locks,retrycnt=0,timeo=30,retrans=3,"
                  "deadtimeout=60,sec=sys,nonegnamecache,nonfc,actimeo=1,rwsize=262144";
    if (readOnly)
        opts += ",ro";
    Finally cleanup([&] { release(); });
    if (reserved) {
        require(remote.port == 2049, EINVAL, "Use the standard NFS server port for a reserved client port");
        auto result = run({"/usr/bin/osascript", "-e", authorization, reservedScript, opts + ",resvport",
                           remote.endpoint(), std::to_string(getuid())},
                          180);
        checkConnection(remote, result, true);
        auto &line = result.log;
        while (!line.empty() && (line.back() == '\n' || line.back() == '\r'))
            line.pop_back();
        auto path = line.substr(line.find_last_of("\r\n") + 1);
        string prefix = "/private/tmp/vsfs-cold-";
        require(path.starts_with(prefix) && path.size() == prefix.size() + 8 &&
                    path.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
                                           prefix.size()) == string::npos,
                EIO, "Could not verify the reserved NFS mount location");
        parent = path;
        point = parent + "/source";
        struct stat st{};
        require(!lstat(parent.c_str(), &st) && S_ISDIR(st.st_mode) && st.st_uid == getuid() &&
                    !(st.st_mode & 0077),
                EACCES, "The private mount folder is unavailable");
    } else {
        char folder[] = "/private/tmp/vsfs-cold-XXXXXX";
        if (!mkdtemp(folder))
            systemError("Create private NFS mount folder");
        parent = folder;
        point = parent + "/source";
        if (mkdir(point.c_str(), 0700))
            systemError("Prepare private NFS mount folder");
        auto result = run({"/sbin/mount_nfs", "-o", opts, remote.endpoint(), point}, 16);
        checkConnection(remote, result, false);
    }
    struct statfs info{};
    if (statfs(point.c_str(), &info))
        systemError("Read mounted NFS volume");
    require(point == info.f_mntonname && string(info.f_fstypename) == "nfs", ENODEV, "NFS mount not ready");
    source = info.f_mntfromname;
    cleanup.cancel();
}
void NFSMount::recover(const string &point, const string &source) {
    string parent = parentOf(point);
    string prefix = "/private/tmp/vsfs-cold-";
    require(parent.starts_with(prefix) && point == parent + "/source" &&
                (parent.size() == prefix.size() + 6 || parent.size() == prefix.size() + 8) &&
                parent.find_first_not_of("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789",
                                         prefix.size()) == string::npos,
            EINVAL, "Unexpected private mount record");
    struct stat st{};
    if (lstat(parent.c_str(), &st)) {
        if (errno == ENOENT)
            return;
        systemError("Check interrupted NFS mount");
    }
    require(st.st_uid == getuid() && S_ISDIR(st.st_mode) && !(st.st_mode & 0077), EACCES,
            "Unexpected NFS folder");
    if (isMounted(point)) {
        require(isMounted(point, source), EXDEV, "Private NFS mount has changed. Inspect it in Finder");
        auto result = run({"/usr/sbin/diskutil", "unmount", point}, 25);
        require(!isMounted(point), EBUSY, "Close the old NFS mount first. " + result.log);
    }
    rmdir(point.c_str());
    rmdir(parent.c_str());
}
void NFSMount::release() noexcept {
    if (parent.empty() || point.empty())
        return;
    try {
        if (isMounted(point, source)) {
            // Disk Arbitration can release a reserved-port mount on behalf
            // of the console user without a second password prompt.
            if (reserved) {
                auto result = run({"/usr/sbin/diskutil", "unmount", point}, 25);
                require(!isMounted(point, source), EBUSY, result.log);
            } else if (unmount(point.c_str(), 0))
                systemError("Eject private NFS mount");
        }
        rmdir(point.c_str());
        rmdir(parent.c_str());
    } catch (const std::exception &e) {
        std::cerr << "vsFS: close the private NFS mount at " << point << ": " << e.what() << '\n';
    }
}
NFSMount::~NFSMount() {
    release();
}
string discoverShares(const string &address, bool reservedPort) {
    auto host = addressText(address);
    auto client = clientAddress(host);
    auto hints = std::async(std::launch::async, [host, client] {
        try {
            auto result = run({"/usr/bin/showmount", "-e", host}, 8);
            if (result.code == 0)
                return exportedPaths(result.log, client);
        } catch (const Error &e) {
            if (e.code == EFBIG)
                throw;
        }
        return vector<Share>{};
    });
    std::map<string, Share> entries;
    string issue;
    bool denied = false;
    try {
        NFSMount root({host, "/"}, true, reservedPort);
        FD view(open(root.path().c_str(), dirFlags), "Browse NFS root");
        enumerate(view.get(), [&](const dirent &ent) {
            string name;
            try {
                name = nameOf(ent.d_name);
            } catch (const Error &) {
                return;
            }
            if (ent.d_type != DT_DIR) {
                if (ent.d_type != DT_UNKNOWN)
                    return;
                struct stat s{};
                if (fstatat(view.get(), ent.d_name, &s, AT_SYMLINK_NOFOLLOW) || !S_ISDIR(s.st_mode))
                    return;
            }
            auto path = "/" + name;
            auto key = folded(path);
            if (entries.size() >= maxShares && !entries.contains(key))
                fail(EFBIG, exportLimit);
            entries[key] = Share{path, true};
        });
    } catch (const Error &e) {
        if (e.code == EFBIG)
            throw;
        issue = e.what();
        denied = e.code == EACCES || e.code == EPERM;
    } catch (const std::exception &e) {
        issue = e.what();
    }
    for (auto &hint : hints.get()) {
        auto key = folded(hint.path);
        if (entries.size() >= maxShares && !entries.contains(key))
            fail(EFBIG, exportLimit);
        auto [at, created] = entries.try_emplace(key, hint);
        if (!created)
            at->second.clientListed = hint.clientListed;
    }
    auto eligible = std::count_if(entries.begin(), entries.end(),
                                  [](const auto &item) { return item.second.clientListed == true; });
    if (denied && !reservedPort && eligible > 0) {
        issue = std::to_string(eligible) + " advertised shares list this Mac. The NFS root denied a standard "
                                           "connection. Try a reserved client port.";
    }
    if (entries.empty() && issue.empty())
        issue = "No shares were listed. Enter an export path manually";
    std::ostringstream out;
    out << "{\"ok\":" << (entries.empty() ? "false" : "true") << ",\"message\":" << quote(issue)
        << ",\"host\":" << quote(host) << ",\"client\":" << quote(client) << ",\"shares\":[";
    bool comma = false;
    for (auto &[key, entry] : entries) {
        if (comma)
            out << ',';
        comma = true;
        out << "{\"path\":" << quote(entry.path) << ",\"visible\":" << (entry.visible ? "true" : "false");
        if (entry.clientListed)
            out << ",\"clientListed\":" << (*entry.clientListed ? "true" : "false");
        out << '}';
    }
    out << "]}";
    return out.str();
}
} // namespace vsfs
extern "C" char *vsfs_check_export(const char *url, int32_t fixture) {
    try {
        vsfs::Export::parse(url, fixture != 0);
        return nullptr;
    } catch (const std::exception &e) {
        return strdup(e.what());
    }
}
extern "C" char *vsfs_discover(const char *address, int32_t reservedPort) {
    try {
        return strdup(vsfs::discoverShares(address, reservedPort != 0).c_str());
    } catch (const std::exception &e) {
        return strdup(vsfs::response(false, e.what()).c_str());
    }
}
