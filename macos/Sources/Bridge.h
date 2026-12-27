#pragma once
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#endif

// All inputs are borrowed for the duration of the call. The caller owns the
// returned JSON. "serve" blocks until a clean unmount or a startup error.
char *vsfs_run(const char *action, const char *hot, const char *cold, const char *mountPoint,
               int64_t cacheBytes, int64_t reserveBytes, int64_t expirationSeconds, int32_t localFixture,
               int32_t hidden, int32_t reservedPort, int64_t syncDelay, const char *peerID, const char *replicas);
// Return 1 for a directory, 0 for a regular file or -1 for an invalid target.
int32_t vsfs_link_item(const char *mountPoint, const char *relative);
char *vsfs_peer_id(const char *hot, const char *cold);
char *vsfs_discover(const char *address, int32_t reservedPort);
char *vsfs_check_export(const char *url, int32_t fixture);
void vsfs_free(char *response);

#ifdef __cplusplus
}
#endif
