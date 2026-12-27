package main

import (
	"golang.org/x/text/unicode/norm"
	"os"
	"syscall"
	"time"
)

// Match the spelling passed to openat by the Mac SMB adapter.
func nativeRelative(s string) string { return norm.NFD.String(s) }
func birthTime(s os.FileInfo) uint64 {
	b := s.Sys().(*syscall.Stat_t).Birthtimespec
	return ticks(time.Unix(b.Sec, b.Nsec))
}
