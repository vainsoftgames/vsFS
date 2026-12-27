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
	mu                  sync.Mutex
	times               [2]speed
	cooldown            time.Time // integrity failures survive a lost connection
	linkRetry           time.Time
	lastFailure         time.Time
	consecutiveFailures uint8
	retryBudgetUsed     bool
	missed              [32]byte
	missUntil           time.Time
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
		// A request already in flight when a different stream failed
		// must not re-arm the one fast retry.
		if !now.Add(-d).Before(p.lastFailure) {
			p.lastFailure = time.Time{}
			p.consecutiveFailures = 0
		}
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
	if now.Before(p.cooldown) || now.Before(p.linkRetry) || (token == p.missed && now.Before(p.missUntil)) {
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
		limit := 60*time.Millisecond + time.Duration(n)*time.Second/(40<<20)
		// A returning stream can still be transferring data when Wi-Fi
		// briefly stalls. Only the first eligible retry after a post-loss
		// ping may use the larger budget. Other reads keep their deadlines.
		if s.peer == 0 && !p.retryBudgetUsed && p.consecutiveFailures > 0 &&
			now.Before(p.lastFailure.Add(3*time.Second)) {
			p.retryBudgetUsed = true
			limit = max(limit, 125*time.Millisecond)
		}
		return limit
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
func (p *policy) connectionFailed() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.lastFailure = time.Now()
	p.linkRetry = p.lastFailure.Add(3 * time.Second)
	p.retryBudgetUsed = false
	if p.consecutiveFailures < 3 {
		p.consecutiveFailures++
	}
}

// Only a new authenticated ping on a different stream can shorten
// the pause for the next file. Consecutive failures back off at 300 ms,
// 600 ms, then the full three seconds. Never retry the failed read here
// or bypass content quarantine.
func (p *policy) healthyStream(started time.Time) {
	p.mu.Lock()
	defer p.mu.Unlock()
	if p.consecutiveFailures > 0 && p.consecutiveFailures < 3 && !started.Before(p.lastFailure) {
		p.linkRetry = p.lastFailure.Add(time.Duration(p.consecutiveFailures) * 300 * time.Millisecond)
	}
}

// Discard measurements taken on a previous connection, including the
// 15-second trial delay. Preserve SMB timings, object misses and the
// longer integrity quarantine. Let one normal first probe measure the
// new connection in each size class.
func (p *policy) reconnected() {
	p.mu.Lock()
	defer p.mu.Unlock()
	p.linkRetry = time.Time{}
	p.lastFailure = time.Time{}
	p.consecutiveFailures = 0
	p.retryBudgetUsed = false
	for i, s := range p.times {
		p.times[i] = speed{cold: s.cold, coldAt: s.coldAt}
	}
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
