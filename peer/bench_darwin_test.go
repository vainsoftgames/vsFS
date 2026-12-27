//go:build darwin && vsfs_lanbench

package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strconv"
	"strings"
	"sync"
	"testing"
	"time"

	"golang.org/x/sys/unix"
)

type benchSpec struct {
	Files map[string]struct {
		Size, Modified, Birth uint64
		SHA256                string
	}
	Mac, Host, Client string
}

type liveProvider struct {
	PublicID, Instance, Fixture, IP string
}

type liveConfig struct{ HotPath, ColdPath, PeerID string }

type liveTest struct {
	spec  benchSpec
	cfg   liveConfig
	other liveProvider
	p     *node
	base  string
}

func loadLive(t *testing.T) liveTest {
	root := os.Getenv("VSFS_LANBENCH_ROOT")
	if !filepath.IsAbs(root) || filepath.Dir(root) != "/private/tmp" || !strings.HasPrefix(filepath.Base(root), "vsfs-lan-") || os.Getenv("HOME") != filepath.Join(root, "home") {
		t.Skip("no temporary test profile")
	}
	l := liveTest{base: root}
	mustRead := func(name string, to any) []byte {
		b, e := os.ReadFile(filepath.Join(root, name))
		if e != nil {
			t.Fatal(e)
		}
		if e = json.Unmarshal(b, to); e != nil {
			t.Fatal(e)
		}
		return b
	}
	manifest := mustRead("fixture.json", &l.spec)
	mustRead("bench.json", &l.cfg)
	mustRead("provider.json", &l.other)
	if !strings.HasPrefix(filepath.Base(l.cfg.ColdPath), ".vsfs-lan-") || l.cfg.HotPath != filepath.Join(root, "hot") || l.cfg.PeerID != l.other.PublicID || l.other.IP != l.spec.Host || l.other.Instance != instance(l.cfg.PeerID) || l.other.Fixture != fmt.Sprintf("%x", sha256.Sum256(manifest)) {
		t.Fatal("different test scope")
	}
	self, err := makeIdentity(l.cfg.HotPath, l.cfg.ColdPath)
	if err != nil || self.id != l.spec.Mac {
		t.Fatal("check test identity", err)
	}
	local := t.TempDir()
	l.p, err = newNode(self, l.cfg.PeerID, local, l.cfg.ColdPath)
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { l.p.stop(); l.p.wg.Wait() })
	return l
}

func (l liveTest) verify(t *testing.T, name string) version {
	s := l.spec.Files[name]
	v := version{name, s.Size, s.Modified, s.Birth}
	if !l.p.cat.current(&v) {
		t.Fatal("NAS changed", name)
	}
	return v
}

// Compare a fully verified stream from either network source. No vsFS
// read cache is populated in this test. Full-file SHA-256 is outside timing.
func benchCounters(t *testing.T, smb, nic string) (int64, int64) {
	run := func(cmd string, args ...string) string {
		b, e := exec.Command(cmd, args...).Output()
		if e != nil {
			t.Fatal(e)
		}
		return string(b)
	}
	integer := func(s string) int64 {
		v, e := strconv.ParseInt(s, 10, 64)
		if e != nil {
			t.Fatal(e)
		}
		return v
	}
	report := run("/usr/bin/smbutil", "multichannel", "-m", smb)
	rx := regexp.MustCompile("Total RX Bytes:\\s*(\\d+)").FindStringSubmatch(report)
	if len(rx) != 2 {
		t.Fatal("missing SMB receive byte counter")
	}
	lines := strings.Split(run("/usr/sbin/netstat", "-ibn", "-I", nic), "\n")
	for _, line := range lines {
		if strings.Contains(line, "<Link#") {
			return integer(rx[1]), integer(strings.Fields(line)[6])
		}
	}
	t.Fatal("missing Wi-Fi counter")
	return 0, 0
}

