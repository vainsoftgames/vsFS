package replica

import (
	"context"
	"crypto/ed25519"
	"errors"
	"net"
	"testing"
	"testing/synctest"
	"time"
)

// Each accepted connection is an in-memory pipe. No client sends network
// traffic. The fake clock exercises queueing and deadlines deterministically.
type pipeListener struct {
	connections chan net.Conn
}

func (p *pipeListener) Addr() net.Addr { return &net.TCPAddr{IP: net.IPv4(127, 0, 0, 1), Port: 18099} }
func (p *pipeListener) Close() error   { close(p.connections); return nil }
func (p *pipeListener) Accept() (net.Conn, error) {
	c, ok := <-p.connections
	if !ok {
		return nil, net.ErrClosed
	}
	return c, nil
}

func (p *pipeListener) enqueue(t *testing.T) net.Conn {
	a, b := net.Pipe()
	p.connections <- a
	t.Cleanup(func() { a.Close(); b.Close() })
	return b
}

func TestReplicaAdmission(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		p := &pipeListener{make(chan net.Conn, 1)}
		l := newAdmissionListener(p)
		start := time.Now()
		var first net.Conn
		for range maxReplicaConnections {
			p.enqueue(t)
			c, err := l.Accept()
			must(t, err)
			if first == nil {
				first = c
			}
		}
		if !time.Now().Equal(start) {
			t.Fatal("initial connection pool should be admitted immediately")
		}
		accept := func() <-chan error {
			p.enqueue(t)
			result := make(chan error, 1)
			go func() { _, err := l.Accept(); result <- err }()
			synctest.Wait()
			if len(p.connections) != 1 {
				t.Fatal("raw connection accepted over budget")
			}
			return result
		}
		// Closing twice releases exactly one slot. The next connection
		// still has to wait for the first handshake budget to refill.
		must(t, first.Close())
		must(t, first.Close())
		admitted := accept()
		time.Sleep(admissionInterval)
		synctest.Wait()
		must(t, <-admitted)
		time.Sleep(time.Second)
		blocked := accept()
		// Close while Accept is waiting for capacity, with no need for
		// another connection to finish first.
		must(t, l.Close())
		if err := <-blocked; !errors.Is(err, net.ErrClosed) {
			t.Fatal(err)
		}
	})
}

func TestReplicaHandshakeDeadlineAndShutdown(t *testing.T) {
	synctest.Test(t, func(t *testing.T) {
		identity := func() ed25519.PrivateKey {
			_, key, err := ed25519.GenerateKey(nil)
			must(t, err)
			return key
		}
		cert, err := Certificate(identity())
		must(t, err)
		client, err := Certificate(identity())
		must(t, err)
		s := Store{cert: cert, config: ServerConfig{Fixture: true, Clients: []string{ID(client)}}}
		p := &pipeListener{make(chan net.Conn, 1)}
		ctx, cancel := context.WithCancel(t.Context())
		defer cancel()
		done := make(chan error, 1)
		go func() { done <- s.Serve(ctx, p) }()
		first := p.enqueue(t)
		synctest.Wait()
		if len(p.connections) != 0 {
			t.Fatal("not listening")
		}
		start := time.Now()
		if _, err := first.Read(make([]byte, 1)); err == nil || time.Since(start) != 2*time.Second {
			t.Fatalf("unexpected handshake deadline %v: %v", time.Since(start), err)
		}
		p.enqueue(t)
		synctest.Wait()
		cancel()
		must(t, <-done)
		if time.Since(start) > 5*time.Second {
			t.Fatal("shutdown did not drain promptly")
		}
	})
}
