package main

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
	"io"
	"net"
	"strings"
	"time"
)

const service = "_vsfs-cache._tcp"

func instance(id string) string {
	h := sha256.Sum256([]byte("vsFS discovery v1\x00" + id))
	return "vsfs-" + hex.EncodeToString(h[:12])
}

type lan struct {
	iface net.Interface
	addr  *net.IPNet
}

func smbIPv4(path string) net.IP {
	path = strings.ReplaceAll(path, "\\", "/")
	if len(path) >= 8 && strings.EqualFold(path[:8], "//?/UNC/") {
		path = "//" + path[8:]
	}
	if !strings.HasPrefix(path, "//") {
		return nil
	}
	host, share, ok := strings.Cut(path[2:], "/")
	if !ok || share == "" {
		return nil
	}
	ip := net.ParseIP(host[strings.LastIndexByte(host, '@')+1:]).To4()
	if !ip.IsPrivate() {
		return nil
	}
	return ip
}

// Rank only eligible private interfaces, with a stable fallback when a
// machine has neither a literal NAS address nor a default gateway.
func selectLAN(options []lan, nas net.IP, metrics map[int]uint32) lan {
	var best lan
	bestRank := -1
	var bestCost uint32
	for _, candidate := range options {
		rank := 0
		if nas != nil && candidate.addr.Contains(nas) {
			rank += 2
		}
		cost, gateway := metrics[candidate.iface.Index]
		if gateway {
			rank++
		}
		if rank > bestRank || (rank == bestRank && cost < bestCost) {
			best, bestRank, bestCost = candidate, rank, cost
		}
	}
	return best
}

// One private, directly attached IPv4 network per volume. Never register
// a test volume on Wi-Fi or an actual volume on the loopback test network.
func network(test bool, cold string) (net.Interface, *net.IPNet, error) {
	var candidates []lan
	ifaces, err := net.Interfaces()
	if err != nil {
		return net.Interface{}, nil, err
	}
	for _, iface := range ifaces {
		if iface.Flags&net.FlagUp == 0 || (iface.Flags&net.FlagLoopback != 0) != test ||
			iface.Flags&net.FlagPointToPoint != 0 || (!test && iface.Flags&net.FlagMulticast == 0) {
			continue
		}
		addrs, err := iface.Addrs()
		if err != nil {
			continue
		}
		for _, a := range addrs {
			ip, ok := a.(*net.IPNet)
			if !ok || ip.IP.To4() == nil {
				continue
			}
			if test {
				if !ip.IP.Equal(net.IPv4(127, 0, 0, 1)) {
					continue
				}
				return iface, &net.IPNet{IP: ip.IP.To4(), Mask: net.CIDRMask(32, 32)}, nil
			}
			if ip.IP.IsPrivate() {
				candidates = append(candidates, lan{iface, ip})
			}
		}
	}
	if len(candidates) > 0 {
		best := candidates[0]
		if len(candidates) > 1 {
			dest, metrics := routeHints(cold)
			best = selectLAN(candidates, dest, metrics)
		}
		return best.iface, best.addr, nil
	}
	return net.Interface{}, nil, errors.New("no private multicast interface")
}

func (p *node) start(test bool) error {
	iface, addr, err := network(test, p.cat.cold.Name())
	if err != nil {
		return err
	}
	return p.startOn(iface, addr, test)
}

func (p *node) startOn(iface net.Interface, addr *net.IPNet, test bool) error {
	if err := p.listen(addr); err != nil {
		return err
	}
	label := instance(p.local)
	port := p.ln.Addr().(*net.TCPAddr).Port
	if err := p.register(iface, label, port); err != nil {
		return err
	}
	discovered := make(chan *net.TCPAddr, 2)
	p.wg.Go(func() { p.browse(iface, discovered) })
	if !test {
		p.wg.Go(func() { p.refreshService(iface, discovered) })
	}
	p.wg.Go(func() { p.maintain(discovered) })
	return nil
}

