package main

import (
	"bytes"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"crypto/tls"
	"encoding/hex"
	"io"
	"net"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}
func device(t *testing.T) identity {
	t.Helper()
	_, key, err := ed25519.GenerateKey(rand.Reader)
	must(t, err)
	id, err := newIdentity(key)
	must(t, err)
	return id
}

type trial struct {
	a, b                     *node
	ad, bd                   identity
	v                        version
	data                     []byte
	cold, primary, secondary string
}

func setup(t *testing.T, mdns bool) trial {
	a, b := device(t), device(t)
	cold, one, two := t.TempDir(), t.TempDir(), t.TempDir()
	file := "Report 002.bin"
	data := make([]byte, 2*piece+117)
	_, err := rand.Read(data)
	must(t, err)
	path := filepath.Join(cold, file)
	must(t, os.WriteFile(path, data, 0600))
	m, err := os.Stat(path)
	must(t, err)
	v := version{file, uint64(m.Size()), ticks(m.ModTime()), birthTime(m)}
	primary, err := newNode(a, b.id, one, cold)
	must(t, err)
	secondary, err := newNode(b, a.id, two, cold)
	must(t, err)
	t.Cleanup(primary.stop)
	t.Cleanup(secondary.stop)
	if mdns {
		must(t, primary.start(true))
		must(t, secondary.start(true))
		until := time.Now().Add(15 * time.Second)
		for len(primary.ready) == 0 || len(secondary.ready) == 0 {
			if time.Now().After(until) {
				t.Fatalf("Bonjour pairing timed out, connections %d / %d", len(primary.ready), len(secondary.ready))
			}
			time.Sleep(30 * time.Millisecond)
		}
	} else {
		ip := &net.IPNet{IP: net.IPv4(127, 0, 0, 1), Mask: net.CIDRMask(32, 32)}
		must(t, primary.listen(ip))
		must(t, secondary.listen(ip))
		must(t, primary.connect(secondary.ln.Addr().(*net.TCPAddr)))
		must(t, secondary.connect(primary.ln.Addr().(*net.TCPAddr)))
	}
	return trial{primary, secondary, a, b, v, data, cold, one, two}
}

func (x trial) transfer(t *testing.T) {
	// Instrumentation can be slower than the SMB crossover. Isolate wire
	// correctness from wall-clock policy. TestTimeout uses the real budget.
	budget := func([32]byte, int, time.Time) time.Duration { return 2 * time.Second }
	// The Windows adapter supplies one whole clean file.
	win := "obj-1-34-11222200-55222200-1048693"
	must(t, os.WriteFile(filepath.Join(x.primary, win), x.data, 0600))
	if !x.a.cat.learn(x.v, 0, win, x.data) {
		t.Fatal("registration failed")
	}
	read := bytes.Repeat([]byte{0xaa}, len(x.data))
	if !x.b.fetchWithin(x.v, 0, read, budget) || !bytes.Equal(read, x.data) {
		t.Fatal("bad Windows to Mac read")
	}
	// A Mac can serve separate clean ranges as one requested window.
	for pos := 0; pos < len(x.data); pos += piece {
		b := x.data[pos:min(len(x.data), pos+piece)]
		hash := sha256.Sum256(b)
		name := hex.EncodeToString(hash[:])
		must(t, os.WriteFile(filepath.Join(x.secondary, name), b, 0600))
		if !x.b.cat.learn(x.v, uint64(pos), name, b) {
			t.Fatal("bad Mac range")
		}
	}
	clear(read)
	if !x.a.fetchWithin(x.v, 0, read, budget) || !bytes.Equal(read, x.data) {
		t.Fatal("bad Mac to Windows read")
	}
	if x.a.received.Load() != uint64(len(read)) || x.b.received.Load() != uint64(len(read)) {
		t.Fatal("byte counts")
	}
}

