//go:build windows

package replica

import (
	"errors"
	"golang.org/x/sys/windows"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

func drive(dir string) uint32 {
	root, e := windows.UTF16PtrFromString(filepath.VolumeName(dir) + "\\")
	if e != nil {
		return 0
	}
	return windows.GetDriveType(root)
}
func localPrivate(dir string) error {
	s, e := os.Lstat(dir)
	real, err := filepath.EvalSymlinks(dir)
	home, userErr := os.UserHomeDir()
	if e != nil || err != nil || userErr != nil || !within(home, dir) || !samePath(real, dir) ||
		!s.IsDir() || !sameDevice(s, s) || drive(dir) != windows.DRIVE_FIXED {
		return errors.New("use a local fixed drive under your private user profile")
	}
	return nil
}
func space(dir string) (int64, error) {
	p, e := windows.UTF16PtrFromString(dir)
	if e != nil {
		return 0, e
	}
	var n uint64
	e = windows.GetDiskFreeSpaceEx(p, &n, nil, nil)
	return int64(n), e
}
func exclusive(dir string) (func(), error) {
	return nil, errors.New("use the Ubuntu binary for the replica service")
}
func fileID(s os.FileInfo) uint64 { return 0 }
func sourceID(dir string, s os.FileInfo, fixture bool) (string, error) {
	if fixture && drive(dir) != windows.DRIVE_FIXED {
		return "", errors.New("fixtures require local COLD")
	}
	if !fixture && drive(dir) != windows.DRIVE_REMOTE {
		return "", errors.New("use a Windows network share for COLD")
	}
	// A drive letter may be remapped to a different share while offline.
	// Bind enrollment to a UNC path and a verified handle to its directory.
	if !fixture && (!strings.HasPrefix(dir, "\\\\") || strings.HasPrefix(dir, "\\\\?\\") || strings.HasPrefix(dir, "\\\\.\\")) {
		return "", errors.New("use an absolute UNC path to the SMB folder")
	}
	f, err := os.Open(dir)
	if err != nil {
		return "", err
	}
	defer f.Close()
	actual, err := f.Stat()
	if err != nil || !actual.IsDir() || !sameDevice(actual, s) || !os.SameFile(actual, s) {
		return "", errors.New("network folder changed")
	}
	var info windows.ByHandleFileInformation
	if err = windows.GetFileInformationByHandle(windows.Handle(f.Fd()), &info); err != nil {
		return "", err
	}
	return sumJSON([]any{dir, fixture, info.VolumeSerialNumber, info.FileIndexHigh, info.FileIndexLow, info.CreationTime.Nanoseconds()}), nil
}

func sameDevice(a, b os.FileInfo) bool {
	return a.Sys().(*syscall.Win32FileAttributeData).FileAttributes&0x400 == 0
}
func samePath(a, b string) bool { return strings.EqualFold(a, b) }
func changeTime(st os.FileInfo) int64 {
	return st.Sys().(*syscall.Win32FileAttributeData).CreationTime.Nanoseconds()
}
func requirePersistent(_ bool, _ ...string) error { return nil }
