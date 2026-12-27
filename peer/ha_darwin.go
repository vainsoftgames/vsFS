//go:build darwin && cgo && !vsfs_fixture

package main

/*
#include <stdint.h>
*/
import "C"
import (
	"crypto/ed25519"
	"strings"
	"sync"
	"unsafe"

	"vsfs.local/peer/replica"
)

// HA is a separate, opt-in client, with no inbound listener on the Mac.
// Reuse the per-library public key, with a certificate scoped to HA.
var replicas sync.Map

//export VsHAStart
func VsHAStart(hot, cold, servers *C.char, fixture C.int) C.uint64_t {
	if hot == nil || cold == nil || servers == nil {
		return 0
	}
	local, err := makeIdentity(C.GoString(hot), C.GoString(cold))
	if err != nil {
		return 0
	}
	cert, err := replica.Certificate(local.cert.PrivateKey.(ed25519.PrivateKey))
	if err != nil {
		return 0
	}
	c, err := replica.NewClient(cert, strings.Split(C.GoString(servers), "\n"), fixture != 0)
	if err != nil {
		return 0
	}
	id := sequence.Add(1)
	replicas.Store(id, c)
	c.Watch()
	return C.uint64_t(id)
}

//export VsHAStop
func VsHAStop(id C.uint64_t) {
	if v, ok := replicas.LoadAndDelete(uint64(id)); ok {
		v.(*replica.Client).Close()
	}
}

//export VsHAEntry
func VsHAEntry(id C.uint64_t, index C.uint64_t, path, token *C.char, length, modified *C.int64_t) C.int {
	raw, ok := replicas.Load(uint64(id))
	if !ok || path == nil || token == nil || length == nil || modified == nil {
		return 0
	}
	items := raw.(*replica.Client).Entries()
	if uint64(index) >= uint64(len(items)) {
		return 0
	}
	g := items[index]
	if len(g.File.Path) > 4095 || len(g.Token) != 64 {
		return 0
	}
	copy(unsafe.Slice((*byte)(unsafe.Pointer(path)), 4096), g.File.Path+"\x00")
	copy(unsafe.Slice((*byte)(unsafe.Pointer(token)), 65), g.Token+"\x00")
	*length = C.int64_t(g.File.Size)
	*modified = C.int64_t(g.File.Modified)
	return 1
}

//export VsHARead
func VsHARead(id C.uint64_t, token *C.char, at C.int64_t, buffer unsafe.Pointer, n C.uint32_t) C.int {
	raw, ok := replicas.Load(uint64(id))
	if !ok || token == nil || at < 0 || buffer == nil || n == 0 || n > replica.Chunk {
		return 0
	}
	c := raw.(*replica.Client)
	if c.Read(C.GoString(token), int64(at), unsafe.Slice((*byte)(buffer), int(n))) != nil {
		return 0
	}
	return 1
}

//export VsHAStatus
func VsHAStatus(id C.uint64_t, counters *C.int64_t, capacity C.uint32_t) C.int {
	// Six counters plus four rows of state, last contact age, next check and failures.
	const slots = 6 + 4*4
	raw, ok := replicas.Load(uint64(id))
	if !ok || counters == nil || capacity < slots {
		return 0
	}
	s := raw.(*replica.Client).Stats()
	if len(s.Nodes) > 4 {
		return 0
	}
	out := unsafe.Slice((*int64)(unsafe.Pointer(counters)), slots)
	clear(out)
	copy(out, []int64{int64(s.Configured), int64(s.Online), int64(s.Agreed), int64(s.Received), int64(s.Failovers), int64(s.Errors)})
	for i, row := range s.Nodes {
		state := map[string]int64{"checking": 0, "online": 1, "offline": 2, "stale": 3}[row.State]
		copy(out[6+4*i:], []int64{state, row.LastSeenSeconds, row.RetrySeconds, int64(row.Failures)})
	}
	return 1
}
