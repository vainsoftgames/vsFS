package replica

import (
	"net"
	"sync"
	"time"

	"golang.org/x/net/netutil"
)

const (
	maxReplicaConnections = 64
	maxReplicaRequests    = 12
	admissionInterval     = time.Second / 64
)

// Bound sockets for their entire lifetime, including the TLS handshake and
// HTTP keep-alive. Pace new handshakes too: fast disconnects must not turn
// the connection limit into unlimited work. Wait in Accept, leaving pending
// sockets in the OS queue instead of starting a goroutine for each one.
type admissionListener struct {
	net.Listener
	mu     sync.Mutex
	next   time.Time
	closed chan struct{}
	once   sync.Once
}

func newAdmissionListener(ln net.Listener) *admissionListener {
	return &admissionListener{
		Listener: netutil.LimitListener(ln, maxReplicaConnections),
		closed:   make(chan struct{}),
	}
}

func (l *admissionListener) Accept() (net.Conn, error) {
	l.mu.Lock()
	defer l.mu.Unlock()
	// Allow one full pool to reconnect immediately. Thereafter each
	// admission consumes one additional interval of the time budget.
	const burst = (maxReplicaConnections - 1) * admissionInterval
	if delay := time.Until(l.next.Add(-burst)); delay > 0 {
		select {
		case <-l.closed:
			return nil, net.ErrClosed
		case <-time.After(delay):
		}
	}
	c, err := l.Listener.Accept()
	if err == nil {
		if now := time.Now(); now.After(l.next) {
			l.next = now
		}
		l.next = l.next.Add(admissionInterval)
	}
	return c, err
}

func (l *admissionListener) Close() error {
	l.once.Do(func() { close(l.closed) })
	return l.Listener.Close()
}
