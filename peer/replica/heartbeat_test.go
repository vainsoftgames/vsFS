package replica

import (
	"net/http"
	"os"
	"path/filepath"
	"strings"
	"sync/atomic"
	"testing"
	"time"
)

type tally struct {
	backend         http.RoundTripper
	checks, objects atomic.Int32
}

func (w *tally) RoundTrip(r *http.Request) (*http.Response, error) {
	if r.URL.Path == catalogPath {
		w.checks.Add(1)
	}
	if strings.HasPrefix(r.URL.Path, objectPath) {
		w.objects.Add(1)
	}
	return w.backend.RoundTrip(r)
}
func TestHeartbeatExpiryAndRecovery(t *testing.T) {
	root, cold := fixturePaths(t)
	cert, err := Key(filepath.Join(root, "test"), true)
	must(t, err)
	must(t, os.WriteFile(filepath.Join(cold, "sample"), []byte("match"), 0600))
	a, b := start(t, root, cold, []string{"sample"}, []string{ID(cert)}), start(t, root, cold, []string{"sample"}, []string{ID(cert)})
	c, err := NewClient(cert, []string{a.id, b.id}, true)
	must(t, err)
	defer c.Close()
	var counters []*tally
	for _, e := range c.endpoints {
		proxy := &tally{backend: e.client.Transport}
		e.client.Transport = proxy
		counters = append(counters, proxy)
		// Use production timings for this deterministic clock test.
		e.fixture = false
	}
	must(t, c.refreshDue(false))
	token := c.Entries()[0].Token
	initial := c.current.Load()
	for _, ep := range c.endpoints {
		h := ep.health.Load()
		if h.next-h.success != 15000 || !h.fresh(h.success+29999) || h.fresh(h.success+30000) || h.fresh(h.success-1) {
			t.Fatal("heartbeat boundaries", h)
		}
		old := h.success - 3600*1000
		ep.health.Store(&observation{attempted: old, success: old, next: old + 15000})
	}
	data := []byte("saved")
	if c.Stats().Online != 0 || c.Stats().Nodes[0].State != "stale" || c.Has(token) || len(c.Entries()) != 0 ||
		c.Read(token, 0, data) == nil || string(data) != "saved" {
		t.Fatal("stale index used")
	}
	for _, w := range counters {
		if w.checks.Load() != 1 || w.objects.Load() != 0 {
			t.Fatal("stale read generated network traffic")
		}
	}
	e := c.endpoints[1]
	stale := e.health.Load()
	e.health.Store(&observation{attempted: time.Now().UnixMilli(), success: time.Now().UnixMilli(), next: time.Now().UnixMilli() + 15000})
	must(t, c.Read(token, 0, data))
	if string(data) != "match" || counters[0].objects.Load() != 0 || counters[1].objects.Load() != 1 || len(c.Entries()) != 0 {
		t.Fatal("stale first node received payload traffic or authorized a new version")
	}
	must(t, c.refreshDue(false))
	if counters[0].checks.Load() != 2 || counters[1].checks.Load() != 1 || c.Stats().Online != 2 || len(c.Entries()) != 1 {
		t.Fatal("conditional heartbeat failed to restore", c.Stats())
	}
	if c.current.Load() != initial {
		t.Fatal("unchanged conditional heartbeat rebuilt the replica index")
	}
	e.failed(stale, time.Now().UnixMilli())
	if c.Stats().Online != 2 {
		t.Fatal("late failure erased a fresh observation")
	}
	a.stop(t)
	must(t, c.Refresh())
	s := c.Stats()
	if s.Online != 1 || s.Agreed != 0 || s.Nodes[0].State != "offline" || s.Nodes[0].Failures != 1 {
		t.Fatal(s)
	}
	before := counters[0].checks.Load()
	for i := 0; i < 12; i++ {
		must(t, c.refreshDue(false))
	}
	if before != counters[0].checks.Load() {
		t.Fatal("ignored retry backoff")
	}
	t.Log("simulated one-hour sleep, zero stale payload attempts, conditional heartbeat restored trust, failed server excluded")
}
func TestFailedHeartbeatSchedule(t *testing.T) {
	e := &endpoint{}
	now := time.Now().UnixMilli()
	for _, seconds := range []int64{5, 10, 20, 40, 60, 60, 60} {
		e.failed(e.health.Load(), now)
		h := e.health.Load()
		if h.fresh(now) || h.next != now+seconds*1000 || h.due(h.next-1) || !h.due(h.next) {
			t.Fatal(h)
		}
		now = h.next
	}
}
