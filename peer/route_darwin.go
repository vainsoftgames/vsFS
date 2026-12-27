package main

import (
	"net"

	"golang.org/x/sys/unix"
)

// Only inspect the existing mount. Never resolve or log a server name.
func routeHints(cold string) (net.IP, map[int]uint32) {
	var st unix.Statfs_t
	if cold != "" && unix.Statfs(cold, &st) == nil && unix.ByteSliceToString(st.Fstypename[:]) == "smbfs" {
		return smbIPv4(unix.ByteSliceToString(st.Mntfromname[:])), nil
	}
	return nil, nil
}
