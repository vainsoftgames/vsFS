#pragma once

#include "Storage.hpp"
#include <cstring>
#include <sys/attr.h>
#include <sys/vnode.h>

namespace vsfs {
// One allowance across every page, including names staged on HOT. Charge
// both tree nodes, the output vector and the strings' storage conservatively.
struct DirectoryBudget {
    size_t bytes = maxDirectoryBytes;
    size_t entries = 65536;

    void take(const string &key, const string &name, bool metadata) {
        constexpr size_t node = 64; // tree links, alignment and allocation overhead
        auto cost = node + 3 * sizeof(string) + key.capacity() + name.capacity() + 2;
        if (metadata)
            cost += node + sizeof(string) + sizeof(struct stat) + key.capacity() + 1;
        // Components have already passed the filename length checks.
        if (!entries || cost > bytes)
            fail(EFBIG, "Directory exceeds the vsFS listing limit. Split it into smaller folders");
        --entries;
        bytes -= cost;
    }
};

struct DirectoryView {
    DirectoryBudget budget;
    std::map<string, string> names;
    std::map<string, struct stat> details;

    explicit DirectoryView(DirectoryBudget allowance = {}) : budget(allowance) {}

    void put(string key, string name) {
        budget.take(key, name, false);
        names.insert_or_assign(std::move(key), std::move(name));
    }

    bool add(const string &raw, const struct stat *info) {
        string name;
        try {
            name = nameOf(raw);
        } catch (const Error &) {
            return false;
        }
        if (privateMetadata(name))
            return false;
        auto key = folded(name);
        budget.take(key, name, info != nullptr);
        auto [pos, inserted] = names.emplace(key, name);
        require(inserted, EEXIST, "Ambiguous COLD names " + pos->second + " and " + name);
        if (info)
            details.emplace(key, *info);
        return true;
    }
};

namespace directory {
// Darwin packs attribute fields on 4-byte boundaries, even on arm64. Use
// a copy to avoid unaligned loads. FSOPT_PACK_INVAL_ATTRS keeps offsets
// stable, but unsupported attributes still have to be checked per entry.
#pragma pack(push, 4)
struct Entry {
    uint32_t length;
    attribute_set_t returned;
    uint32_t error;
    attrreference_t name;
    dev_t device;
    fsobj_type_t type;
    timespec created, modified, changed;
    uint32_t mode;
    uint64_t fileID;
    // Files and directories carry mutually exclusive trailing attributes.
};
#pragma pack(pop)

inline bool collect(int folder, DirectoryView &view) {
    FD fd(openat(folder, ".", dirFlags), "Read directory attributes");
    auto device = fd.stat().st_dev;
    struct attrlist attrs {};
    attrs.bitmapcount = ATTR_BIT_MAP_COUNT;
    attrs.commonattr = ATTR_CMN_RETURNED_ATTRS | ATTR_CMN_ERROR | ATTR_CMN_NAME | ATTR_CMN_DEVID |
                       ATTR_CMN_OBJTYPE | ATTR_CMN_CRTIME | ATTR_CMN_MODTIME | ATTR_CMN_CHGTIME |
                       ATTR_CMN_ACCESSMASK | ATTR_CMN_FILEID;
    attrs.dirattr = ATTR_DIR_MOUNTSTATUS;
    attrs.fileattr = ATTR_FILE_DATALENGTH;
    Bytes records(128 * 1024);
    for (;;) {
        int count = getattrlistbulk(fd.get(), &attrs, records.data(), records.size(), FSOPT_PACK_INVAL_ATTRS);
        if (count < 0) {
            if (errno == EINTR)
                continue;
            if (errno == EINVAL || errno == ENOTSUP || errno == ERANGE)
                return false;
            systemError("Read folder");
        }
        if (!count)
            return true;
        size_t at = 0;
        for (int i = 0; i < count; ++i) {
            Entry e{};
            if (records.size() - at < sizeof(e))
                return false;
            auto row = records.data() + at;
            std::memcpy(&e, row, sizeof(e));
            if (e.length < sizeof(e) || e.length > records.size() - at)
                return false;
            at += e.length;
            if ((e.returned.commonattr & ATTR_CMN_ERROR) && e.error)
                return false;
            constexpr uint32_t basic = ATTR_CMN_NAME | ATTR_CMN_OBJTYPE;
            if ((e.returned.commonattr & basic) != basic)
                return false;
            if (e.type != VREG && e.type != VDIR)
                continue;
            if ((e.returned.commonattr & ATTR_CMN_DEVID) && e.device != device)
                continue;
            auto start = int64_t(offsetof(Entry, name)) + e.name.attr_dataoffset;
            auto n = e.name.attr_length;
            auto fixed = sizeof(e) + (e.type == VDIR ? sizeof(uint32_t) : sizeof(off_t));
            if (start < int64_t(fixed) || !n || start + n > e.length || row[start + n - 1] != 0)
                return false;
            off_t length = 0;
            if (e.type == VDIR) {
                uint32_t flags;
                std::memcpy(&flags, row + sizeof(e), sizeof(flags));
                if ((e.returned.dirattr & ATTR_DIR_MOUNTSTATUS) && (flags & DIR_MNTSTATUS_MNTPOINT))
                    continue;
            } else {
                std::memcpy(&length, row + sizeof(e), sizeof(length));
            }
            string name(reinterpret_cast<const char *>(row + start), n - 1);
            constexpr uint32_t required = ATTR_CMN_MODTIME | ATTR_CMN_FILEID | ATTR_CMN_CRTIME;
            if ((e.returned.commonattr & required) != required || !e.fileID ||
                (e.type == VREG && (!(e.returned.fileattr & ATTR_FILE_DATALENGTH) ||
                                    length < 0 || length > maxFile))) {
                view.add(name, nullptr);
                continue;
            }
            struct stat item {};
            item.st_dev = device;
            item.st_ino = e.fileID;
            item.st_birthtimespec = e.created;
            item.st_mtimespec = e.modified;
            item.st_ctimespec = (e.returned.commonattr & ATTR_CMN_CHGTIME) ? e.changed : e.modified;
            item.st_size = e.type == VDIR ? 4096 : length;
            auto mode = (e.returned.commonattr & ATTR_CMN_ACCESSMASK) ? (e.mode & 0777) : 0600;
            item.st_mode = (e.type == VDIR ? S_IFDIR : S_IFREG) | mode;
            view.add(name, &item);
        }
    }
}

inline DirectoryView read(const Cold &source, const string &path, bool bulk, DirectoryBudget budget = {}) {
    DirectoryView view(budget);
    auto folder = source.dir(path);
    if (bulk && collect(folder.get(), view))
        return view;
    // A layout fallback restarts from zero. A budget failure throws out of
    // collect and must never trigger a retry with cheaper metadata.
    view = DirectoryView(budget);
    // Other filesystems may support only readdir. Do not stat thousands of
    // files over the network just to populate the offline index.
    enumerate(folder.get(), [&](const dirent &e) {
        if (e.d_type != DT_DIR && e.d_type != DT_REG && e.d_type != DT_UNKNOWN)
            return;
        struct stat s {};
        if (e.d_type == DT_UNKNOWN &&
            (fstatat(folder.get(), e.d_name, &s, AT_SYMLINK_NOFOLLOW) ||
             !(S_ISDIR(s.st_mode) || S_ISREG(s.st_mode))))
            return;
        view.add(e.d_name, e.d_type == DT_UNKNOWN ? &s : nullptr);
    });
    return view;
}
} // namespace directory
} // namespace vsfs
