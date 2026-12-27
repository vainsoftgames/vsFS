#pragma once

#include "Storage.hpp"
#include <dispatch/dispatch.h>
#include <future>

namespace vsfs {
// A hard-mounted SMB server may keep a syscall asleep long after its share
// disappears. Only submit self-contained, read-only work. A late result is
// discarded. It must own all its data, including a duplicate of the old
// root, and may never access the library, a caller's buffer or the index.
template <typename Job>
auto boundedRead(const std::shared_ptr<std::atomic<unsigned>> &active,
                 std::chrono::milliseconds limit, Job work, const Cold *monitor = nullptr) {
    using Result = std::invoke_result_t<Job>;
    using Task = std::packaged_task<Result()>;
    if (active->fetch_add(1) >= 12) {
        active->fetch_sub(1);
        fail(ETIMEDOUT, "NAS still has outstanding requests");
    }
    Finally undo([&] { --*active; });
    auto task = std::make_unique<Task>([active, work = std::move(work)]() mutable -> Result {
        Finally done([&] { --*active; });
        return work();
    });
    auto result = task->get_future();
    dispatch_async_f(dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), task.release(),
                     [](void *context) {
                         std::unique_ptr<Task> run(static_cast<Task *>(context));
                         (*run)();
                     });
    undo.cancel();
    auto until = Clock::now() + limit;
    for (;;) {
        if (result.wait_until(std::min(until, Clock::now() + std::chrono::milliseconds(150))) ==
            std::future_status::ready)
            return result.get();
        require(!monitor || monitor->online(), ENETDOWN, "NAS offline");
        require(Clock::now() < until, ETIMEDOUT, "NAS did not answer in time");
    }
}

template <typename Job>
auto Cold::reading(Job work, std::chrono::milliseconds limit) const {
    require(online(), ENETDOWN, "NAS offline");
    if (!reads)
        return work(*this);
    auto view = std::make_shared<Cold>("");
    view->root = FD(fcntl(fd(), F_DUPFD_CLOEXEC, 0), "Reference COLD");
    view->device = device;
    view->smb = smb;
    view->connected = true;
    return boundedRead(reads, limit, [view, work = std::move(work)]() mutable {
        return work(static_cast<const Cold &>(*view));
    }, this);
}
} // namespace vsfs
