package main

import (
	"sync"
	"time"
)

// Keep separate totals for random reads and streaming. Compare completed,
// validated read times per byte. This includes provider disk and LAN costs.
type speed struct {
	cold, peer     float64
	coldAt, peerAt time.Time
	nextTrial      time.Time
}
type policy struct {
	mu        sync.Mutex
	times     [2]speed
	cooldown  time.Time
	missed    [32]byte
	missUntil time.Time
}

func bucket(n int) int {
	if n <= piece {
		return 0
	}
	return 1
}
func average(old float64, sample float64) float64 {
	if old == 0 {
		return sample
	}
	return old*0.75 + sample*0.25
}
func (p *policy) observe(n int, d time.Duration, fromPeer bool, now time.Time) {
	if d <= 0 || n < 65536 {
		return
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	s := &p.times[bucket(n)]
	sample := float64(d) / float64(n)
	if fromPeer {
		s.peer = average(s.peer, sample)
		s.peerAt = now
	} else {
		s.cold = average(s.cold, sample)
		s.coldAt = now
	}
}

func (p *policy) choose(token [32]byte, n int, now time.Time) time.Duration {
	if n < 65536 {
		return 0
	}
	p.mu.Lock()
	defer p.mu.Unlock()
	if now.Before(p.cooldown) || (token == p.missed && now.Before(p.missUntil)) {
		return 0
	}
	s := &p.times[bucket(n)]
	// Periodically take an SMB sample on an actual miss. Never download a
	// second copy only to measure speed, and never wait for discovery.
	if s.peer > 0 && (s.cold == 0 || now.Sub(s.coldAt) > 30*time.Second) {
		return 0
	}
	if s.peer > 0 && s.cold > 0 && s.peer*1.10 >= s.cold {
		if now.Before(s.nextTrial) {
			return 0
		}
		s.nextTrial = now.Add(15 * time.Second)
	}
	// The first TLS request includes the provider's SMB permission check.
	// A cached local SMB read alone would give this first probe too little time.
	if s.peer == 0 || now.Sub(s.peerAt) > 15*time.Second {
		return 60*time.Millisecond + time.Duration(n)*time.Second/(40<<20)
	}
	limit := 20*time.Millisecond + time.Duration(n)*time.Second/(40<<20)
	if s.cold > 0 {
		estimate := time.Duration(s.cold * float64(n))
		limit = min(limit, max(8*time.Millisecond, estimate+estimate/2))
	}
	return limit
}
func (p *policy) miss(token [32]byte, now time.Time) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.missed = token
	p.missUntil = now.Add(2 * time.Second)
}
func (p *policy) backoff(d time.Duration) {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.cooldown = maxTime(p.cooldown, time.Now().Add(d))
}
func maxTime(a, b time.Time) time.Time {
	if a.After(b) {
		return a
	}
	return b
}
