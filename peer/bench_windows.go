//go:build windows && vsfs_lanbench && !cgo

// Read-only, short-lived interoperability test for the peer cache. This is
// never part of the normal DLL. No credential, key or share configuration
// is installed. The launch manifest is pinned when the test is compiled.
package main

import (
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"net"
	"os"
	"path/filepath"
	"time"

	"golang.org/x/sys/windows"
)

var benchDigest string

type fixtureFile struct {
	Size, Modified, Birth uint64
	SHA256                string
}

type fixtureManifest struct {
	Files                  map[string]fixtureFile
	Mac, Host, Client, NAS string
}

func checkBench(err error) {
	if err != nil {
		panic(err)
	}
}

func stampBench(f *os.File, spec fixtureFile) error {
	filetime := func(x uint64) *windows.Filetime {
		return &windows.Filetime{LowDateTime: uint32(x), HighDateTime: uint32(x >> 32)}
	}
	return windows.SetFileTime(windows.Handle(f.Fd()), filetime(spec.Birth), nil, filetime(spec.Modified))
}

func benchRead(dir, name string, spec fixtureFile) ([]byte, error) {
	f, e := os.Open(filepath.Join(dir, name))
	if e != nil {
		return nil, e
	}
	defer f.Close()
	stat, e := f.Stat()
	if e != nil || !stat.Mode().IsRegular() || uint64(stat.Size()) != spec.Size {
		return nil, errors.New("unexpected file size")
	}
	b, e := io.ReadAll(io.LimitReader(f, int64(spec.Size)+1))
	if e != nil || uint64(len(b)) != spec.Size || fmt.Sprintf("%x", sha256.Sum256(b)) != spec.SHA256 {
		return nil, errors.New("wrong fixture digest")
	}
	return b, nil
}

