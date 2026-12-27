package main

import (
	"crypto/tls"
	"net"
	"sync"
	"testing"
	"time"
)

// Start with only a B -> A discovery event. No discovery or outbound dial
// is possible from A. Both request pools must still work.
func TestOneSidedDiscovery(t *testing.T) {
	x := setup(t, false)
	x.a.giveBack(<-x.a.ready, false)
	found := make(chan *net.TCPAddr, 1)
	found <- x.a.ln.Addr().(*net.TCPAddr)
	x.b.wg.Go(func() { x.b.maintain(found) })
	end := time.Now().Add(9 * time.Second)
	for len(x.a.ready) < sockets || len(x.b.ready) < sockets || x.a.acceptedReverse.Load() < sockets {
		if time.Now().After(end) {
			t.Fatalf("request sockets %d / %d; reverse %d", len(x.a.ready), len(x.b.ready), x.a.acceptedReverse.Load())
		}
		time.Sleep(15 * time.Millisecond)
	}
	if x.b.acceptedReverse.Load() != 0 {
		t.Fatal("unexpected reverse pool")
	}
	x.transfer(t)
	// Hold all the sockets in use. A competing native connection and
	// reverse offers cannot overbook the pool while its queue looks empty.
	var hold []*tls.Conn
	for len(hold) < sockets {
		hold = append(hold, <-x.a.ready)
	}
	if err := x.a.connect(x.b.ln.Addr().(*net.TCPAddr)); err == nil {
		t.Fatal("extra socket admitted")
	}
	var done sync.WaitGroup
	for range 6 {
		done.Go(func() { _ = x.b.offer(x.a.ln.Addr().(*net.TCPAddr)) })
	}
	done.Wait()
	for _, c := range hold {
		x.a.giveBack(c, true)
	}
	if len(x.a.ready) != sockets || x.a.connected.Load() != sockets {
		t.Fatal("overbooked request pool")
	}
}

func TestReversePinning(t *testing.T) {
	x := setup(t, false)
	stranger := device(t)
	bad, err := stranger.config(x.ad.id, false)
	must(t, err)
	bad.NextProtos = []string{reverseALPN}
	c, err := tls.DialWithDialer(&net.Dialer{Timeout: time.Second}, "tcp4", x.a.ln.Addr().String(), bad)
	if err == nil {
		defer c.Close()
		c.SetReadDeadline(time.Now().Add(time.Second))
		var probe [requestBytes]byte
		if n, _ := c.Read(probe[:]); n != 0 {
			t.Fatal("stranger received a reverse request")
		}
	}
	if x.a.acceptedReverse.Load() != 0 || x.a.connected.Load() != 1 {
		t.Fatal("stranger joined request pool")
	}
}

func TestLegacyPeerDeclinesReverse(t *testing.T) {
	x := setup(t, false)
	// Stand in for an already installed v1 server with no reverse ALPN.
	cfg := x.a.server.Clone()
	cfg.NextProtos = []string{alpn}
	ln, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1)})
	must(t, err)
	defer ln.Close()
	done := make(chan error, 1)
	go func() {
		raw, err := ln.AcceptTCP()
		if err != nil {
			done <- err
			return
		}
		defer raw.Close()
		c := tls.Server(raw, cfg)
		c.SetDeadline(time.Now().Add(2 * time.Second))
		done <- c.Handshake()
	}()
	if x.b.offer(ln.Addr().(*net.TCPAddr)) == nil || <-done == nil {
		t.Fatal("negotiated wrong role")
	}
	x.transfer(t)
}