func TestLiveAB(t *testing.T) {
	l := loadLive(t)
	p := l.p
	iface, addr, e := network(false, l.cfg.ColdPath)
	if e != nil || addr.IP.String() != l.spec.Client {
		t.Fatal("wrong interface")
	}
	start := time.Now()
	if e = p.start(false); e != nil {
		t.Fatal(e)
	}
	for p.connected.Load() < sockets && time.Since(start) < 18*time.Second {
		time.Sleep(20 * time.Millisecond)
	}
	if p.connected.Load() < sockets {
		t.Fatal("DNS-SD could not establish four pinned connections")
	}
	fmt.Println("Bonjour connected", p.connected.Load(), time.Since(start))
	if !strings.HasPrefix(l.cfg.ColdPath, "/Volumes/") {
		t.Fatal("need a mounted SMB test folder")
	}
	smb := strings.Join(strings.Split(l.cfg.ColdPath, "/")[:3], "/")
	dest := os.Getenv("VSFS_BENCH_REPORT")
	if filepath.Dir(dest) != l.base {
		t.Fatal("report outside this test")
	}
	report, err := os.OpenFile(dest, os.O_WRONLY|os.O_CREATE|os.O_EXCL, 0600)
	if err != nil {
		t.Fatal(err)
	}
	defer report.Close()
	data := make([]byte, 256<<20)
	for i := 0; i < len(data); i += 4096 {
		data[i] = 1
	}
	rounds := 6
	if os.Getenv("VSFS_TRIAL") == "1" {
		rounds = 1
	}
	names := []string{"small.bin", "stream.bin", "large.bin"}
	for round := 1; round <= rounds; round++ {
		lanes := []int{1, sockets}
		if round%2 == 0 {
			lanes[0], lanes[1] = lanes[1], lanes[0]
		}
		for _, workers := range lanes {
			for i, name := range names {
				if workers > 1 && name == "small.bin" {
					continue
				}
				v := l.verify(t, name)
				if v.size > uint64(len(data)) || v.size == 0 {
					t.Fatal("bad size")
				}
				buf := data[:v.size]
				for attempt := 0; attempt < 2; attempt++ {
					peer := (round+i+attempt)%2 == 0
					source := "SMB"
					if peer {
						source = "Windows"
					}
					deadline := time.Now().Add(5 * time.Second)
					for peer && p.connected.Load() < int64(workers) && time.Now().Before(deadline) {
						time.Sleep(30 * time.Millisecond)
					}
					clear(buf)
					// Always open COLD for version and access checks, including peer runs.
					f, e := p.cat.cold.Open(name)
					if e != nil {
						t.Fatal(e)
					}
					if _, e = unix.FcntlInt(f.Fd(), unix.F_NOCACHE, 1); e != nil {
						t.Fatal("SMB F_NOCACHE", e)
					}
					rx0, wifi0 := benchCounters(t, smb, iface.Name)
					before := p.received.Load()
					ts := time.Now()
					t0 := ts.UTC()
					g := new(sync.WaitGroup)
					errs := make(chan error, workers)
					for j := 0; j < workers; j++ {
						g.Go(func() {
							for off := j * maxRead; off < len(buf); off += workers * maxRead {
								out := buf[off:min(off+maxRead, len(buf))]
								if peer {
									if !p.fetchWithin(v, uint64(off), out, func([32]byte, int, time.Time) time.Duration { return 2 * time.Second }) {
										errs <- fmt.Errorf("peer declined offset %d", off)
										return
									}
								} else {
									n, e := f.ReadAt(out, int64(off))
									if e != nil || n != len(out) {
										errs <- fmt.Errorf("SMB failed at offset %d: %w", off, e)
										return
									}
								}
							}
						})
					}
					g.Wait()
					elapsed := time.Since(ts)
					close(errs)
					if e = <-errs; e != nil {
						t.Fatal(e)
					}
					rx1, wifi1 := benchCounters(t, smb, iface.Name)
					if e = f.Close(); e != nil {
						t.Fatal(e)
					}
					if l.verify(t, name) != v {
						t.Fatal("version changed")
					}
					actual := p.received.Load() - before
					if (peer && actual != v.size) || (!peer && actual != 0) {
						t.Fatal("source accounting mismatch")
					}
					if fmt.Sprintf("%x", sha256.Sum256(buf)) != l.spec.Files[name].SHA256 {
						t.Fatal("received wrong contents")
					}
					ms := float64(elapsed) / 1e6
					rate := float64(v.size) / (1 << 20) / elapsed.Seconds()
					row := map[string]any{"startedUTC": t0, "name": name, "bytes": v.size, "workers": workers, "source": source, "round": round, "position": attempt + 1, "ms": ms, "MiBps": rate, "peerRead": actual, "smbRX": rx1 - rx0, "wifiRX": wifi1 - wifi0, "verified": true}
					if e = json.NewEncoder(report).Encode(row); e != nil {
						t.Fatal(e)
					}
					fmt.Printf("R%d %d %s %-7s %8.2f ms %6.1f MiB/s, NAS RX %.3f MiB, Wi-Fi RX %.3f MiB\n", round, workers, name, source, ms, rate, float64(rx1-rx0)/(1<<20), float64(wifi1-wifi0)/(1<<20))
				}
			}
		}
	}
	fmt.Printf("PASS Windows bytes %d failures %d misses %d\n", p.received.Load(), p.failures.Load(), p.misses.Load())
}
