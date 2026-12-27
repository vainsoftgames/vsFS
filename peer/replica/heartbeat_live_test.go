package replica

import (
	"context"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Exercise the real watcher, TLS sockets and production retry timers. This
// takes about 160 seconds. Ordinary runs use the deterministic boundary tests.
func TestLiveHeartbeatTimers(t *testing.T) {
	if os.Getenv("VSFS_TEST_LONG_HEARTBEAT") != "1" {
		t.Skip("use VSFS_TEST_LONG_HEARTBEAT=1 for the real-time loopback check")
	}
	root, cold := fixturePaths(t)
	cert, err := Key(filepath.Join(root, "test"), true)
	must(t, err)
	must(t, os.WriteFile(filepath.Join(cold, "sample"), []byte("confirmed"), 0600))
	a := start(t, root, cold, []string{"sample"}, []string{ID(cert)})
	b := start(t, root, cold, []string{"sample"}, []string{ID(cert)})
	c, err := NewClient(cert, []string{a.id, b.id}, true)
	must(t, err)
	defer c.Close()
	var counts []*tally
	for _, e := range c.endpoints {
		w := &tally{backend: e.client.Transport}
		e.client.Transport = w
		counts = append(counts, w)
		// Only the addresses require fixture mode. Use real health intervals.
		e.fixture = false
	}
	startTime := time.Now()
	c.Watch()
	waitUntil := func(limit time.Duration, ready func() bool) {
		t.Helper()
		deadline := time.Now().Add(limit)
		for !ready() {
			if time.Now().After(deadline) {
				t.Fatal("timeout", c.Stats())
			}
			time.Sleep(100 * time.Millisecond)
		}
	}
	waitUntil(10*time.Second, func() bool { return c.Stats().Agreed == 1 })
	token := c.Entries()[0].Token
	a.stop(t)
	read := func() {
		t.Helper()
		// Force an actual transfer for each timing observation, even when the
		// previous request populated the small in-memory read window.
		c.mu.Lock()
		clear(c.chunks)
		c.order = nil
		c.mu.Unlock()
		data := make([]byte, 9)
		must(t, c.Read(token, 0, data))
		if string(data) != "confirmed" {
			t.Fatal("incorrect read")
		}
	}
	// Leave the first node unreachable through the whole ramp. No manual
	// Refresh or status command may artificially advance a deadline.
	last := c.endpoints[0].health.Load()
	for i, seconds := range []int64{15, 5, 10, 20, 40} {
		waitUntil(time.Duration(seconds+12)*time.Second, func() bool {
			return c.Stats().Nodes[0].Failures >= i+1
		})
		h := c.endpoints[0].health.Load()
		if h.attempted < last.attempted+seconds*1000 || h.failures != i+1 || c.Stats().Online != 1 || c.Stats().Agreed != 0 {
			t.Fatal("early or unexpected retry", last, h, c.Stats())
		}
		last = h
		read()
		if counts[1].objects.Load() != int32(i+1) || counts[0].objects.Load() != 0 || counts[0].checks.Load() != int32(i+2) {
			t.Fatal("unexpected request to unavailable node")
		}
		t.Logf("after %.1fs, %d missed, next check in %ds, reads on survivor only", time.Since(startTime).Seconds(), i+1, (h.next-h.attempted)/1000)
	}
	address, _, _ := strings.Cut(a.id, "@")
	listener, err := net.Listen("tcp4", address)
	must(t, err)
	ctx, cancel := context.WithCancel(t.Context())
	a.cancel = cancel
	go func() { a.done <- a.store.Serve(ctx, listener) }()
	read()
	if counts[1].objects.Load() != 6 || counts[0].objects.Load() != 0 || counts[0].checks.Load() != 6 {
		t.Fatal("read bypassed recovery timer")
	}
	waitUntil(75*time.Second, func() bool { return c.Stats().Agreed == 1 && c.Stats().Online == 2 })
	now := c.endpoints[0].health.Load()
	if now.success-last.attempted < 60000 || now.failures != 0 || now.next-now.success != 15000 || counts[0].checks.Load() != 7 {
		t.Fatal("failed to honor cap or reset after recovery", last, now, c.Stats())
	}
	read()
	if counts[0].objects.Load() != 1 {
		t.Fatal("recovered first provider did not receive a request")
	}
	t.Logf("after %.1fs, both eligible again. %d catalog checks on survivor, zero stale transfers", time.Since(startTime).Seconds(), counts[1].checks.Load())
}
