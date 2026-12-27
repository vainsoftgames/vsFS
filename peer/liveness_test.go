package main

import (
	"bytes"
	"context"
	"crypto/sha256"
	"crypto/tls"
	"encoding/binary"
	"io"
	"net"
	"os"
	"path/filepath"
	"sync/atomic"
	"testing"
	"testing/synctest"
	"time"
)

func TestQuestionSpacing(t *testing.T) {
	for _, x := range []struct{ lost, elapsed, delay time.Duration }{
		{time.Second, 0, time.Second},
		{65 * time.Second, 900 * time.Millisecond, 100 * time.Millisecond},
		{time.Minute, 2 * time.Second, 0},
		{2 * time.Minute, 400 * time.Millisecond, 1600 * time.Millisecond},
		{time.Hour, 8 * time.Second, 0},
	} {
		if d := nextQuestion(x.lost, x.elapsed); d != x.delay {
			t.Fatalf("spacing %v: %s", x, d)
		}
	}
}

func TestRecoverPolicy(t *testing.T) {
	var p policy
	token := [32]byte{1}
	now := time.Now()
	for _, n := range []int{piece, maxRead} {
		p.observe(n, 2*time.Millisecond, false, now)
		p.observe(n, 100*time.Millisecond, true, now)
		if p.choose(token, n, now) == 0 || p.choose(token, n, now) != 0 {
			t.Fatal("slow peer not sampled once")
		}
	}
	p.connectionFailed()
	if p.choose(token, piece, time.Now()) != 0 {
		t.Fatal("socket failure did not throttle")
	}
	p.reconnected()
	for _, n := range []int{piece, maxRead} {
		if p.choose(token, n, time.Now()) <= 0 || p.times[bucket(n)].cold <= 0 {
			t.Fatal("retained old link penalty or lost SMB estimate")
		}
	}
	p.miss(token, now)
	p.reconnected()
	if p.choose(token, piece, time.Now()) != 0 {
		t.Fatal("cache miss was discarded")
	}
	p.backoff(time.Minute)
	p.reconnected()
	if p.choose([32]byte{2}, piece, time.Now().Add(30*time.Second)) != 0 {
		t.Fatal("integrity quarantine was cleared by a reconnect")
	}
}

func waitForRecovery(t *testing.T, limit time.Duration, f func() bool) time.Duration {
	t.Helper()
	start := time.Now()
	for !f() {
		if time.Since(start) > limit {
			t.Fatal("recovery deadline exceeded", limit)
		}
		time.Sleep(5 * time.Millisecond)
	}
	return time.Since(start)
}

func TestFreshProbeAfterOneFailure(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		var p policy
		var token [32]byte
		before := time.Now()
		p.observe(piece, 2*time.Second, false, before)
		time.Sleep(time.Millisecond)
		p.connectionFailed()
		failed := time.Now()
		p.healthyStream(before)
		if p.choose(token, piece, failed.Add(time.Second)) != 0 {
			t.Fatal("probe started before failure re-opened reads")
		}
		p.healthyStream(time.Now())
		if p.choose(token, piece, failed.Add(299*time.Millisecond)) != 0 ||
			p.choose(token, piece, failed.Add(300*time.Millisecond)) == 0 {
			t.Fatal("healthy sibling did not shorten the first retry to 300 ms")
		}
		time.Sleep(301 * time.Millisecond)
		p.observe(piece, time.Second, true, time.Now()) // started before failure
		p.connectionFailed()
		p.healthyStream(time.Now())
		if p.choose(token, piece, time.Now().Add(599*time.Millisecond)) != 0 ||
			p.choose(token, piece, time.Now().Add(600*time.Millisecond)) == 0 {
			t.Fatal("second timeout must wait 600 ms")
		}
		time.Sleep(600 * time.Millisecond)
		p.connectionFailed()
		p.healthyStream(time.Now())
		if p.choose(token, piece, time.Now().Add(2999*time.Millisecond)) != 0 {
			t.Fatal("repeated timeouts must back off")
		}
		time.Sleep(3 * time.Second)
		if p.choose(token, piece, time.Now()) == 0 {
			t.Fatal("permanent penalty")
		}
		time.Sleep(time.Millisecond)
		p.observe(piece, time.Millisecond, true, time.Now())
		p.connectionFailed()
		p.healthyStream(time.Now())
		if p.choose(token, piece, time.Now().Add(300*time.Millisecond)) == 0 {
			t.Fatal("a healthy transfer should rearm the early retry")
		}
		p.miss(token, time.Now())
		p.healthyStream(time.Now())
		if p.choose(token, piece, time.Now().Add(400*time.Millisecond)) != 0 {
			t.Fatal("per-file miss was cleared")
		}
		p.backoff(time.Minute)
		p.healthyStream(time.Now())
		if p.choose([32]byte{1}, piece, time.Now().Add(time.Second)) != 0 {
			t.Fatal("integrity quarantine was cleared")
		}
	})
}

