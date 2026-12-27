package replica

import (
	"errors"
	"golang.org/x/sys/unix"
	"os"
	"path/filepath"
	"strings"
	"syscall"
)

func localDisk(dir string) bool {
	var fs unix.Statfs_t
	if unix.Statfs(dir, &fs) != nil {
		return false
	}
	switch uint64(fs.Type) {
	case 0xEF53, 0x58465342, 0x9123683e, 0x2fc12fc1, 0xf2f52010, 0x794c7630:
		return true // ext, XFS, btrfs, ZFS, F2FS, overlay
	}
	return false
}
func sourceID(dir string, s os.FileInfo, fixture bool) (string, error) {
	if fixture {
		if !localDisk(dir) {
			return "", errors.New("fixtures require local COLD")
		}
		return sumJSON([]any{"test", dir, fileID(s)}), nil
	}
	var fs unix.Statfs_t
	err := unix.Statfs(dir, &fs)
	if err != nil || (uint64(fs.Type) != unix.CIFS_SUPER_MAGIC && uint64(fs.Type) != unix.SMB2_SUPER_MAGIC) {
		return "", errors.New("Ubuntu COLD must be a mounted SMB/CIFS folder")
	}
	data, e := os.ReadFile("/proc/self/mountinfo")
	if e != nil {
		return "", e
	}
	best, source := "", ""
	for _, row := range strings.Split(string(data), "\n") {
		a, b, ok := strings.Cut(row, " - ")
		if !ok {
			continue
		}
		info, kind := strings.Fields(a), strings.Fields(b)
		if len(info) < 5 || len(kind) < 2 || (kind[0] != "cifs" && kind[0] != "smb3") {
			continue
		}
		mount := strings.ReplaceAll(info[4], "\\040", " ")
		if within(mount, dir) && len(mount) > len(best) {
			best = mount
			source = kind[1] + "\x00" + info[3]
		}
	}
	if source == "" || filepath.Clean(best) != best {
		return "", errors.New("no matching SMB mount")
	}
	return sumJSON([]any{dir, best, source, fileID(s)}), nil
}
func changeTime(st os.FileInfo) int64 { return st.Sys().(*syscall.Stat_t).Ctim.Nano() }

// Linux overlay mounts can be backed by an ephemeral container layer or RAM.
// Keep them useful for isolated tests. In production require the local data
// directory itself to be on a supported volume, including a bind mount.
func requirePersistent(fixture bool, paths ...string) error {
	if fixture {
		return nil
	}
	for _, path := range paths {
		var fs unix.Statfs_t
		if err := unix.Statfs(path, &fs); err != nil {
			return err
		}
		if uint64(fs.Type) == unix.OVERLAYFS_SUPER_MAGIC {
			return errors.New("use a persistent local volume for replica data, keys and approvals instead of overlay storage")
		}
	}
	return nil
}
