package replica

import (
	"errors"
	"golang.org/x/sys/unix"
	"golang.org/x/text/unicode/norm"
	"os"
	"syscall"
)

func localDisk(dir string) bool {
	var fs unix.Statfs_t
	return unix.Statfs(dir, &fs) == nil && fs.Flags&unix.MNT_LOCAL != 0 && unix.ByteSliceToString(fs.Fstypename[:]) == "apfs"
}
func sourceID(dir string, s os.FileInfo, fixture bool) (string, error) {
	if fixture {
		if !localDisk(dir) {
			return "", errors.New("fixtures require local COLD")
		}
		return sumJSON([]any{"test", dir, fileID(s)}), nil
	}
	var fs unix.Statfs_t
	if unix.Statfs(dir, &fs) != nil || unix.ByteSliceToString(fs.Fstypename[:]) != "smbfs" {
		return "", errors.New("COLD must be mounted SMB")
	}
	return sumJSON([]any{dir, unix.ByteSliceToString(fs.Mntfromname[:]), fileID(s)}), nil
}
func changeTime(st os.FileInfo) int64 { return st.Sys().(*syscall.Stat_t).Ctimespec.Nano() }
func native(s string) string          { return norm.NFD.String(s) }