func benchWrite(dir, name string, data []byte, spec fixtureFile) {
	f, e := os.OpenFile(filepath.Join(dir, name), os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
	checkBench(e)
	defer f.Close()
	_, e = f.Write(data)
	checkBench(e)
	checkBench(f.Sync())
	checkBench(stampBench(f, spec))
}

func main() {
	if len(os.Args) != 2 || os.Args[1] != "--run-isolated-test" || len(benchDigest) != 64 {
		fmt.Println("Provide a pinned test manifest and --run-isolated-test.")
		os.Exit(2)
	}
	exe, e := os.Executable()
	checkBench(e)
	dir := filepath.Dir(exe)
	if len(filepath.VolumeName(dir)) != 2 {
		panic("expected a local disk")
	}
	input := filepath.Join(dir, "bench-input")
	manifest, e := os.ReadFile(filepath.Join(input, "fixture.json"))
	checkBench(e)
	if fmt.Sprintf("%x", sha256.Sum256(manifest)) != benchDigest {
		panic("fixture manifest changed")
	}
	var plan fixtureManifest
	checkBench(json.Unmarshal(manifest, &plan))
	if _, e := hex.DecodeString(plan.Mac); e != nil || len(plan.Mac) != 64 || len(plan.Files) != 3 {
		panic("wrong test configuration")
	}
	stop := filepath.Join(dir, "STOP")
	if _, e = os.Stat(stop); !os.IsNotExist(e) {
		panic("stop already present or unavailable")
	}
	root, e := os.MkdirTemp(dir, "provider-")
	checkBench(e)
	defer os.RemoveAll(root)
	hot := filepath.Join(root, "objects")
	checkBench(os.Mkdir(hot, 0700))
	check := filepath.Join(root, "reference")
	checkBench(os.Mkdir(check, 0700))
	// Always use a process-only identity. The real DLL still uses DPAPI.
	_, secretKey, e := ed25519.GenerateKey(rand.Reader)
	checkBench(e)
	self, e := newIdentity(secretKey)
	checkBench(e)
	status := map[string]any{"state": "warming", "publicId": self.id, "ip": plan.Host, "instance": instance(self.id), "pid": os.Getpid(), "fixture": benchDigest, "versionSource": "NAS"}
	publish := func() {
		status["updated"] = time.Now().UTC()
		text, e := json.MarshalIndent(status, "", "  ")
		checkBench(e)
		temp := filepath.Join(dir, "provider.tmp")
		if e = os.WriteFile(temp, text, 0600); e == nil {
			_ = os.Rename(temp, filepath.Join(dir, "provider.json"))
		}
	}
	defer func() {
		if x := recover(); x != nil {
			status["state"] = "failed"
			status["reason"] = fmt.Sprint(x)
			publish()
			panic(x)
		}
	}()
	publish()
	names := []string{"small.bin", "stream.bin", "large.bin"}
	expected := []uint64{piece, 96 << 20, 256 << 20}
	cold := plan.NAS
	for i, name := range names {
		s := plan.Files[name]
		if s.Size != expected[i] || s.Modified == 0 || s.Birth == 0 {
			panic("bad test file")
		}
		if i == 0 {
			f, err := os.Open(filepath.Join(cold, name))
			if err == nil {
				f.Close()
			} else {
				cold = check
				status["versionSource"] = "controlled test replica"
			}
		}
		src := cold
		if src == check {
			src = input
		}
		data, err := benchRead(src, name, s)
		checkBench(err)
		if cold == check {
			benchWrite(check, name, data, s)
		}
		benchWrite(hot, fmt.Sprintf("obj-%d-1-%d-%d-%d", i, s.Birth, s.Modified, s.Size), data, s)
	}
	p, e := newNode(self, plan.Mac, hot, cold)
	checkBench(e)
	defer func() { p.stop(); p.wg.Wait() }()
	for i, name := range names {
		s := plan.Files[name]
		obj := fmt.Sprintf("obj-%d-1-%d-%d-%d", i, s.Birth, s.Modified, s.Size)
		v := version{name, s.Size, s.Modified, s.Birth}
		if !p.cat.current(&v) {
			panic("version check failed for " + name)
		}
		b, e := benchRead(hot, obj, s)
		checkBench(e)
		for j := 0; j < len(b); j += maxRead {
			if !p.cat.learn(v, uint64(j), obj, b[j:min(len(b), j+maxRead)]) {
				panic("failed to learn object")
			}
		}
		if data, _ := p.cat.read(key{file: v.token()}, piece); len(data) != piece {
			panic("local object check failed")
		}
	}
	_, primary, err := network(false, p.cat.cold.Name())
	status["defaultInterfaceMatched"] = err == nil && primary.IP.String() == plan.Host
	_, unc, uncErr := network(false, plan.NAS)
	status["uncInterfaceMatched"] = uncErr == nil && unc.IP.String() == plan.Host
	if err != nil || primary.IP.String() != plan.Host || !primary.Contains(net.ParseIP(plan.Client)) {
		panic("automatic selection did not choose the intended private adapter")
	}
	checkBench(p.start(false))
	if p.addr.IP.String() != plan.Host {
		panic("adapter changed during startup")
	}
	status["state"] = "serving"
	status["port"] = p.ln.Addr().(*net.TCPAddr).Port
	start := time.Now()
	reverse := filepath.Join(dir, "REQUEST_REVERSE")
	tries := 0
	for time.Since(start) < 60*time.Minute {
		status["servedBytes"] = p.served.Load()
		status["connections"] = p.connected.Load()
		status["inbound"] = len(p.slots)
		status["acceptedReverse"] = p.acceptedReverse.Load()
		if info, err := os.Lstat(reverse); err == nil && info.Mode().IsRegular() && info.Size() == 0 && p.connected.Load() > 0 && p.received.Load() == 0 && tries < 15 {
			tries++
			status["reverseAttempts"] = tries
			// Only request a known test generation. Never accept a remote path,
			// trust a discovered key, or read a peer object into the clean store.
			s := plan.Files["small.bin"]
			v := version{"small.bin", s.Size, s.Modified, s.Birth}
			b := make([]byte, piece)
			if p.cat.current(&v) && p.fetchWithin(v, 0, b, func([32]byte, int, time.Time) time.Duration { return 2 * time.Second }) {
				if !p.cat.current(&v) || fmt.Sprintf("%x", sha256.Sum256(b)) != s.SHA256 {
					panic("invalid reverse read")
				}
				status["reverseVerified"] = true
			}
		}
		status["reverseBytes"] = p.received.Load()
		status["reverseMisses"] = p.misses.Load()
		status["reverseFailures"] = p.failures.Load()
		publish()
		if _, e = os.Stat(stop); !os.IsNotExist(e) {
			break
		}
		time.Sleep(time.Second)
	}
	status["state"] = "stopped"
	status["servedBytes"] = p.served.Load()
	publish()
}
