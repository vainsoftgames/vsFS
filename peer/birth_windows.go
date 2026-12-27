package main

import (
	"os"
	"syscall"
)

func nativeRelative(s string) string { return s }
func birthTime(s os.FileInfo) uint64 {
	b := s.Sys().(*syscall.Win32FileAttributeData).CreationTime
	return uint64(b.HighDateTime)<<32 | uint64(b.LowDateTime)
}
