package main

import (
	"context"
	"crypto/tls"
	"encoding/binary"
	"errors"
	"io"
	"net"
	"net/netip"
	"os"
	"sync"
	"sync/atomic"
	"time"
)

const sockets = 4
const maxSilent = 30 * time.Second
const requestBytes = 32 + 8 + 4 // opaque SMB version, offset, byte count

// Only half the inbound budget can be waiting for mutual TLS. One source
// may have two negotiations in flight, never the entire handshake budget.
// The fixed table retains no history of past addresses. A source address is
// only for accounting; the configured key still authenticates every stream.
type handshakeBudget struct {
	mu     sync.Mutex
	active [sockets]netip.Addr
}

func (b *handshakeBudget) acquire(ip netip.Addr) int {
	ip = ip.Unmap()
	if !ip.Is4() {
		return -1
	}
	b.mu.Lock()
	defer b.mu.Unlock()
	free, count := -1, 0
	for i, addr := range b.active {
		if !addr.IsValid() {
			free = i
		} else if addr == ip {
			count++
		}
	}
	if free < 0 || count >= 2 {
		return -1
	}
	b.active[free] = ip
	return free
}

func (b *handshakeBudget) release(slot int) {
	b.mu.Lock()
	b.active[slot] = netip.Addr{}
	b.mu.Unlock()
}

type node struct {
	ctx                                         context.Context
	cancel                                      context.CancelFunc
	cat                                         catalog
	policy                                      policy
	local, remote                               string
	server, client                              *tls.Config
	ln                                          net.Listener
	addr                                        *net.IPNet
	slots                                       chan struct{}
	handshakes                                  handshakeBudget
	ready                                       chan *tls.Conn
	recheck, rediscover                         chan struct{}
	seen                                        sync.Map // last authenticated reply per socket, wall time includes sleep
	connected, serving, acceptedReverse         atomic.Int64
	received, served, misses, skipped, failures atomic.Uint64
	wg                                          sync.WaitGroup
	// The default dialer binds every stream to the selected interface.
	// A test transport can instead model a silent stream before TLS.
	openTCP func(context.Context, *net.TCPAddr, string) (net.Conn, error)
}

func newNode(self identity, other, objects, cold string) (*node, error) {
	s, err := self.config(other, true)
	if err != nil {
		return nil, err
	}
	c, err := self.config(other, false)
	if err != nil {
		return nil, err
	}
	clean, err := os.OpenRoot(objects)
	if err != nil {
		return nil, err
	}
	source, err := os.OpenRoot(cold)
	if err != nil {
		clean.Close()
		return nil, err
	}
	ctx, cancel := context.WithCancel(context.Background())
	return &node{ctx: ctx, cancel: cancel, server: s, client: c, local: self.id, remote: other,
		cat:   catalog{clean: clean, cold: source, table: make(map[key]record)},
		slots: make(chan struct{}, sockets*2), ready: make(chan *tls.Conn, sockets),
		recheck: make(chan struct{}, 1), rediscover: make(chan struct{}, 1)}, nil
}

func (p *node) listen(addr *net.IPNet) error {
	ln, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: addr.IP})
	if err != nil {
		return err
	}
	p.ln = ln
	p.addr = addr
	p.wg.Go(func() {
		for {
			c, err := ln.AcceptTCP()
			if err != nil {
				return
			}
			p.accept(c)
		}
	})
	return nil
}

// Take both reservations before starting any per-connection goroutine.
// Never block the accept loop waiting for a TLS handshake or a free slot.
func (p *node) accept(raw net.Conn) {
	remote, ok := raw.RemoteAddr().(*net.TCPAddr)
	if !ok || !p.addr.Contains(remote.IP) || p.ctx.Err() != nil {
		raw.Close()
		return
	}
	slot := p.handshakes.acquire(remote.AddrPort().Addr())
	if slot < 0 {
		raw.Close()
		return
	}
	select {
	case p.slots <- struct{}{}:
		p.wg.Go(func() {
			defer func() { <-p.slots }()
			p.serve(raw, slot)
		})
	default:
		p.handshakes.release(slot)
		raw.Close()
	}
}

func (p *node) stop() {
	p.cancel()
	if p.ln != nil {
		p.ln.Close()
	}
	// A blocked stat on a disconnected SMB server must never hold ejection.
	// The open roots stay pinned until any in-flight provider reads return.
	go func() {
		p.wg.Wait()
		for {
			select {
			case c := <-p.ready:
				p.seen.Delete(c)
				c.NetConn().Close()
			default:
				p.cat.clean.Close()
				p.cat.cold.Close()
				return
			}
		}
	}()
}

