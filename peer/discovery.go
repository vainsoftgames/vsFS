package main

import (
	"crypto/sha256"
	"encoding/hex"
	"errors"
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

func (p *node) maintain(found <-chan *net.TCPAddr) {
	tick := time.NewTicker(2 * time.Second)
	defer tick.Stop()
	var target *net.TCPAddr
	var verified *net.TCPAddr
	var expires, nextPing, nextDial, nextOffer time.Time
	for {
		select {
		case <-p.ctx.Done():
			return
		case target = <-found:
			expires = time.Now().UTC().Add(45 * time.Second)
		case <-tick.C:
		}
		if time.Now().UTC().After(nextPing) {
			nextPing = time.Now().UTC().Add(15 * time.Second)
			for i := len(p.ready); i > 0; i-- {
				select {
				case c := <-p.ready:
					alive := ping(c)
					if alive {
						p.seen.Store(c, time.Now().UnixMilli())
					}
					p.giveBack(c, alive)
				default:
				}
			}
		}
		// Give native two-way discovery a chance to establish both pools.
		// Only use a destination already verified by the outgoing TLS pin.
		if verified != nil && p.liveSockets() > 0 && time.Now().UTC().After(nextOffer) {
			nextOffer = time.Now().UTC().Add(3 * time.Second)
			for n := p.serving.Load(); n < sockets && p.ctx.Err() == nil; n++ {
				if err := p.offer(verified); err != nil {
					nextOffer = time.Now().UTC().Add(45 * time.Second)
					break
				}
			}
		}
		if target == nil || time.Now().UTC().After(expires) || time.Now().UTC().Before(nextDial) {
			continue
		}
		nextDial = time.Now().UTC().Add(2 * time.Second)
		for i := p.connected.Load(); i < sockets && p.ctx.Err() == nil; i++ {
			if err := p.connect(target); err != nil {
				break
			}
			if verified == nil || verified.Port != target.Port || !verified.IP.Equal(target.IP) {
				nextOffer = time.Now().UTC().Add(1200 * time.Millisecond)
			}
			verified = target
		}
	}
}