func (p *node) target(label string, port int, txt []string, ips []net.IP) *net.TCPAddr {
	if !strings.EqualFold(label, instance(p.remote)) || port < 1024 || port > 65535 || len(txt) != 1 || txt[0] != "v=1" {
		return nil
	}
	for _, ip := range ips {
		if ip.To4() != nil && p.addr.Contains(ip) && (ip.IsPrivate() || ip.IsLoopback() && p.addr.IP.IsLoopback()) {
			return &net.TCPAddr{IP: ip.To4(), Port: port}
		}
	}
	return nil
}

// Handle DNS updates independently of the idle checks. A new port can
// supersede a dead target without waiting for its retry timer. Throttle
// all dials, including changed advertisements. The TLS pin still decides.
func (p *node) maintain(found <-chan *net.TCPAddr) {
	p.wg.Go(p.watchSockets)
	tick := time.NewTicker(200 * time.Millisecond)
	defer tick.Stop()
	var target, verified *net.TCPAddr
	var expires, nextDial, nextOffer, earliest time.Time
	var failed int
	for {
		select {
		case <-p.ctx.Done():
			return
		case addr, ok := <-found:
			if !ok {
				found = nil
				continue
			}
			if addr == nil {
				continue
			}
			now := time.Now().UTC()
			if !sameAddress(target, addr) {
				nextDial = earliest
				failed = 0
			} else if failed > 0 && nextDial.After(now.Add(time.Second)) {
				// A live announcement makes even the previous port worth
				// another try. Never accelerate repeated stale DNS answers
				// beyond one attempt per second for the same endpoint.
				nextDial = now.Add(time.Second)
			}
			target = addr
			expires = now.Add(45 * time.Second)
		case <-tick.C:
		}
		now := time.Now().UTC()
		// Give two-way discovery an opportunity to establish both pools.
		// Offer reverse streams only to an already authenticated peer.
		// A full provider pool must not push its retry window forward.
		// On loss, replace missing streams as soon as the last offer allows.
		if verified != nil && p.serving.Load() < sockets && !now.Before(nextOffer) && p.liveSockets() > 0 {
			nextOffer = now.Add(time.Second)
			for n := p.serving.Load(); n < sockets && p.ctx.Err() == nil; n++ {
				if err := p.offer(verified); err != nil {
					// A busy listener can close before TLS completes. Retry
					// transport interruptions promptly but retain the long
					// pause for peers that decline the reverse protocol.
					delay := 45 * time.Second
					var netErr net.Error
					var op *net.OpError
					if errors.Is(err, io.EOF) || errors.Is(err, io.ErrUnexpectedEOF) ||
						(errors.As(err, &netErr) && netErr.Timeout()) ||
						(errors.As(err, &op) && (op.Op == "read" || op.Op == "write")) {
						delay = time.Second
					}
					nextOffer = time.Now().UTC().Add(delay)
					break
				}
			}
		}
		if target == nil || now.After(expires) || now.Before(nextDial) || p.connected.Load() >= sockets {
			continue
		}
		earliest = now.Add(300 * time.Millisecond)
		nextDial = now.Add(time.Second)
		for i := p.connected.Load(); i < sockets && p.ctx.Err() == nil; i++ {
			if err := p.connect(target); err != nil {
				failed = min(failed+1, 4)
				nextDial = now.Add(time.Second << (failed - 1))
				break
			}
			failed = 0
			if !sameAddress(verified, target) || i == 0 {
				// Only a two-way peer can receive a competing inbound
				// connection. An initiator can offer reverse streams on
				// the next maintenance tick after the verified ping.
				nextOffer = time.Now().UTC()
				if p.ln != nil {
					nextOffer = nextOffer.Add(650 * time.Millisecond)
				}
			}
			verified = target
		}
	}
}

func sameAddress(a, b *net.TCPAddr) bool {
	return a != nil && b != nil && a.Port == b.Port && a.IP.Equal(b.IP)
}
