//go:build !windows

package replica

import (
	"errors"
	"golang.org/x/sys/unix"
	"os"
	"path/filepath"
	"syscall"
)

func localPrivate(dir string) error {
	resolved, e := filepath.EvalSymlinks(dir)
	s, err := os.Lstat(dir)
	if e != nil || resolved != dir || err != nil || !s.IsDir() || s.Mode().Perm()&0077 != 0 || s.Sys().(*syscall.Stat_t).Uid != uint32(os.Geteuid()) || !localDisk(dir) {
		return errors.New("use a private, owned, local directory (0700) without symlinks")
	}
	return nil
}
func space(dir string) (int64, error) {
	var st unix.Statfs_t
	if e := unix.Statfs(dir, &st); e != nil {
		return 0, e
	}
	return int64(st.Bavail) * int64(st.Bsize), nil
}
func exclusive(dir string) (func(), error) {
	fd, e := unix.Open(dir, unix.O_RDONLY|unix.O_DIRECTORY|unix.O_NOFOLLOW|unix.O_CLOEXEC, 0)
	if e != nil {
		return nil, e
	}
	if e = unix.Flock(fd, unix.LOCK_EX|unix.LOCK_NB); e != nil {
		unix.Close(fd)
		return nil, errors.New("replica store in use")
	}
	return func() { unix.Close(fd) }, nil
}
func seal(b []byte) ([]byte, error)   { return b, nil }
func unseal(b []byte) ([]byte, error) { return b, nil }
func fileID(s os.FileInfo) uint64     { return s.Sys().(*syscall.Stat_t).Ino }
func sameDevice(a, b os.FileInfo) bool {
	return a.Sys().(*syscall.Stat_t).Dev == b.Sys().(*syscall.Stat_t).Dev
}
func samePath(a, b string) bool { return a == b }