func TestBothLayouts(t *testing.T) { setup(t, false).transfer(t) }
func TestBonjourLoopback(t *testing.T) {
	if os.Getenv("VSFS_TEST_MDNS") != "1" {
		t.Skip("enable loopback-only multicast with VSFS_TEST_MDNS=1")
	}
	x := setup(t, true)
	x.transfer(t)
}
func TestNoHydration(t *testing.T) {
	x := setup(t, false)
	untouched := bytes.Repeat([]byte{3}, piece)
	buf := bytes.Clone(untouched)
	if x.b.fetch(x.v, 0, buf) || !bytes.Equal(buf, untouched) || x.b.misses.Load() != 1 {
		t.Fatal("uncached request served")
	}
	v := x.v
	for _, p := range []string{"", ".vsfs-mac/pending/x", "../x", "folder/.hidden", "foo:bar", "a//b", "a\\b", "x/./y"} {
		v.relative = p
		if x.a.cat.learn(v, 0, strings.Repeat("a", 64), x.data) {
			t.Fatal("invalid path", p)
		}
	}
	for _, name := range []string{"object.partial", "obj-1-2-3-4-5.partial", "obj-1", "../abc", ".vsfs-pending", "pending/1", "a"} {
		if x.a.cat.learn(x.v, 0, name, x.data) {
			t.Fatal("invalid object", name)
		}
	}
	if x.v.valid(3, piece) || x.v.valid(0, 0) || x.v.valid(0, maxRead+1) || x.v.valid(^uint64(0), piece) {
		t.Fatal("invalid range accepted")
	}
}
func TestProviderGuards(t *testing.T) {
	x := setup(t, false)
	k := key{x.v.token(), 0}
	name := strings.Repeat("f", 64)
	p := filepath.Join(x.primary, name)
	if !x.a.cat.learn(x.v, 0, name, x.data) {
		t.Fatal("learn")
	}
	reject := func() {
		t.Helper()
		if data, _ := x.a.cat.read(k, piece); data != nil {
			t.Fatal("unexpected bytes")
		}
	}
	reject()
	bad := bytes.Clone(x.data)
	bad[12] ^= 1
	must(t, os.WriteFile(p, bad, 0600))
	reject()
	must(t, os.Remove(p))
	if os.Symlink(filepath.Join(x.cold, x.v.relative), p) == nil {
		reject()
		must(t, os.Remove(p))
	}
	must(t, os.WriteFile(p, x.data, 0600))
	if data, _ := x.a.cat.read(k, piece); !bytes.Equal(data, x.data[:piece]) {
		t.Fatal("correct generation rejected")
	}
	must(t, os.Remove(filepath.Join(x.cold, x.v.relative)))
	reject()
	must(t, os.WriteFile(filepath.Join(x.cold, x.v.relative), bad[:piece], 0600))
	reject()
}
func TestVerify(t *testing.T) {
	x := setup(t, false)
	name := strings.Repeat("e", 64)
	v := x.v
	if !x.a.cat.learn(v, 0, name, x.data) {
		t.Fatal("learn")
	}
	k := key{v.token(), 0}
	bad := bytes.Clone(x.data[:piece])
	bad[1] ^= 1
	digest := sha256.Sum256(x.data[:piece])
	falseDigest := sha256.Sum256(bad)
	if x.a.cat.verify(k, bad, digest[:]) || x.a.cat.verify(k, bad, falseDigest[:]) ||
		x.a.cat.verify(k, bad, []byte{}) || !x.a.cat.verify(k, x.data[:piece], digest[:]) {
		t.Fatal("digest check")
	}
	v.modified++
	if k.file == v.token() {
		t.Fatal("version unchanged")
	}
	v = x.v
	v.birth++
	if k.file == v.token() {
		t.Fatal("generation unchanged")
	}
}
func TestPinning(t *testing.T) {
	x := setup(t, false)
	stranger := device(t)
	if _, err := x.ad.config(x.ad.id, true); err == nil {
		t.Fatal("self")
	}
	wrong, err := x.bd.config(stranger.id, false)
	must(t, err)
	c, err := tls.Dial("tcp4", x.a.ln.Addr().String(), wrong)
	if err == nil {
		c.Close()
		t.Fatal("accepted unpaired server")
	}
	conf, err := stranger.config(x.ad.id, false)
	must(t, err)
	c, err = tls.Dial("tcp4", x.a.ln.Addr().String(), conf)
	if err == nil {
		defer c.Close()
		if ping(c) {
			t.Fatal("accepted unpaired client")
		}
	}
	txt := []string{"v=1"}
	n := instance(x.ad.id)
	loop := []net.IP{net.IPv4(127, 0, 0, 1)}
	if x.b.target(n, 12345, txt, loop) == nil || x.a.target(n, 12345, txt, loop) != nil {
		t.Fatal("wrong discovery selection")
	}
	if x.b.target(n, 12345, txt, []net.IP{net.IPv4(203, 0, 113, 1)}) != nil {
		t.Fatal("routed address")
	}
}

func TestTimeout(t *testing.T) {
	x := setup(t, false)
	p := x.b
	old := <-p.ready
	p.seen.Delete(old)
	old.NetConn().Close()
	left, right := net.Pipe()
	defer left.Close()
	defer right.Close()
	client, server := tls.Client(left, p.client), tls.Server(right, x.a.server)
	deadline := time.Now().Add(3 * time.Second)
	left.SetDeadline(deadline)
	right.SetDeadline(deadline)
	ready := make(chan error, 1)
	done := make(chan struct{})
	go func() {
		if err := server.Handshake(); err != nil {
			ready <- err
			return
		}
		ready <- nil
		defer close(done)
		msg := make([]byte, requestBytes)
		if _, err := io.ReadFull(server, msg); err == nil {
			server.Write([]byte{1}) // Stall in the middle of a positive response.
			server.Read(msg[:1])
		}
	}()
	must(t, client.Handshake())
	must(t, <-ready)
	p.seen.Store(client, time.Now().UnixMilli())
	p.ready <- client
	start := time.Now()
	original := bytes.Repeat([]byte{17}, piece)
	dst := bytes.Clone(original)
	if p.fetch(x.v, 0, dst) || !bytes.Equal(original, dst) || p.failures.Load() != 1 || time.Since(start) > time.Second {
		t.Fatal("stalled peer leaked partial bytes or held up fallback")
	}
	if p.policy.choose(x.v.token(), piece, time.Now()) != 0 {
		t.Fatal("no cooldown for stalled peer")
	}
	<-done
}

func TestChoice(t *testing.T) {
	var p policy
	var h [32]byte
	now := time.Now()
	p.observe(piece, 10*time.Millisecond, false, now)
	if p.choose(h, piece, now) <= 0 {
		t.Fatal("no probe")
	}
	if d := p.choose(h, piece, now); d < 60*time.Millisecond || d > 80*time.Millisecond {
		t.Fatal("initial probe budget", d)
	}
	p.observe(piece, 2*time.Millisecond, true, now)
	if p.choose(h, piece, now) <= 0 {
		t.Fatal("ignored fast peer")
	}
	for i := 0; i < 8; i++ {
		p.observe(piece, 30*time.Millisecond, true, now)
	}
	_ = p.choose(h, piece, now)
	if p.choose(h, piece, now) != 0 {
		t.Fatal("ignored slow peer")
	}
	p.miss(h, now)
	if p.choose(h, maxRead, now) != 0 || p.choose(h, 4096, now) != 0 {
		t.Fatal("miss throttling")
	}
	if p.choose(h, maxRead, now.Add(3*time.Second)) <= 0 {
		t.Fatal("did not resume")
	}
}
