package replica

import (
	"bytes"
	"context"
	"crypto/rand"
	"crypto/tls"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"sync"
	"testing"
	"time"
)

func must(t *testing.T, e error) {
	t.Helper()
	if e != nil {
		t.Fatal(e)
	}
}
func fixturePaths(t *testing.T) (string, string) {
	t.Helper()
	if runtime.GOOS == "windows" {
		t.Skip("the Windows binary runs as a client")
	}
	root, e := filepath.EvalSymlinks(t.TempDir())
	must(t, e)
	must(t, os.Chmod(root, 0700))
	cold := filepath.Join(root, "COLD")
	must(t, os.Mkdir(cold, 0700))
	return root, cold
}

type provider struct {
	store  *Store
	id     string
	cancel context.CancelFunc
	done   chan error
}

func start(t *testing.T, base, cold string, include []string, pins []string) *provider {
	t.Helper()
	dir, err := os.MkdirTemp(base, "machine-")
	must(t, err)
	root := filepath.Join(dir, "private")
	must(t, os.Mkdir(root, 0700))
	file := filepath.Join(dir, "private.key")
	cert, err := Key(file, true)
	must(t, err)
	ln, err := net.Listen("tcp4", "127.0.0.1:0")
	must(t, err)
	cfg := ServerConfig{Listen: ln.Addr().String(), KeyFile: file, Clients: pins, Cold: cold, Store: root, Include: include, LimitMiB: 64, ReserveMiB: 16, PollSeconds: 15, Fixture: true}
	st, err := Open(cfg)
	must(t, err)
	must(t, st.Refresh(t.Context()))
	ctx, stop := context.WithCancel(t.Context())
	p := &provider{st, cfg.Listen + "@" + ID(cert), stop, make(chan error, 1)}
	go func() { p.done <- st.Serve(ctx, ln) }()
	t.Cleanup(func() { p.stop(t); st.Close() })
	return p
}
func (p *provider) stop(t *testing.T) {
	t.Helper()
	if p.cancel != nil {
		p.cancel()
		p.cancel = nil
		must(t, <-p.done)
	}
}
func client(t *testing.T, cert tls.Certificate, lines []string) *Client {
	t.Helper()
	c, err := NewClient(cert, lines, true)
	must(t, err)
	t.Cleanup(c.Close)
	must(t, c.Refresh())
	return c
}
func TestTwoClientsFourServers(t *testing.T) {
	base, cold := fixturePaths(t)
	a, e := Key(filepath.Join(base, "mac.key"), true)
	must(t, e)
	b, e := Key(filepath.Join(base, "windows.key"), true)
	must(t, e)
	payload := make([]byte, 2*Chunk+9123)
	_, e = rand.Read(payload)
	must(t, e)
	must(t, os.Mkdir(filepath.Join(cold, "Files"), 0700))
	put := func(name string, body []byte) { must(t, os.WriteFile(filepath.Join(cold, name), body, 0600)) }
	put("Files/sample", payload)
	put("Files/.DS_Store", []byte("never"))
	put("Files/.vsfs-upload", []byte("never"))
	put("not-selected", []byte("no"))
	put("sample2", []byte("short"))
	var nodes []*provider
	var pins []string
	for i := 0; i < 4; i++ {
		p := start(t, base, cold, []string{"Files", "sample2"}, []string{ID(a), ID(b)})
		nodes = append(nodes, p)
		pins = append(pins, p.id)
	}
	aa, bb := client(t, a, pins), client(t, b, pins)
	if s := aa.Stats(); s.Online != 4 || s.Agreed != 2 {
		t.Fatal(s)
	}
	items := aa.Entries()
	if items[0].File.Path != "Files/sample" || items[0].Copies != 4 || items[1].File.Path != "sample2" {
		t.Fatal(items)
	}
	token := items[0].Token
	t.Logf("4 providers, 2 independently paired devices, selected catalog %d files", len(items))
	must(t, os.Rename(cold, cold+"-offline"))
	for _, n := range nodes {
		if n.store.Refresh(t.Context()) == nil {
			t.Fatal("missing source accepted")
		}
	}
	// Take down the first provider after enrollment. Return damaged data on
	// the second one's disk. Both clients have to use a surviving, verified copy.
	nodes[0].stop(t)
	key := items[0].File.Hashes[0]
	bad := filepath.Join(nodes[1].store.blobs, key)
	must(t, os.WriteFile(bad, make([]byte, Chunk), 0600))
	var group sync.WaitGroup
	for _, c := range []*Client{aa, bb} {
		for j := 0; j < 6; j++ {
			group.Go(func() {
				out := make([]byte, Chunk)
				if e := c.Read(token, 719, out); e != nil || !bytes.Equal(out, payload[719:719+Chunk]) {
					t.Errorf("range mismatch %v", e)
				}
			})
		}
	}
	group.Wait()
	for _, c := range []*Client{aa, bb} {
		s := c.Stats()
		if s.Failovers == 0 || s.Errors < 2 || s.Received != 2*Chunk {
			t.Fatal(s)
		}
		t.Logf("%d verified bytes after server loss and corruption. %d client errors, %d successful failovers", s.Received, s.Errors, s.Failovers)
	}
	must(t, os.Rename(cold+"-offline", cold))
	must(t, nodes[1].store.Refresh(t.Context()))
	healed, err := os.ReadFile(bad)
	must(t, err)
	if !bytes.Equal(healed, payload[:Chunk]) {
		t.Fatal("unchanged COLD did not repair corrupt local chunk")
	}
	must(t, os.Rename(cold, cold+"-offline"))
	nodes[1].stop(t)
	nodes[2].stop(t)
	must(t, aa.Refresh())
	if aa.Stats().Agreed != 0 || aa.Stats().Online != 1 {
		t.Fatal(aa.Stats())
	}
	out := make([]byte, 9123)
	must(t, aa.Read(token, 2*Chunk, out))
	if !bytes.Equal(out, payload[2*Chunk:]) {
		t.Fatal("tail mismatch")
	}
	if e := aa.Read(items[1].Token, 0, out[:5]); e != nil || string(out[:5]) != "short" {
		t.Fatal("short file", e)
	}
	nodes[3].stop(t)
	if aa.Refresh() == nil {
		t.Fatal("absent providers appear online")
	}
	sentinel := []byte("saved")
	if aa.Read(token, 0, sentinel) == nil || string(sentinel) != "saved" {
		t.Fatal("failed response changed output")
	}
}
func TestPolicy(t *testing.T) {
	base, cold := fixturePaths(t)
	key, e := Key(filepath.Join(base, "test.key"), true)
	must(t, e)
	other, e := Key(filepath.Join(base, "other.key"), true)
	must(t, e)
	must(t, os.WriteFile(filepath.Join(cold, "ok"), []byte("authorized"), 0600))
	a := start(t, base, cold, []string{"ok"}, []string{ID(key)})
	b := start(t, base, cold, []string{"ok"}, []string{ID(key)})
	c := client(t, key, []string{a.id, b.id})
	old := c.Entries()[0]
	for _, pair := range [][]string{{a.id}, {a.id, a.id}, {a.id, strings.Split(b.id, "@")[0] + "@" + ID(a.store.cert)}, {a.id, "8.8.8.8:9000@" + ID(b.store.cert)}} {
		if x, err := NewClient(key, pair, true); err == nil {
			x.Close()
			t.Fatal("invalid target accepted")
		}
	}
	x, e := NewClient(other, []string{a.id, b.id}, true)
	must(t, e)
	defer x.Close()
	if x.Refresh() == nil || x.Stats().Online != 0 {
		t.Fatal("stranger could list")
	}
	wrong := []string{strings.Split(a.id, "@")[0] + "@" + ID(b.store.cert), strings.Split(b.id, "@")[0] + "@" + ID(a.store.cert)}
	z, e := NewClient(key, wrong, true)
	must(t, e)
	defer z.Close()
	if z.Refresh() == nil {
		t.Fatal("wrong pins accepted")
	}
	for _, test := range []struct{ method, path string }{{"PUT", catalogPath}, {"POST", objectPath + old.File.Hashes[0]}, {"GET", "/../../etc/hosts"}, {"GET", objectPath + strings.Repeat("a", 64)}, {"GET", catalogPath + "?path=etc"}} {
		ep := c.endpoints[0]
		req, e := http.NewRequestWithContext(t.Context(), test.method, ep.url+test.path, nil)
		must(t, e)
		reply, e := ep.client.Do(req)
		must(t, e)
		reply.Body.Close()
		if reply.StatusCode != 404 {
			t.Fatal("unexpected response", reply.Status)
		}
	}
	// Same name, size and timestamp. A disagreement must stop enrollment.
	original, e := os.Stat(filepath.Join(cold, "ok"))
	must(t, e)
	must(t, os.WriteFile(filepath.Join(cold, "ok"), []byte("content-v2"), 0600))
	must(t, os.Chtimes(filepath.Join(cold, "ok"), time.Now(), original.ModTime()))
	must(t, a.store.Refresh(t.Context()))
	must(t, c.Refresh())
	if c.Stats().Agreed != 0 {
		t.Fatal("inconsistent replicas accepted")
	}
	must(t, b.store.Refresh(t.Context()))
	must(t, c.Refresh())
	if c.Stats().Agreed != 1 || old.Token == c.Entries()[0].Token || c.Has(old.Token) {
		t.Fatal("stale catalog")
	}
}
func TestSnapshotRestart(t *testing.T) {
	base, cold := fixturePaths(t)
	key, err := Key(filepath.Join(base, "owner"), true)
	must(t, err)
	must(t, os.Mkdir(filepath.Join(cold, "safe"), 0700))
	item := filepath.Join(cold, "safe", "part")
	must(t, os.WriteFile(item, []byte("generations"), 0600))
	a := start(t, base, cold, []string{"safe"}, []string{ID(key)})
	a.stop(t)
	before := a.store.current.Load().etag
	must(t, os.Symlink(base, filepath.Join(cold, "safe", "link")))
	if a.store.Refresh(t.Context()) == nil {
		t.Fatal("link accepted")
	}
	must(t, os.Remove(filepath.Join(cold, "safe", "link")))
	old := a.store.config.LimitMiB
	a.store.config.LimitMiB = 4
	must(t, os.WriteFile(item, make([]byte, Chunk), 0600))
	if a.store.Refresh(t.Context()) == nil || a.store.current.Load().etag != before {
		t.Fatal("quota replaced committed snapshot")
	}
	a.store.config.LimitMiB = old
	must(t, os.Rename(cold, cold+".missing"))
	a.store.Close()
	a.store.release = func() {}
	cache, err := Open(a.store.config)
	must(t, err)
	defer cache.Close()
	if cache.current.Load().etag != before {
		t.Fatal("restart lost snapshot")
	}
	must(t, os.Mkdir(cold, 0700))
	if cache.Refresh(t.Context()) == nil {
		t.Fatal("accepted replacement COLD")
	}
}
func TestInvalidCatalog(t *testing.T) {
	bad := []string{"", "/x", "../a", "e/../x", "a//b", "Things/.vsfs-previous", "abc\\x", "abc:secret", "NUL.foo", "COM1", "x?", "x ", "\u0000"}
	for _, s := range bad {
		if validName(s) {
			t.Fatal(s)
		}
	}
	f := File{"a", 1, 123, []string{digest([]byte("x"))}}
	for _, v := range []Manifest{{Schema: 0}, {1, []File{f, f}}, {1, []File{f, {Path: "a/b", Modified: 10, Hashes: []string{}}}}, {1, []File{{Path: "x", Size: 1, Modified: 5, Hashes: []string{}}}}} {
		if Check(v) == nil {
			t.Fatal(v)
		}
	}
	if e := Decode([]byte("{}{}"), new(Manifest)); e == nil {
		t.Fatal("accepted two responses")
	}
}
