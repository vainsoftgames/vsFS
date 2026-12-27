package main

import (
	"context"
	"crypto/tls"
	"net"
	"net/netip"
	"testing"
	"testing/synctest"
	"time"
)

func TestHandshakeBudget(t *testing.T) {
	var budget handshakeBudget
	a := netip.MustParseAddr("192.0.2.1")
	b, c, d := a.Next(), a.Next().Next(), a.Next().Next().Next()
	first, second := budget.acquire(a), budget.acquire(a)
	if first < 0 || second < 0 || budget.acquire(netip.AddrFrom16(a.As16())) >= 0 {
		t.Fatal("IPv4 and mapped IPv4 did not share a two-handshake allowance")
	}
	third, fourth := budget.acquire(b), budget.acquire(c)
	if third < 0 || fourth < 0 || budget.acquire(d) >= 0 {
		t.Fatal("expected four concurrent negotiations across independent sources")
	}
	budget.release(first)
	replacement := budget.acquire(d)
	if replacement < 0 {
		t.Fatal("a released slot was not reusable")
	}
	for _, slot := range []int{second, third, fourth, replacement} {
		budget.release(slot)
	}
	if budget.active != [sockets]netip.Addr{} {
		t.Fatal("address retained after negotiation")
	}
}

// In-memory streams with synthetic remote addresses and a controlled clock.
type admissionPipe struct {
	net.Conn
	addr *net.TCPAddr
}

func (c admissionPipe) RemoteAddr() net.Addr { return c.addr }

func TestHandshakeLifecycle(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		server, client := device(t), device(t)
		in, err := server.config(client.id, true)
		must(t, err)
		out, err := client.config(server.id, false)
		must(t, err)
		ctx, cancel := context.WithCancel(t.Context())
		defer cancel()
		_, subnet, err := net.ParseCIDR("192.0.2.0/24")
		must(t, err)
		p := &node{ctx: ctx, addr: subnet, server: in, slots: make(chan struct{}, sockets*2)}
		open := func(host byte, port int) net.Conn {
			left, right := net.Pipe()
			p.accept(admissionPipe{right, &net.TCPAddr{IP: net.IPv4(192, 0, 2, host), Port: port}})
			return left
		}
		check := func(want int) {
			t.Helper()
			synctest.Wait()
			if got := len(p.slots); got != want {
				t.Fatalf("inbound slots in use %d, want %d", got, want)
			}
		}

		waiting := open(1, 2001)
		defer waiting.Close()
		early := open(1, 2002)
		defer early.Close()
		rejected := open(1, 2003)
		defer rejected.Close()
		check(2)

		// A different paired device can fill its entire provider pool.
		// Completed handshakes no longer count against the source quota.
		for i := range sockets {
			raw := open(2, 3000+i)
			defer raw.Close()
			if !ping(tls.Client(raw, out)) {
				t.Fatalf("paired stream %d could not join", i)
			}
		}
		check(sockets + 2)
		early.Close()
		check(sockets + 1)
		retry := open(1, 2004)
		defer retry.Close()
		check(sockets + 2)
		time.Sleep(2 * time.Second)
		check(sockets)
		if p.serving.Load() != sockets {
			t.Fatal("negotiation deadline affected active streams")
		}
		cancel()
		p.wg.Wait()
		check(0)
		if p.handshakes.active != [sockets]netip.Addr{} {
			t.Fatal("negotiation resources leaked")
		}
	})
}
