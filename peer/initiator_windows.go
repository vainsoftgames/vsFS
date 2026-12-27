package main

import "net"

// Only the initiating machine uses this mode. The paired Mac advertises
// its service. Request sockets in both directions use ordinary pinned TLS.
// The initiating side does not open a TCP server or register a service.
func (p *node) startInitiator() error {
	iface, addr, err := network(false, p.cat.cold.Name())
	if err != nil {
		return err
	}
	p.addr = addr
	found := make(chan *net.TCPAddr, 2)
	p.wg.Go(func() { p.refreshService(iface, found) })
	p.wg.Go(func() { p.maintain(found) })
	return nil
}
