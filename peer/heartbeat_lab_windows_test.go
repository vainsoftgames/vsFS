//go:build windows && vsfs_lanbench && !cgo

// Live, opt-in interoperability test. This file never enters the Windows DLL.
// The supervisor owns one disposable test identity and starts distinct provider
// processes. Only public IDs, counters, test data and empty flags touch the share.
package main

import (
	"bytes"
	"context"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"sync/atomic"
	"testing"
	"time"
)

// The build binds the test to one synthetic dataset and one Mac public ID.
var pulseDigest string
var pulseRun = flag.Bool("pulse-lab", false, "run the pinned temporary Windows/Mac lab")
var pulseWorker = flag.Int("pulse-worker", -1, "internal only")
var pulseClient = flag.Bool("pulse-client", false, "Windows initiates paired connections and offers its cache over reverse streams")

const pulseFiles = 48
const pulseCrashCode = 23

func pulseFlag(dir, name string) bool {
	s, err := os.Lstat(filepath.Join(dir, name))
	if os.IsNotExist(err) {
		return false
	}
	if err != nil || !s.Mode().IsRegular() || s.Size() != 0 {
		panic("invalid lab flag " + name)
	}
	return true
}

func pulseWrite(dir, name string, data any) {
	b, err := json.MarshalIndent(data, "", "  ")
	checkBench(err)
	dst := filepath.Join(dir, name+".json")
	tmp := dst + ".tmp"
	f, err := os.OpenFile(tmp, os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	checkBench(err)
	_, err = f.Write(b)
	checkBench(err)
	checkBench(f.Close())
	for i := 0; i < 80; i++ {
		err = os.Rename(tmp, dst)
		if err == nil {
			return
		}
		time.Sleep(25 * time.Millisecond)
	}
	checkBench(err)
}

func pulseSample(i int) string { return fmt.Sprintf("sample-%02d.bin", i) }

func pulsePlan(dir string) fixtureManifest {
	if len(filepath.VolumeName(dir)) != 2 || len(pulseDigest) != 64 {
		panic("local test directory and pinned manifest required")
	}
	data, err := os.ReadFile(filepath.Join(dir, "input", "fixture.json"))
	checkBench(err)
	if fmt.Sprintf("%x", sha256.Sum256(data)) != pulseDigest {
		panic("test manifest changed")
	}
	var spec fixtureManifest
	checkBench(json.Unmarshal(data, &spec))
	mac, err := hex.DecodeString(spec.Mac)
	if err != nil || len(mac) != 32 || len(spec.Files) != pulseFiles {
		panic("wrong Mac or file count")
	}
	for i := 0; i < pulseFiles; i++ {
		f := spec.Files[pulseSample(i)]
		if f.Size != piece || f.Birth == 0 || f.Modified == 0 || len(f.SHA256) != 64 {
			panic("invalid file metadata")
		}
	}
	host, client := net.ParseIP(spec.Host).To4(), net.ParseIP(spec.Client).To4()
	if !host.IsPrivate() || !client.IsPrivate() || host.Equal(client) {
		panic("invalid LAN")
	}
	return spec
}

func TestWindowsHeartbeatLab(t *testing.T) {
	if !*pulseRun {
		t.Skip("requires an explicit two-machine run")
	}
	exe, err := os.Executable()
	must(t, err)
	dir := filepath.Dir(exe)
	spec := pulsePlan(dir)
	seed := make([]byte, ed25519.SeedSize)
	defer clear(seed)
	if worker := *pulseWorker; worker >= 0 {
		if worker > 2 {
			t.Fatal("unknown provider")
		}
		_, err = io.ReadFull(os.Stdin, seed)
		must(t, err)
		pulseProvider(dir, spec, worker, seed)
		return
	}
	// Never reuse a previous run, including any leftover trigger.
	for _, item := range []string{"ready.json", "finished.json", "START-0", "STOP"} {
		if _, err := os.Lstat(filepath.Join(dir, item)); !os.IsNotExist(err) {
			t.Fatal("use a new lab directory")
		}
	}
	rand.Read(seed)
	id := hex.EncodeToString(ed25519.NewKeyFromSeed(seed).Public().(ed25519.PublicKey))
	fmt.Println("Windows temporary public ID", id)
	pulseWrite(dir, "ready", map[string]any{"publicID": id, "fixture": pulseDigest, "clientOnly": *pulseClient, "pid": os.Getpid(), "utc": time.Now().UTC()})
	end := time.Now().Add(18 * time.Minute)
	finished := 0
	defer func() {
		pulseWrite(dir, "finished", map[string]any{"completed": finished, "fixture": pulseDigest, "utc": time.Now().UTC()})
	}()
	for i := 0; i < 3; i++ {
		n := strconv.Itoa(i)
		for !pulseFlag(dir, "START-"+n) {
			if pulseFlag(dir, "STOP") {
				t.Fatal("lab stopped before all workers ran")
			}
			if time.Now().After(end) {
				t.Fatal("no Mac start signal")
			}
			time.Sleep(100 * time.Millisecond)
		}
		if pulseFlag(dir, "STOP") {
			t.Fatal("lab stopped before worker startup")
		}
		ctx, cancel := context.WithTimeout(context.Background(), 8*time.Minute)
		cmd := exec.CommandContext(ctx, exe, "-test.run=^TestWindowsHeartbeatLab$", "-test.v", "-test.timeout=8m", "-pulse-lab", "-pulse-worker="+n)
		if *pulseClient {
			cmd.Args = append(cmd.Args, "-pulse-client")
		}
		cmd.Stdin = bytes.NewReader(seed)
		cmd.Stdout, cmd.Stderr = os.Stdout, os.Stderr
		started := time.Now()
		err = cmd.Run()
		cancel()
		if pulseFlag(dir, "STOP") {
			t.Fatalf("stopped during Windows worker %d, child result %v", i, err)
		}
		var exit *exec.ExitError
		if i == 0 {
			if !errors.As(err, &exit) || exit.ExitCode() != pulseCrashCode || !pulseFlag(dir, "OFF-0") {
				t.Fatalf("expected controlled abrupt exit, got %v", err)
			}
		} else {
			must(t, err)
		}
		finished++
		pulseWrite(dir, "down-"+n, map[string]any{"exit": cmd.ProcessState.ExitCode(), "pid": cmd.ProcessState.Pid(), "lifetimeMs": time.Since(started).Milliseconds(), "utc": time.Now().UTC()})
	}
}

// In the third phase the provider stays alive. Only this test provider
// stops replying. No network settings are changed.
type pulseGate struct {
	muted       atomic.Bool
	silenced    atomic.Uint64
	dropPayload atomic.Int32
	dropped     atomic.Int32
}
type pulseConn struct {
	net.Conn
	gate *pulseGate
	done <-chan struct{}
}

func (c *pulseConn) Write(b []byte) (int, error) {
	if !c.gate.muted.Load() {
		// End one or two file streams after TLS admission. This gate
		// exists only in the opt-in Windows test binary.
		if len(b) > 4096 {
			for remaining := c.gate.dropPayload.Load(); remaining > 0; remaining = c.gate.dropPayload.Load() {
				if c.gate.dropPayload.CompareAndSwap(remaining, remaining-1) {
					c.gate.dropped.Add(1)
					return 0, io.ErrClosedPipe
				}
			}
		}
		return c.Conn.Write(b)
	}
	c.gate.silenced.Add(1)
	select {
	case <-c.done:
	case <-time.After(3200 * time.Millisecond):
	}
	return 0, io.ErrClosedPipe
}

// Keep this provider passive so every response passes through the test gate.
// The previous two workers run the ordinary two-way discovery implementation.
func (g *pulseGate) serveOnly(p *node, iface net.Interface, addr *net.IPNet) {
	ln, err := net.ListenTCP("tcp4", &net.TCPAddr{IP: addr.IP})
	checkBench(err)
	p.addr, p.ln = addr, ln
	p.wg.Go(func() {
		for {
			raw, err := ln.AcceptTCP()
			if err != nil {
				return
			}
			p.accept(&pulseConn{raw, g, p.ctx.Done()})
		}
	})
	checkBench(p.register(iface, instance(p.local), ln.Addr().(*net.TCPAddr).Port))
}

// Exercise the ordinary reverse-stream path without opening a Windows
// listener. Resolution still requires the pinned Mac's Bonjour response.
// The receiving Mac learns no IP address or port from the lab driver.
type pulseOrigin struct {
	firstPort atomic.Int64
	macPort   atomic.Int64
}

func (o *pulseOrigin) start(p *node, g *pulseGate, quietTest bool) {
	p.openTCP = func(ctx context.Context, target *net.TCPAddr, role string) (net.Conn, error) {
		raw, err := p.dialLocal(ctx, target, role)
		if err != nil {
			return nil, err
		}
		o.firstPort.CompareAndSwap(0, int64(raw.LocalAddr().(*net.TCPAddr).Port))
		o.macPort.CompareAndSwap(0, int64(target.Port))
		if quietTest && role == reverseALPN {
			// A muted peer cannot send a new handshake either. The dial
			// context bounds this hold, as on a real silent link.
			if g.muted.Load() {
				g.silenced.Add(1)
				<-ctx.Done()
				raw.Close()
				return nil, ctx.Err()
			}
			return &pulseConn{raw, g, p.ctx.Done()}, nil
		}
		return raw, nil
	}
	checkBench(p.startInitiator())
}

func pulseProvider(dir string, spec fixtureManifest, i int, seed []byte) {
	start := time.Now()
	n := strconv.Itoa(i)
	self, err := newIdentity(ed25519.NewKeyFromSeed(seed))
	checkBench(err)
	clear(seed)
	work := filepath.Join(dir, "worker-"+n)
	checkBench(os.Mkdir(work, 0700))
	hot, ref := filepath.Join(work, "objects"), filepath.Join(work, "reference")
	checkBench(os.Mkdir(hot, 0700))
	checkBench(os.Mkdir(ref, 0700))
	p, err := newNode(self, spec.Mac, hot, ref)
	checkBench(err)
	for index := 0; index < pulseFiles; index++ {
		name := pulseSample(index)
		f := spec.Files[name]
		data, err := benchRead(filepath.Join(dir, "input"), name, f)
		checkBench(err)
		obj := fmt.Sprintf("obj-%d-1-%d-%d-%d", index, f.Birth, f.Modified, f.Size)
		benchWrite(ref, name, data, f)
		benchWrite(hot, obj, data, f)
		v := version{name, f.Size, f.Modified, f.Birth}
		if !p.cat.current(&v) || !p.cat.learn(v, 0, obj, data) {
			panic("local version mismatch")
		}
		actual, _ := p.cat.read(key{file: v.token()}, piece)
		if !bytes.Equal(data, actual) {
			panic("cache verification failed")
		}
	}
	nic, addr, err := network(false, ref)
	checkBench(err)
	if addr.IP.String() != spec.Host || !addr.Contains(net.ParseIP(spec.Client)) {
		panic("unexpected network interface")
	}
	gate := new(pulseGate)
	origin := new(pulseOrigin)
	if *pulseClient {
		origin.start(p, gate, i == 2)
	} else if i == 2 {
		gate.serveOnly(p, nic, addr)
	} else {
		checkBench(p.start(false))
	}
	if p.addr.IP.String() != spec.Host {
		panic("network changed")
	}
	port := 0
	if p.ln != nil {
		port = p.ln.Addr().(*net.TCPAddr).Port
	}
	fmt.Printf("provider %d ready pid %d port %d\n", i, os.Getpid(), port)
	report := map[string]any{"publicID": self.id, "fixture": pulseDigest, "worker": i,
		"port": port, "clientOnly": *pulseClient, "pid": os.Getpid(), "started": time.Now().UTC(), "startupMs": time.Since(start).Milliseconds()}
	reverseDone := false
	retries := 0
	nextTry := time.Time{}
	firstSeen := int64(0)
	for time.Since(start) < 7*time.Minute {
		if pulseFlag(dir, "STOP") {
			p.stop()
			p.wg.Wait()
			return
		}
		if i == 2 {
			resumed := pulseFlag(dir, "RESUME")
			if resumed && gate.muted.Load() {
				switch {
				case pulseFlag(dir, "DROP2"):
					gate.dropPayload.Store(2)
				case pulseFlag(dir, "DROP"):
					gate.dropPayload.Store(1)
				}
			}
			gate.muted.Store(pulseFlag(dir, "MUTE") && !resumed)
		}
		if i == 1 && !reverseDone && retries < 12 && time.Now().After(nextTry) && p.liveSockets() > 0 && pulseFlag(dir, "REVERSE") {
			retries++
			// The Mac will already have learned this exact object over SMB
			// while the previous Windows process was off.
			name := pulseSample(40)
			f := spec.Files[name]
			v := version{name, f.Size, f.Modified, f.Birth}
			data := make([]byte, piece)
			if p.cat.current(&v) && p.fetchWithin(v, 0, data, func([32]byte, int, time.Time) time.Duration { return 2 * time.Second }) {
				if !p.cat.current(&v) || fmt.Sprintf("%x", sha256.Sum256(data)) != f.SHA256 {
					panic("reverse mismatch")
				}
				reverseDone = true
			}
			nextTry = time.Now().Add(time.Second)
		}
		var latest int64
		p.seen.Range(func(_, v any) bool { latest = max(latest, v.(int64)); return true })
		if firstSeen == 0 && latest > 0 {
			firstSeen = latest
		}
		report["replySpanMs"] = max(int64(0), latest-firstSeen)
		report["utc"] = time.Now().UTC()
		report["ageMs"] = time.Since(start).Milliseconds()
		report["firstSourcePort"] = origin.firstPort.Load()
		report["macPort"] = origin.macPort.Load()
		report["serving"] = p.serving.Load()
		report["connections"] = p.liveSockets()
		report["served"] = p.served.Load()
		report["received"] = p.received.Load()
		report["reverseVerified"] = reverseDone
		report["reverseAttempts"] = retries
		report["muted"] = gate.muted.Load()
		report["withheld"] = gate.silenced.Load()
		report["dropCount"] = gate.dropped.Load()
		report["dropped"] = gate.dropped.Load() > 0
		pulseWrite(dir, "worker-"+n, report)
		if pulseFlag(dir, "OFF-"+n) {
			if i == 0 {
				os.Exit(pulseCrashCode)
			}
			p.stop()
			p.wg.Wait()
			return
		}
		time.Sleep(200 * time.Millisecond)
	}
	p.stop()
	p.wg.Wait()
	panic("Mac phase timeout")
}
