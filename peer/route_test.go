package main

import (
	"net"
	"testing"
)

func TestPrivateLANSelection(t *testing.T) {
	test := func(ip string, i int) lan {
		_, n, e := net.ParseCIDR(ip + "/24")
		must(t, e)
		n.IP = net.ParseIP(ip).To4()
		return lan{net.Interface{Index: i}, n}
	}
	virtual, wired, wifi := test("172.22.0.1", 1), test("192.168.7.34", 27), test("10.5.9.15", 6)
	adapters := []lan{virtual, wifi, wired}
	metric := map[int]uint32{27: 5, 6: 31}
	for _, path := range []string{"//user@192.168.7.99/share", "\\\\192.168.7.99\\share", "\\\\?\\UNC\\192.168.7.99\\share"} {
		if !smbIPv4(path).Equal(net.ParseIP("192.168.7.99")) {
			t.Fatal("literal SMB address", path)
		}
	}
	for _, path := range []string{"Z:\\local", "//server.local/share", "//8.8.8.8/share", "//127.0.0.1/share", "//[::1]/share", "/Volumes/192.168.7.99", "//192.168.7.99"} {
		if smbIPv4(path) != nil {
			t.Fatal("unusable route hint", path)
		}
	}
	for _, tc := range []struct {
		dest  string
		costs map[int]uint32
		want  int
	}{
		{"", metric, 27}, {"", nil, 1}, {"10.5.9.22", metric, 6}, {"192.168.7.99", nil, 27}, {"10.40.0.1", metric, 27},
	} {
		if got := selectLAN(adapters, net.ParseIP(tc.dest), tc.costs); got.iface.Index != tc.want {
			t.Fatalf("destination %q: selected %d, expected %d", tc.dest, got.iface.Index, tc.want)
		}
	}
}