func TestBoundedRetryBudget(t *testing.T) {
	var p policy
	var token [32]byte
	standard := p.choose(token, piece, time.Now())
	if standard != 60*time.Millisecond+time.Duration(piece)*time.Second/(40<<20) {
		t.Fatal("ordinary file deadline changed")
	}
	p.connectionFailed()
	if p.choose(token, piece, time.Now().Add(time.Second)) != 0 {
		t.Fatal("retry allowed before new heartbeat")
	}
	p.healthyStream(time.Now())
	now := time.Now().Add(300 * time.Millisecond)
	if p.choose(token, piece, now) != 125*time.Millisecond || p.choose(token, piece, now) != standard {
		t.Fatal("larger retry budget should apply exactly once")
	}
	p.connectionFailed()
	p.healthyStream(time.Now())
	if p.choose(token, piece, time.Now().Add(4*time.Second)) != standard {
		t.Fatal("retry budget did not expire")
	}
}

func TestHealthySiblingAfterFailure(t *testing.T) {
	checkInterruptedTransfers(t, 1)
}

func TestTwoInterruptedTransfers(t *testing.T) {
	checkInterruptedTransfers(t, 2)
}

func checkInterruptedTransfers(t *testing.T, failures int) {
	// The test uses real pinned TLS, a partial payload and the production
	// read deadline. A controlled clock keeps CPU load and the race detector
	// from consuming the deadline while the healthy stream copies bytes.
	synctest.Test(t, func(t *testing.T) {
		a, b := device(t), device(t)
		serverConfig, err := a.config(b.id, true)
		must(t, err)
		clientConfig, err := b.config(a.id, false)
		must(t, err)
		ctx, cancel := context.WithCancel(t.Context())
		defer cancel()
		p := &node{ctx: ctx, ready: make(chan *tls.Conn, sockets),
			recheck: make(chan struct{}, 1), rediscover: make(chan struct{}, 1)}
		payload := bytes.Repeat([]byte{0x37}, piece)
		sum := sha256.Sum256(payload)
		v := version{"retry.bin", piece, 2, 3}
		var attempts atomic.Int32
		for range failures + 1 {
			client, server := net.Pipe()
			defer client.Close()
			defer server.Close()
			c, s := tls.Client(client, clientConfig), tls.Server(server, serverConfig)
			go func() {
				var frame [requestBytes]byte
				for {
					if _, err := io.ReadFull(s, frame[:]); err != nil {
						return
					}
					if binary.BigEndian.Uint32(frame[40:]) == 0 {
						if _, err := s.Write([]byte{0}); err != nil {
							return
						}
						continue
					}
					if _, err := s.Write(append([]byte{1}, sum[:]...)); err != nil {
						return
					}
					if attempts.Add(1) <= int32(failures) {
						// Stall halfway through this file. The caller's
						// read timeout will close just this connection.
						_, _ = s.Write(payload[:piece/2])
						_, _ = s.Read(frame[:1])
						return
					}
					// A brief Wi-Fi stall exceeds the ordinary first
					// deadline. The validated retry should tolerate it.
					time.Sleep(100 * time.Millisecond)
					_, _ = s.Write(payload)
					return
				}
			}()
			must(t, p.addClient(c))
		}
		p.wg.Go(p.watchSockets)
		dst := bytes.Repeat([]byte{0xcc}, piece)
		original := bytes.Clone(dst)
		for i := 1; i <= failures; i++ {
			if p.fetch(v, 0, dst) || p.failures.Load() != uint64(i) || !bytes.Equal(original, dst) {
				t.Fatal("interrupted transfer changed the buffer")
			}
			synctest.Wait()
			want := int64(failures + 1 - i)
			if p.connected.Load() != want || p.liveSockets() != want {
				t.Fatal("healthy sibling lost")
			}
			time.Sleep(time.Duration(300*i-1) * time.Millisecond)
			if p.fetch(v, 0, dst) || p.skipped.Load() != uint64(i) {
				t.Fatal("retry allowed too early")
			}
			time.Sleep(time.Millisecond)
		}
		if !p.fetch(v, 0, dst) || !bytes.Equal(dst, payload) || p.received.Load() != piece {
			t.Fatal("surviving stream did not serve the verified retry")
		}
	})
}

