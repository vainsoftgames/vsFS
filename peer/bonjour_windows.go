package main

import (
	"context"
	"github.com/libp2p/zeroconf/v2"
	"net"
	"time"
)

func (p *node) register(iface net.Interface, label string, port int) error {
	return p.registerLAN(iface, label, port)
}

func (p *node) browse(iface net.Interface, out chan<- *net.TCPAddr) {
	for p.ctx.Err() == nil {
		// Re-browse periodically so an address or ephemeral port change
		// after the other machine wakes never requires a remount.
		ctx, cancel := context.WithTimeout(p.ctx, 30*time.Second)
		entries := make(chan *zeroconf.ServiceEntry, 16)
		done := make(chan struct{})
		go func() {
			defer close(done)
			_ = zeroconf.Browse(ctx, service, "local", entries, zeroconf.SelectIPTraffic(zeroconf.IPv4),
				zeroconf.SelectIfaces([]net.Interface{iface}))
		}()
	read:
		for {
			select {
			case <-done:
				break read
			case entry, ok := <-entries:
				if !ok {
					break read
				}
				if address := p.target(entry.Instance, entry.Port, entry.Text, entry.AddrIPv4); address != nil {
					select {
					case out <- address:
					default:
					}
				}
			}
		}
		cancel()
		<-done
		select {
		case <-p.ctx.Done():
			return
		case <-time.After(2 * time.Second):
		}
	}
}
