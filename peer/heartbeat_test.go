package main

import (
	"bytes"
	"net"
	"testing"
	"time"
)

func TestStaleBonjourDoesNotFetch(t *testing.T) {
	x := setup(t, false)
	p := x.b
	c := <-p.ready
	if p.liveSockets() != 1 {
		t.Fatal("missing initial authenticated ping")
	}
	p.seen.Store(c, time.Now().Add(-time.Hour).UnixMilli())
	p.ready <- c
	if p.liveSockets() != 0 {
		t.Fatal("stale connection counted as live")
	}
	b := bytes.Repeat([]byte{0xcc}, piece)
	before := bytes.Clone(b)
	tried := false
	if p.fetchWithin(x.v, 0, b, func([32]byte, int, time.Time) time.Duration { tried = true; return time.Second }) ||
		tried || !bytes.Equal(before, b) || p.failures.Load() != 0 || p.misses.Load() != 0 || p.connected.Load() != 0 {
		t.Fatal("a file read contacted a stale Bonjour peer")
	}
	must(t, p.connect(x.a.ln.Addr().(*net.TCPAddr)))
	if p.liveSockets() != 1 {
		t.Fatal("verified peer could not return")
	}
	t.Log("one hour old connection skipped without a request, accepted after a new authenticated ping")
}
