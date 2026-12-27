package main

/*
#include <stdint.h>
*/
import "C"
import (
	"encoding/hex"
	"strconv"
	"strings"
	"time"
)

// Restore metadata, without rereading the entire HOT tier at launch. For
// a multi-piece object, verify the stored whole-block hash on first use.
func (c *catalog) restore(rel, stamp, object, digest string, offset uint64, n int) bool {
	fields := strings.Split(stamp, ":")
	if len(fields) != 6 || len(object) != 64 || !objectName(object) {
		return false
	}
	var values [6]uint64
	for i, s := range fields {
		v, err := strconv.ParseUint(s, 10, 64)
		if err != nil {
			return false
		}
		values[i] = v
	}
	if values[2] > 253402300799 || values[4] > 253402300799 || values[3] >= 1e9 || values[5] >= 1e9 {
		return false
	}
	v := version{rel, values[1], ticks(time.Unix(int64(values[2]), int64(values[3]))),
		ticks(time.Unix(int64(values[4]), int64(values[5])))}
	raw, err := hex.DecodeString(digest)
	if err != nil || len(raw) != 32 || !v.valid(offset, n) {
		return false
	}
	whole := 0
	if n > piece {
		whole = n
	}
	c.remember(v, offset, object, n, whole, func(int, int) [32]byte { return [32]byte(raw) })
	return true
}

//export VsPeerRestore
func VsPeerRestore(id C.uint64_t, rel, stamp, object, digest *C.char, offset C.uint64_t, n C.uint32_t) {
	if p := lookup(id); p != nil && rel != nil && stamp != nil && object != nil && digest != nil {
		p.cat.restore(C.GoString(rel), C.GoString(stamp), C.GoString(object), C.GoString(digest), uint64(offset), int(n))
	}
}