func TestNewPortAfterLoss(t *testing.T) {
	for _, quick := range []bool{false, true} {
		name := "after_exclusion"
		if quick {
			name = "before_heartbeat"
		}
		t.Run(name, func(t *testing.T) {
			x := setup(t, false)
			found := make(chan *net.TCPAddr, 3)
			found <- x.a.ln.Addr().(*net.TCPAddr)
			x.b.wg.Go(func() { x.b.maintain(found) })
			waitForRecovery(t, 3*time.Second, func() bool { return x.b.liveSockets() == sockets })
			// Reserve a different port with the same public identity before
			// the old listener exits. No remount or change to the pairing.
			a, err := newNode(x.ad, x.bd.id, x.primary, x.cold)
			must(t, err)
			t.Cleanup(a.stop)
			must(t, a.listen(x.a.addr))
			if sameAddress(a.ln.Addr().(*net.TCPAddr), x.a.ln.Addr().(*net.TCPAddr)) {
				t.Fatal("port unchanged")
			}
			obj := "obj-1-1-2-3-1048693"
			must(t, os.WriteFile(filepath.Join(x.primary, obj), x.data, 0600))
			if !a.cat.learn(x.v, 0, obj, x.data) {
				t.Fatal("failed to learn")
			}
			x.a.stop()
			if !quick {
				waitForRecovery(t, 3*time.Second, func() bool { return x.b.liveSockets() == 0 })
				select {
				case <-x.b.rediscover:
				case <-time.After(time.Second):
					t.Fatal("last connection did not wake discovery")
				}
			}
			found <- a.ln.Addr().(*net.TCPAddr)
			elapsed := waitForRecovery(t, 4*time.Second, func() bool { return a.serving.Load() == sockets && x.b.liveSockets() == sockets })
			dst := make([]byte, piece)
			if !x.b.fetchWithin(x.v, 0, dst, func([32]byte, int, time.Time) time.Duration { return time.Second }) ||
				!bytes.Equal(dst, x.data[:piece]) {
				t.Fatal("replacement did not supply bytes")
			}
			waitForRecovery(t, time.Second, func() bool { return a.served.Load() == piece })
			t.Log("fresh port to healthy pool", elapsed)
		})
	}
}

func TestBusyConnectionNotProbed(t *testing.T) {
	x := setup(t, false)
	inUse := <-x.b.ready
	must(t, x.b.connect(x.a.ln.Addr().(*net.TCPAddr)))
	before, ok := x.b.seen.Load(inUse)
	if !ok {
		t.Fatal("missing authenticated connection")
	}
	time.Sleep(5 * time.Millisecond)
	x.b.probeReady(sockets)
	after, ok := x.b.seen.Load(inUse)
	if !ok || before != after || len(x.b.ready) != 1 || !ping(inUse) {
		t.Fatal("probe touched a borrowed socket")
	}
	x.b.giveBack(inUse, true)
	if x.b.liveSockets() != 2 || len(x.b.ready) != 2 {
		t.Fatal("lost a live connection")
	}
}

