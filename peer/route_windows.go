package main

import (
	"net"
	"unsafe"

	"golang.org/x/sys/windows"
)

// Prefer the NAS subnet when the UNC contains a literal address. Mapped
// drives and DNS names have no such hint. Prefer a live IPv4 gateway in
// that case so a gateway-less Hyper-V switch does not capture Bonjour.
func routeHints(cold string) (net.IP, map[int]uint32) {
	dest := smbIPv4(cold)
	const flags = windows.GAA_FLAG_INCLUDE_GATEWAYS | windows.GAA_FLAG_SKIP_ANYCAST |
		windows.GAA_FLAG_SKIP_MULTICAST | windows.GAA_FLAG_SKIP_DNS_SERVER | windows.GAA_FLAG_SKIP_FRIENDLY_NAME
	n := uint32(15 * 1024)
	for attempt := 0; attempt < 3 && n > 0 && n <= 8<<20; attempt++ {
		buf := make([]byte, n)
		first := (*windows.IpAdapterAddresses)(unsafe.Pointer(&buf[0]))
		err := windows.GetAdaptersAddresses(windows.AF_INET, flags, 0, first, &n)
		if err == windows.ERROR_BUFFER_OVERFLOW {
			continue
		}
		if err != nil || n == 0 {
			break
		}
		costs := make(map[int]uint32)
		for a := first; a != nil; a = a.Next {
			if a.OperStatus != windows.IfOperStatusUp || a.IfIndex == 0 {
				continue
			}
			for g := a.FirstGatewayAddress; g != nil; g = g.Next {
				if ip := g.Address.IP().To4(); ip != nil && !ip.IsUnspecified() {
					costs[int(a.IfIndex)] = a.Ipv4Metric
					break
				}
			}
		}
		return dest, costs
	}
	return dest, nil
}
