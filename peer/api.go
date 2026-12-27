package main

/*
#include <stdint.h>
*/
import "C"
import (
	"encoding/hex"
	"strings"
	"sync"
	"sync/atomic"
	"time"
	"unsafe"
)

// v1 ABI. The host owns all input and output memory. Slice views of a caller
// buffer are used only during the call and never passed to a background job.
// Strings are NUL-terminated UTF-8. Times are native SMB 100-ns FILETIMEs.
// A missing library, 0 handle, bad version or failed request means use SMB.
var sessions sync.Map
var sequence atomic.Uint64

func lookup(id C.uint64_t) *node {
	p, ok := sessions.Load(uint64(id))
	if !ok {
		return nil
	}
	return p.(*node)
}

//export VsPeerID
func VsPeerID(hot, cold, output *C.char) C.int {
	if hot == nil || cold == nil || output == nil {
		return 0
	}
	self, err := makeIdentity(C.GoString(hot), C.GoString(cold))
	if err != nil {
		return 0
	}
	copy(unsafe.Slice((*byte)(unsafe.Pointer(output)), 65), self.id+"\x00")
	return 1
}

//export VsPeerStart
func VsPeerStart(hot, cold, objects, peer *C.char, fixture C.int) C.uint64_t {
	if hot == nil || cold == nil || objects == nil || peer == nil {
		return 0
	}
	other := strings.ToLower(C.GoString(peer))
	if b, err := hex.DecodeString(other); err != nil || len(b) != 32 {
		return 0
	}
	self, err := makeIdentity(C.GoString(hot), C.GoString(cold))
	if err != nil {
		return 0
	}
	p, err := newNode(self, other, C.GoString(objects), C.GoString(cold))
	if err != nil {
		return 0
	}
	if err = startSession(p, fixture != 0); err != nil {
		p.stop()
		return 0
	}
	id := sequence.Add(1)
	sessions.Store(id, p)
	return C.uint64_t(id)
}

//export VsPeerStop
func VsPeerStop(id C.uint64_t) {
	if p, ok := sessions.LoadAndDelete(uint64(id)); ok {
		p.(*node).stop()
	}
}

func generation(rel *C.char, size, modified, birth C.uint64_t) version {
	return version{C.GoString(rel), uint64(size), uint64(modified), uint64(birth)}
}

//export VsPeerFetch
func VsPeerFetch(id C.uint64_t, rel *C.char, size, modified, birth, offset C.uint64_t, buf unsafe.Pointer, length C.uint32_t) C.int {
	p := lookup(id)
	if p == nil || buf == nil || rel == nil || length > maxRead || length == 0 {
		return 0
	}
	if p.fetch(generation(rel, size, modified, birth), uint64(offset), unsafe.Slice((*byte)(buf), int(length))) {
		return 1
	}
	return 0
}

//export VsPeerLearn
func VsPeerLearn(id C.uint64_t, rel *C.char, size, modified, birth, offset C.uint64_t, object *C.char, buf unsafe.Pointer, length C.uint32_t, ns C.uint64_t) {
	p := lookup(id)
	if p == nil || buf == nil || rel == nil || object == nil || length > maxRead || length == 0 {
		return
	}
	v := generation(rel, size, modified, birth)
	if p.cat.learn(v, uint64(offset), C.GoString(object), unsafe.Slice((*byte)(buf), int(length))) {
		p.policy.observe(int(length), time.Duration(ns), false, time.Now())
	}
}

//export VsPeerStats
func VsPeerStats(id C.uint64_t, counters *C.uint64_t) C.int {
	p := lookup(id)
	if p == nil || counters == nil {
		return 0
	}
	copy(unsafe.Slice((*uint64)(unsafe.Pointer(counters)), 6), []uint64{
		uint64(p.liveSockets()), p.received.Load(), p.served.Load(), p.misses.Load(),
		p.skipped.Load(), p.failures.Load()})
	return 1
}

func main() {}