func TestSilentSocketBudget(t *testing.T) {
	// Make timing independent of machine load while retaining real TLS,
	// the production heartbeat loop and the actual connection deadlines.
	synctest.Test(t, func(t *testing.T) {
		a, b := device(t), device(t)
		serverConfig, err := a.config(b.id, true)
		must(t, err)
		clientConfig, err := b.config(a.id, false)
		must(t, err)
		ctx, cancel := context.WithCancel(t.Context())
		defer cancel()
		p := &node{ctx: ctx, ready: make(chan *tls.Conn, sockets),
			recheck: make(chan struct{}, 1), rediscover: make(chan struct{}, 1)}
		for range sockets {
			client, server := net.Pipe()
			defer client.Close()
			defer server.Close()
			c, s := tls.Client(client, clientConfig), tls.Server(server, serverConfig)
			// Acknowledge admission, then read without replying to the
			// next ping, like an unresponsive Windows provider.
			go func() {
				var frame [requestBytes]byte
				if _, err := io.ReadFull(s, frame[:]); err == nil {
					_, _ = s.Write([]byte{0})
					_, _ = io.ReadFull(s, frame[:])
				}
			}()
			must(t, p.addClient(c))
		}
		if p.liveSockets() != sockets {
			t.Fatal("missing connections")
		}
		p.wg.Go(p.watchSockets)
		synctest.Wait()
		const budget = pulseEvery + 2*pulseLimit
		if budget >= 2500*time.Millisecond {
			t.Fatalf("silent peer budget %v", budget)
		}
		time.Sleep(budget - time.Nanosecond)
		synctest.Wait()
		if n := p.liveSockets(); n != sockets-1 {
			t.Fatalf("expected three simultaneous rechecks, got %d live sockets", n)
		}
		time.Sleep(time.Nanosecond)
		synctest.Wait()
		if p.liveSockets() != 0 || p.connected.Load() != 0 || len(p.rediscover) != 1 {
			t.Fatal("silent connections survived the concurrent recheck")
		}
		if p.received.Load() != 0 || p.failures.Load() != 0 {
			t.Fatal("heartbeat counted as payload")
		}
		t.Log("silent peer excluded after", budget)
	})
}

func TestReverseTimeoutRecovery(t *testing.T) {
	checkReverseRetry(t, context.DeadlineExceeded)
}

func TestReverseAdmissionRetry(t *testing.T) {
	checkReverseRetry(t, io.EOF)
}

func checkReverseRetry(t *testing.T, interrupted error) {
	t.Helper()
	x := setup(t, false)
	x.a.giveBack(<-x.a.ready, false)
	// No listener discovery on A. B offers service back to A. Simulate one
	// interrupted reverse handshake on the otherwise live connection.
	missed := make(chan struct{})
	x.b.openTCP = func(ctx context.Context, address *net.TCPAddr, role string) (net.Conn, error) {
		if role == reverseALPN {
			select {
			case <-missed:
			default:
				close(missed)
				return nil, interrupted
			}
		}
		return x.b.dialLocal(ctx, address, role)
	}
	found := make(chan *net.TCPAddr, 1)
	found <- x.a.ln.Addr().(*net.TCPAddr)
	x.b.wg.Go(func() { x.b.maintain(found) })
	select {
	case <-missed:
	case <-time.After(3 * time.Second):
		t.Fatal("reverse offer missing")
	}
	elapsed := waitForRecovery(t, 4*time.Second, func() bool { return x.a.liveSockets() == sockets && x.a.acceptedReverse.Load() == sockets })
	x.transfer(t)
	t.Log("reverse handshake retry and verified read", elapsed)
}