func (p *node) serve(raw net.Conn, slot int) {
	c := tls.Server(raw, p.server)
	c.SetDeadline(time.Now().Add(2 * time.Second))
	err := c.HandshakeContext(p.ctx)
	// A pinned provider or reverse stream may live indefinitely. It no
	// longer counts against the short-lived per-source allowance.
	p.handshakes.release(slot)
	if err != nil {
		raw.Close()
		return
	}
	if c.ConnectionState().NegotiatedProtocol == reverseALPN {
		// The already pinned remote offered to be the provider on this
		// connection. The request side takes ownership only after a ping.
		if p.addClient(c) == nil {
			p.acceptedReverse.Add(1)
		}
		return
	}
	p.provide(c)
}

func (p *node) provide(c *tls.Conn) {
	raw := c.NetConn()
	defer raw.Close()
	cancel := context.AfterFunc(p.ctx, func() { raw.Close() })
	defer cancel()
	p.serving.Add(1)
	defer p.serving.Add(-1)
	var req [requestBytes]byte
	for p.ctx.Err() == nil {
		c.SetReadDeadline(time.Now().Add(50 * time.Second))
		if _, err := io.ReadFull(c, req[:]); err != nil {
			return
		}
		k := key{[32]byte(req[:32]), binary.BigEndian.Uint64(req[32:40])}
		n := int(binary.BigEndian.Uint32(req[40:]))
		c.SetWriteDeadline(time.Now().Add(2 * time.Second))
		if n == 0 { // idle liveness check
			if _, err := c.Write([]byte{0}); err != nil {
				return
			}
			continue
		}
		if n < 65536 || n > maxRead || k.offset%piece != 0 || k.offset >= 1<<62 {
			return
		}
		b, h := p.cat.read(k, n)
		if p.ctx.Err() != nil {
			return
		}
		if b == nil {
			if _, err := c.Write([]byte{0}); err != nil {
				return
			}
			continue
		}
		// One status byte, a fixed number of fill digests, then the
		// requested data. The receiver never allocates a peer-chosen size.
		if _, err := c.Write(append([]byte{1}, h...)); err != nil {
			return
		}
		if _, err := c.Write(b); err != nil {
			return
		}
		p.served.Add(uint64(n))
	}
}

func (p *node) dialLocal(ctx context.Context, address *net.TCPAddr, _ string) (net.Conn, error) {
	d := net.Dialer{LocalAddr: &net.TCPAddr{IP: p.addr.IP}}
	return d.DialContext(ctx, "tcp4", address.String())
}

func (p *node) dial(address *net.TCPAddr, role string) (*tls.Conn, error) {
	if !p.addr.Contains(address.IP) || address.Port < 1024 || address.Port > 65535 || address.IP.To4() == nil {
		return nil, errors.New("not a local endpoint")
	}
	ctx, cancel := context.WithTimeout(p.ctx, time.Second)
	defer cancel()
	open := p.openTCP
	if open == nil {
		open = p.dialLocal
	}
	raw, err := open(ctx, address, role)
	if err != nil {
		return nil, err
	}
	cfg := p.client
	if role == reverseALPN {
		cfg = cfg.Clone()
		cfg.NextProtos = []string{reverseALPN}
	}
	c := tls.Client(raw, cfg)
	if err := c.HandshakeContext(ctx); err != nil {
		raw.Close()
		return nil, err
	}
	if c.ConnectionState().NegotiatedProtocol != role || p.ctx.Err() != nil {
		raw.Close()
		return nil, errors.New("unexpected peer role")
	}
	return c, nil
}

func (p *node) connect(address *net.TCPAddr) error {
	c, err := p.dial(address, alpn)
	if err != nil {
		return err
	}
	return p.addClient(c)
}

// All request sockets share one cap, including in-use sockets. Native DNS
// discovery and an authenticated reverse offer can arrive simultaneously.
func (p *node) addClient(c *tls.Conn) error {
	if p.connected.Load() >= sockets || !ping(c) || p.ctx.Err() != nil {
		c.NetConn().Close()
		return errors.New("peer unavailable")
	}
	for {
		n := p.connected.Load()
		if n >= sockets {
			c.NetConn().Close()
			return errors.New("connection limit")
		}
		if p.connected.CompareAndSwap(n, n+1) {
			if n == 0 {
				// Only a pinned handshake followed by a real ping can
				// reopen source sampling after a complete loss.
				p.policy.reconnected()
			}
			break
		}
	}
	p.seen.Store(c, time.Now().UnixMilli())
	p.giveBack(c, true)
	return nil
}

