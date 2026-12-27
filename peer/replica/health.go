package replica

import (
	"context"
	"errors"
	"strings"
	"time"
)

// The authenticated conditional catalog request doubles as a heartbeat.
// Wall time includes laptop sleep. A backward clock jump also fails closed.
const heartbeat = 15 * time.Second
const staleAfter = 30 * time.Second

var errTransport = errors.New("replica transport unavailable")
var errNoServers = errors.New("no authenticated replicas online")

type observation struct {
	attempted, success, next int64
	failures                 int
}

type Health struct {
	Address         string
	State           string
	LastSeenSeconds int64
	RetrySeconds    int64
	Failures        int
}

func (h *observation) fresh(now int64) bool {
	return h != nil && h.failures == 0 && h.success > 0 && now >= h.success && now-h.success < staleAfter.Milliseconds()
}
func (h *observation) due(now int64) bool {
	return h == nil || now >= h.next || now < h.attempted || h.failures == 0 && !h.fresh(now)
}
func (e *endpoint) failed(previous *observation, now int64) {
	n := observation{attempted: now, failures: 1}
	if previous != nil {
		n.success = previous.success
		n.failures = min(1000000, previous.failures+1)
	}
	delay := min(60*time.Second, 5*time.Second<<min(4, n.failures-1))
	if e.fixture {
		delay = min(5*time.Second, time.Second<<min(3, n.failures-1))
	}
	n.next = now + delay.Milliseconds()
	// Late failure of an old read must not invalidate a newer heartbeat.
	e.health.CompareAndSwap(previous, &n)
}
func (e *endpoint) check(ctx context.Context) {
	before := e.health.Load()
	start := time.Now().UnixMilli()
	err := e.update(ctx)
	now := time.Now().UnixMilli()
	if err != nil || now < start || now-start >= staleAfter.Milliseconds() {
		e.failed(before, now)
		return
	}
	interval := heartbeat
	if e.fixture {
		interval = time.Second
	}
	e.health.Store(&observation{attempted: now, success: now, next: now + interval.Milliseconds()})
}
func (c *Client) health(now int64) []Health {
	out := make([]Health, 0, len(c.endpoints))
	for _, e := range c.endpoints {
		h := e.health.Load()
		row := Health{Address: strings.TrimPrefix(e.url, "https://"), State: "checking", LastSeenSeconds: -1}
		if h != nil {
			if h.success > 0 && now >= h.success {
				row.LastSeenSeconds = (now - h.success) / 1000
			}
			row.Failures = h.failures
			if !h.due(now) {
				row.RetrySeconds = (h.next - now + 999) / 1000
			}
			switch {
			case h.fresh(now):
				row.State = "online"
			case h.failures > 0:
				row.State = "offline"
			default:
				row.State = "stale"
				row.RetrySeconds = 0
			}
		}
		out = append(out, row)
	}
	return out
}
func (c *Client) Stats() Stats {
	now := time.Now().UnixMilli()
	nodes := c.health(now)
	n := 0
	for _, node := range nodes {
		if node.State == "online" {
			n++
		}
	}
	return Stats{Configured: len(c.endpoints), Online: n, Agreed: len(c.entries(now)), Received: c.received.Load(), Failovers: c.failovers.Load(), Errors: c.failures.Load(), Nodes: nodes}
}
func (c *Client) entries(now int64) []Entry {
	v := c.current.Load()
	for _, e := range v.active {
		if !e.health.Load().fresh(now) {
			return nil
		}
	}
	return v.trusted
}
func (c *Client) Entries() []Entry { return c.entries(time.Now().UnixMilli()) }
func (c *Client) Has(token string) bool {
	loc := c.current.Load().byToken[token]
	now := time.Now().UnixMilli()
	for _, e := range loc.sources {
		if e.health.Load().fresh(now) {
			return true
		}
	}
	return false
}

// Scheduling is per server. Polling the clock never transmits a request
// before it is due, and does not touch SMB. The first tick after wake
// revalidates stale servers before returning them to the read path.
func (c *Client) Watch() {
	c.start.Do(func() {
		go func() {
			ticker := time.NewTicker(time.Second)
			defer ticker.Stop()
			for {
				_ = c.refreshDue(false)
				select {
				case <-c.ctx.Done():
					return
				case <-ticker.C:
				}
			}
		}()
	})
}
