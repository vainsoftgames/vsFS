package main

import (
	"net"

	"github.com/libp2p/zeroconf/v2"
)

// Use the same on-link DNS-SD record set and unicast replies on both
// platforms. Native macOS registration remains available for loopback
// and systems where the multicast socket is unavailable.
func (p *node) registerLAN(iface net.Interface, label string, port int) error {
	registrar, err := zeroconf.RegisterProxy(label, service, "local", port, label,
		[]string{p.addr.IP.String()}, []string{"v=1"}, []net.Interface{iface}, zeroconf.TTL(45))
	if err != nil {
		return err
	}
	p.wg.Go(func() { <-p.ctx.Done(); registrar.Shutdown() })
	return nil
}