// On some LANs only one direction of mDNS is usable. Offer ordinary
// provider streams to the same authenticated service, over the same port.
// No callback host or port is accepted from a network request. Older
// versions simply decline this ALPN and retain forward reads.
func (p *node) offer(address *net.TCPAddr) error {
	c, err := p.dial(address, reverseALPN)
	if err != nil {
		return err
	}
	p.wg.Go(func() { p.provide(c) })
	return nil
}

func ping(c *tls.Conn) bool { return pingWithin(c, time.Second) }
func pingWithin(c *tls.Conn, timeout time.Duration) bool {
	var probe [requestBytes]byte
	c.SetDeadline(time.Now().Add(timeout))
	if _, err := c.Write(probe[:]); err != nil {
		return false
	}
	_, err := io.ReadFull(c, probe[:1])
	return err == nil && probe[0] == 0
}

func (p *node) recentlySeen(c *tls.Conn, now int64) bool {
	v, ok := p.seen.Load(c)
	if !ok {
		return false
	}
	then := v.(int64)
	return now >= then && now-then < maxSilent.Milliseconds()
}
func (p *node) liveSockets() int64 {
	now := time.Now().UnixMilli()
	var total int64
	p.seen.Range(func(k, v any) bool {
		if p.recentlySeen(k.(*tls.Conn), now) {
			total++
		}
		return true
	})
	return total
}
func (p *node) giveBack(c *tls.Conn, good bool) {
	if good && p.ctx.Err() == nil {
		select {
		case p.ready <- c:
			return
		default:
		}
	}
	p.seen.Delete(c)
	c.NetConn().Close()
	left := p.connected.Add(-1)
	if p.ctx.Err() == nil {
		if left == 0 {
			notify(p.rediscover)
		} else {
			notify(p.recheck)
		}
	}
}

func (p *node) fetch(v version, offset uint64, into []byte) bool {
	return p.fetchWithin(v, offset, into, p.policy.choose)
}

func (p *node) fetchWithin(v version, offset uint64, into []byte, choose func([32]byte, int, time.Time) time.Duration) bool {
	n := len(into)
	if !v.valid(offset, n) || p.ctx.Err() != nil {
		return false
	}
	k := key{v.token(), offset}
	var c *tls.Conn
	// Skip stale sockets without sending a probe on the file-read path.
	// Background discovery will repopulate the pool with verified peers.
	for i := 0; i < sockets && c == nil; i++ {
		select {
		case candidate := <-p.ready:
			if p.recentlySeen(candidate, time.Now().UnixMilli()) {
				c = candidate
			} else {
				p.giveBack(candidate, false)
			}
		default:
			p.skipped.Add(1)
			return false
		}
	}
	if c == nil {
		p.skipped.Add(1)
		return false
	}
	start := time.Now()
	limit := choose(k.file, n, start)
	if limit <= 0 {
		p.giveBack(c, true)
		p.skipped.Add(1)
		return false
	}
	good := false
	defer func() {
		if good {
			p.seen.Store(c, time.Now().UnixMilli())
		}
		if !good {
			p.failures.Add(1)
			p.policy.connectionFailed()
		}
		p.giveBack(c, good)
	}()
	c.SetDeadline(start.Add(limit))
	b := binary.BigEndian.AppendUint64(k.file[:], offset)
	b = binary.BigEndian.AppendUint32(b, uint32(n))
	if _, err := c.Write(b); err != nil {
		return false
	}
	var ok [1]byte
	if _, err := io.ReadFull(c, ok[:]); err != nil {
		return false
	}
	if ok[0] == 0 {
		p.policy.miss(k.file, time.Now())
		p.misses.Add(1)
		good = true
		return false
	}
	if ok[0] != 1 {
		return false
	}
	hashes := make([]byte, 32*((n+piece-1)/piece))
	if _, err := io.ReadFull(c, hashes); err != nil {
		return false
	}
	// Never expose a partial or unverified peer response to the filesystem.
	buf := make([]byte, n)
	if _, err := io.ReadFull(c, buf); err != nil {
		return false
	}
	if !p.cat.verify(k, buf, hashes) {
		p.policy.backoff(time.Minute)
		return false
	}
	if p.ctx.Err() != nil {
		return false
	}
	copy(into, buf)
	p.policy.observe(n, time.Since(start), true, time.Now())
	p.received.Add(uint64(n))
	good = true
	return true
}
