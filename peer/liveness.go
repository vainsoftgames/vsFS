package main

import (
	"crypto/tls"
	"sync"
	"time"
)

// Each idle connection gets a turn. On a healthy link only one socket
// is borrowed for a heartbeat at a time. A lost connection promotes the
// remaining idle sockets to a concurrent check. Busy sockets belong to
// their readers and are never probed or closed here.
const (
	pulseEvery = 450 * time.Millisecond
	pulseLimit = 650 * time.Millisecond
)

func notify(ch chan<- struct{}) {
	select {
	case ch <- struct{}{}:
	default:
	}
}

func (p *node) watchSockets() {
	// Schedule from completion. If a check times out after pulseEvery,
	// an overdue tick must not compete with its urgent recheck.
	tick := time.NewTimer(pulseEvery)
	defer tick.Stop()
	for {
		select {
		case <-p.ctx.Done():
			return
		case <-p.recheck:
			p.probeReady(sockets)
		case <-tick.C:
			p.probeReady(1)
		}
		tick.Reset(pulseEvery)
	}
}

func (p *node) probeReady(limit int) {
	// Collect before returning any connection. Every item in this batch
	// is distinct even when the peer answers the first ping immediately.
	var batch [sockets]*tls.Conn
	n := 0
take:
	for n < min(limit, sockets) {
		select {
		case c := <-p.ready:
			batch[n] = c
			n++
		default:
			break take
		}
	}
	check := func(c *tls.Conn) {
		started := time.Now()
		ok := p.ctx.Err() == nil && pingWithin(c, pulseLimit)
		now := time.Now().UnixMilli()
		if ok && now >= started.UnixMilli() && now-started.UnixMilli() < maxSilent.Milliseconds() {
			p.seen.Store(c, now)
			p.policy.healthyStream(started)
		} else {
			ok = false
		}
		p.giveBack(c, ok)
	}
	if n == 1 {
		check(batch[0])
	} else if n > 1 {
		var pending sync.WaitGroup
		for _, c := range batch[:n] {
			pending.Go(func() { check(c) })
		}
		pending.Wait()
	}
}
